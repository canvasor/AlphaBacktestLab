from __future__ import annotations

import json
import random
import hmac
import re
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .capture_spool import CaptureSpool
from .config import ProxyConfig
from .logging_config import RequestContext, get_logger, new_request_id, set_request_context
from .prompt_parser import ParsedPrompt, _clean_agent_name, _clean_platform_name, parse_chat_completion_request
from .responses import (
    build_chat_completion_stream_events,
    build_generic_chat_completion,
    is_health_probe_request,
    normalize_tool_call_compatibility,
)
from .store import ProxyStore
from .upstream import forward_debug_request

log = get_logger("server")


_CHAT_COMPLETIONS_ROUTE = re.compile(r"^/(?P<platform>[A-Za-z0-9_.:-]+)/(?P<agent>[A-Za-z0-9_.:-]+)/v1/chat/completions$")
_MODELS_ROUTE = re.compile(r"^/(?P<platform>[A-Za-z0-9_.:-]+)/(?P<agent>[A-Za-z0-9_.:-]+)/v1/models$")
_HEALTH_PATH = "/healthz"


class RequestTooLargeError(ValueError):
    pass


def create_server(cfg: ProxyConfig) -> ThreadingHTTPServer:
    class AlphaProxyHandler(BaseHTTPRequestHandler):
        server_version = "AlphaBacktestLabProxy/1.0"

        def do_GET(self) -> None:
            self._start_request_audit()
            try:
                request_path = _request_path(self.path)
                if request_path == _HEALTH_PATH:
                    if not self._authorized():
                        self._send_json(
                            {"error": "invalid local proxy api key"},
                            status=HTTPStatus.UNAUTHORIZED,
                            error="invalid local proxy api key",
                        )
                        return
                    self._send_json({"ok": True})
                    return
                models_route = _match_models_path(request_path)
                if models_route is not None:
                    if not self._authorized():
                        self._send_json(
                            {"error": "invalid local proxy api key"},
                            status=HTTPStatus.UNAUTHORIZED,
                            error="invalid local proxy api key",
                        )
                        return
                    self._route_context_for_audit = models_route
                    model_ids = [cfg.upstream_model] if cfg.upstream_model else ["deepseek-v4-flash", "deepseek-v4-pro", "gpt-5.5"]
                    self._send_json(
                        {
                            "object": "list",
                            "data": [
                                {"id": model_id, "object": "model", "owned_by": "alpha-backtest-lab"}
                                for model_id in model_ids
                                if model_id
                            ],
                        }
                    )
                    return
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN, error="forbidden")
            finally:
                set_request_context(None)

        def do_POST(self) -> None:
            self._start_request_audit()
            try:
                request_path = _request_path(self.path)
                chat_route = _match_chat_completion_path(request_path)
                if chat_route is None:
                    self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN, error="forbidden")
                    return
                if not self._authorized():
                    self._send_json(
                        {"error": "invalid local proxy api key"},
                        status=HTTPStatus.UNAUTHORIZED,
                        error="invalid local proxy api key",
                    )
                    return

                try:
                    body = self._read_json_body()
                except RequestTooLargeError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE, error=str(exc))
                    return
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST, error=str(exc))
                    return
                self._request_body_for_audit = body

                started = time.monotonic()
                route_platform, route_agent = chat_route
                log.debug("matched chat completion route: platform=%s agent=%s", route_platform, route_agent)
                parsed = parse_chat_completion_request(
                    body,
                    agent_hint=route_agent,
                    platform_hint=route_platform,
                )
                _apply_route_identity(parsed, platform_name=route_platform, agent_name=route_agent)
                self._parsed_for_audit = parsed
                ctx = getattr(self, "_request_ctx", None)
                if ctx:
                    ctx.platform = parsed.platform_name
                    ctx.agent = parsed.agent_name
                log.info(
                    "parsed request platform=%s agent=%s model=%s symbols=%s",
                    parsed.platform_name,
                    parsed.agent_name,
                    parsed.requested_model,
                    ",".join(parsed.symbols[:3]) if parsed.symbols else "none",
                )
                response_payload: Any
                status_code = HTTPStatus.OK
                upstream_model = None
                error = None

                health_probe_request = is_health_probe_request(parsed, body)
                if health_probe_request:
                    log.info("health probe detected, returning deterministic response")
                    response_payload = build_generic_chat_completion(parsed, body)
                elif cfg.mode == "debug":
                    upstream_model = cfg.upstream_model
                    log.info("debug mode: forwarding to upstream model=%s", upstream_model)
                    try:
                        response_payload, status_code = forward_debug_request(body, cfg)
                        log.info("upstream response status=%d", int(status_code))
                        if int(status_code) >= 400:
                            error = f"upstream HTTP {status_code}"
                            log.warning("upstream error %d, falling back to capture response", int(status_code))
                            response_payload = build_generic_chat_completion(parsed, body)
                            status_code = HTTPStatus.OK
                        else:
                            response_payload = normalize_tool_call_compatibility(response_payload)
                            fallback_error = _debug_fallback_error(response_payload, body)
                            if fallback_error:
                                error = fallback_error
                                log.warning("upstream fallback: %s", fallback_error)
                                response_payload = build_generic_chat_completion(parsed, body)
                                status_code = HTTPStatus.OK
                    except Exception as exc:
                        error = f"upstream failed: {exc}"
                        log.error("upstream request failed: %s", exc, exc_info=True)
                        response_payload = build_generic_chat_completion(parsed, body)
                        status_code = HTTPStatus.OK
                else:
                    response_payload = build_generic_chat_completion(parsed, body)

                _maybe_apply_capture_delay(cfg, health_probe_request=health_probe_request)
                latency_ms = int((time.monotonic() - started) * 1000)
                try:
                    store = ProxyStore(cfg.db_path)
                    try:
                        store.save_capture(
                            parsed=parsed,
                            raw_request=body,
                            raw_response=response_payload,
                            endpoint=request_path.rstrip("/"),
                            mode=cfg.mode,
                            upstream_model=upstream_model,
                            latency_ms=latency_ms,
                            error=error,
                        )
                    finally:
                        store.close()
                except Exception as exc:
                    log.error("failed to save capture: %s", exc, exc_info=True)
                    try:
                        spooled = CaptureSpool(
                            db_path=cfg.db_path,
                            spool_dir=cfg.capture_spool_dir,
                        ).persist_capture(
                            parsed=parsed,
                            raw_request=body,
                            raw_response=response_payload,
                            endpoint=request_path.rstrip("/"),
                            mode=cfg.mode,
                            upstream_model=upstream_model,
                            latency_ms=latency_ms,
                            response_error=error,
                            capture_error=exc,
                        )
                        log.warning(
                            "capture persisted to fallback spool id=%s path=%s",
                            spooled.spool_id,
                            spooled.path,
                        )
                    except Exception as spool_exc:
                        log.critical(
                            "failed to persist capture to fallback spool after database error: "
                            "db_error=%s spool_error=%s",
                            exc,
                            spool_exc,
                            exc_info=True,
                        )

                if body.get("stream") is True:
                    self._send_stream(response_payload, status=status_code, error=error)
                else:
                    self._send_json(response_payload, status=status_code, error=error)
            finally:
                set_request_context(None)

        def log_message(self, format: str, *args: Any) -> None:
            return  # Access logging handled explicitly with request context in _send_json/_send_stream.

        def _authorized(self) -> bool:
            if not cfg.require_auth:
                return True
            token = cfg.local_api_key or ""
            if not token:
                log.warning("auth rejected: no api key configured")
                return False
            auth = self.headers.get("authorization", "")
            x_api_key = self.headers.get("x-api-key", "")
            if auth.lower().startswith("bearer ") and hmac.compare_digest(auth[7:].strip(), token):
                return True
            if hmac.compare_digest(x_api_key.strip(), token):
                return True
            ctx = getattr(self, "_request_ctx", None)
            log.warning(
                "auth failed for %s %s from %s",
                getattr(ctx, "method", "?"),
                getattr(ctx, "path", "?"),
                getattr(ctx, "client_ip", "?"),
            )
            return False

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("content-length") or "0")
            except ValueError as exc:
                raise ValueError("invalid content-length") from exc
            if length < 0:
                raise ValueError("invalid content-length")
            if length > cfg.max_body_bytes:
                log.warning("request body too large: %d bytes (limit=%d)", length, cfg.max_body_bytes)
                raise RequestTooLargeError("request body too large")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                log.warning("failed to parse JSON body: %s", exc)
                raise ValueError(f"invalid json body: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError("json body must be an object")
            return payload

        def _start_request_audit(self) -> None:
            self._request_started_at = time.monotonic()
            self._request_body_for_audit = None
            self._parsed_for_audit = None
            self._route_context_for_audit = None
            request_path = _request_path(self.path)
            ctx = RequestContext(
                request_id=new_request_id(),
                method=self.command,
                path=request_path,
                client_ip=self.client_address[0] if self.client_address else "",
            )
            self._request_ctx = ctx
            set_request_context(ctx)
            log.info("request received %s %s", self.command, request_path)

        def _send_json(
            self,
            payload: Any,
            status: int | HTTPStatus = HTTPStatus.OK,
            error: str | None = None,
        ) -> None:
            self._save_http_audit(payload=payload, status=status, error=error)
            latency_ms = int((time.monotonic() - getattr(self, "_request_started_at", time.monotonic())) * 1000)
            log.info(
                "response sent status=%d latency=%dms%s",
                int(status),
                latency_ms,
                f" error={error}" if error else "",
            )
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(int(status))
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_stream(
            self,
            payload: Any,
            status: int | HTTPStatus = HTTPStatus.OK,
            error: str | None = None,
        ) -> None:
            self._save_http_audit(payload=payload, status=status, error=error)
            latency_ms = int((time.monotonic() - getattr(self, "_request_started_at", time.monotonic())) * 1000)
            log.info(
                "stream response started status=%d latency=%dms%s",
                int(status),
                latency_ms,
                f" error={error}" if error else "",
            )
            self.send_response(int(status))
            self.send_header("content-type", "text/event-stream; charset=utf-8")
            self.send_header("cache-control", "no-cache")
            self.send_header("connection", "close")
            self.end_headers()
            for event in build_chat_completion_stream_events(payload):
                data = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.wfile.write(b"data: " + data + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            log.info("stream response complete")

        def _save_http_audit(
            self,
            *,
            payload: Any,
            status: int | HTTPStatus,
            error: str | None,
        ) -> None:
            try:
                if int(status) == HTTPStatus.FORBIDDEN:
                    return
                started = getattr(self, "_request_started_at", time.monotonic())
                latency_ms = int((time.monotonic() - started) * 1000)
                request_path = _request_path(self.path)
                request_body = getattr(self, "_request_body_for_audit", None)
                parsed = getattr(self, "_parsed_for_audit", None)
                if parsed is not None:
                    platform_name = parsed.platform_name
                    agent_name = parsed.agent_name
                    requested_model = parsed.requested_model
                else:
                    route_context = getattr(self, "_route_context_for_audit", None)
                    if route_context is not None:
                        platform_name, agent_name = route_context
                    else:
                        platform_name, agent_name = _extract_route_context(self.path, self.headers)
                    requested_model = _extract_requested_model(request_body)
                store = ProxyStore(cfg.db_path)
                try:
                    store.save_http_request(
                        method=self.command,
                        path=request_path.rstrip("/") or "/",
                        status_code=int(status),
                        request_headers=dict(self.headers.items()),
                        request_body=request_body,
                        response_body=payload,
                        mode=cfg.mode,
                        platform_name=platform_name,
                        agent_name=agent_name,
                        requested_model=requested_model,
                        response_kind=_audit_response_kind(request_path, payload),
                        latency_ms=latency_ms,
                        error=error,
                    )
                finally:
                    store.close()
            except Exception as exc:
                log.error("failed to save http audit: %s", exc, exc_info=True)

    return ThreadingHTTPServer((cfg.host, cfg.port), AlphaProxyHandler)


def _request_path(raw_path: str) -> str:
    return urlsplit(raw_path).path or "/"


def _match_chat_completion_path(path: str) -> tuple[str, str] | None:
    match = _CHAT_COMPLETIONS_ROUTE.fullmatch(path)
    if not match:
        return None
    platform_name = _clean_platform_name(match.group("platform"))
    agent_name = _clean_agent_name(match.group("agent"))
    if not platform_name or not agent_name:
        return None
    return platform_name, agent_name


def _match_models_path(path: str) -> tuple[str, str] | None:
    match = _MODELS_ROUTE.fullmatch(path)
    if not match:
        return None
    platform_name = _clean_platform_name(match.group("platform"))
    agent_name = _clean_agent_name(match.group("agent"))
    if not platform_name or not agent_name:
        return None
    return platform_name, agent_name


def _is_models_path(path: str) -> bool:
    return _match_models_path(path) is not None


def _maybe_apply_capture_delay(cfg: ProxyConfig, *, health_probe_request: bool) -> float:
    if cfg.mode != "capture" or health_probe_request:
        return 0.0
    delay_min = max(0.0, float(getattr(cfg, "capture_delay_seconds_min", 0.0) or 0.0))
    delay_max = max(delay_min, float(getattr(cfg, "capture_delay_seconds_max", 0.0) or 0.0))
    if delay_max <= 0.0:
        return 0.0
    delay_seconds = delay_min if delay_max == delay_min else random.uniform(delay_min, delay_max)
    log.info("applying capture delay %.2fs (range %.2f-%.2fs)", delay_seconds, delay_min, delay_max)
    time.sleep(delay_seconds)
    return delay_seconds


def _apply_route_identity(parsed: ParsedPrompt, *, platform_name: str, agent_name: str) -> None:
    parsed.platform_name = platform_name
    parsed.agent_name = agent_name
    parsed.snapshot["platform_name"] = platform_name
    parsed.snapshot["agent_name"] = agent_name


def _debug_fallback_error(response_payload: Any, request_body: dict[str, Any]) -> str | None:
    if isinstance(response_payload, dict) and "error" in response_payload:
        return "upstream returned error payload"
    if _request_requires_tool_call(request_body) and not _response_has_tool_call(response_payload):
        return "upstream returned no tool call"
    return None


def _request_requires_tool_call(request_body: dict[str, Any]) -> bool:
    tools = request_body.get("tools")
    if isinstance(tools, list) and tools:
        return True
    functions = request_body.get("functions")
    return isinstance(functions, list) and bool(functions)


def _response_has_tool_call(response_payload: Any) -> bool:
    if not isinstance(response_payload, dict):
        return False
    choices = response_payload.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        tool_calls = message.get("tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            return True
        if message.get("function_call"):
            return True
    return False


def _extract_requested_model(request_body: Any) -> str | None:
    if isinstance(request_body, dict):
        model = request_body.get("model")
        if model:
            return str(model)
    return None


def _audit_response_kind(path: str, response_payload: Any) -> str:
    normalized = path.rstrip("/")
    if normalized == _HEALTH_PATH:
        return "health"
    if _is_models_path(path):
        return "models"
    if isinstance(response_payload, dict):
        if "choices" in response_payload:
            return "chat.completion"
        if "error" in response_payload:
            return "error"
    return type(response_payload).__name__


def _extract_route_context(raw_path: str, headers: Any) -> tuple[str | None, str | None]:
    parsed = urlsplit(raw_path)
    query = parse_qs(parsed.query)
    platform = _first_query_value(query, ("platform_name", "platform", "source_platform", "trading_platform"))
    agent = _first_query_value(query, ("agent_name", "agent", "vergex_agent", "strategy_name", "strategy"))

    if not platform:
        platform = _first_header_value(headers, ("x-platform-name", "x-platform", "x-trading-platform"))
    if not agent:
        agent = _first_header_value(headers, ("x-vergex-agent", "x-agent-name", "x-agent", "x-strategy-name"))

    parts = [unquote(part) for part in parsed.path.split("/") if part]
    known_platforms = {"vergex", "nofx"}
    if parts and parts[0].lower() in known_platforms:
        platform = platform or parts[0]
        if len(parts) >= 2 and parts[1].lower() not in {"v1", "chat", "openai", "api"}:
            agent = agent or parts[1]
    elif len(parts) >= 3 and parts[0].lower() == "agent":
        agent = agent or parts[1]
    elif parts and parts[0].lower() not in {"v1", "chat", "openai", "api"}:
        agent = agent or parts[0]
        platform = platform or "vergex"

    return platform, agent


def _first_query_value(query: dict[str, list[str]], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        values = query.get(key)
        if values and values[0].strip():
            return values[0].strip()
    return None


def _first_header_value(headers: Any, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = headers.get(key)
        if value and value.strip():
            return value.strip()
    return None
