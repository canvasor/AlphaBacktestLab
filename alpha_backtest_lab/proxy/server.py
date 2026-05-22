from __future__ import annotations

import json
import hmac
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .config import ProxyConfig
from .prompt_parser import parse_chat_completion_request
from .responses import (
    build_chat_completion_stream_events,
    build_generic_chat_completion,
    is_health_probe_request,
    normalize_tool_call_compatibility,
)
from .store import ProxyStore
from .upstream import forward_debug_request


def create_server(cfg: ProxyConfig) -> ThreadingHTTPServer:
    class AlphaProxyHandler(BaseHTTPRequestHandler):
        server_version = "AlphaBacktestLabProxy/1.0"

        def do_GET(self) -> None:
            self._start_request_audit()
            request_path = _request_path(self.path)
            if not self._authorized():
                self._send_json(
                    {"error": "invalid local proxy api key"},
                    status=HTTPStatus.UNAUTHORIZED,
                    error="invalid local proxy api key",
                )
                return
            if request_path.rstrip("/") == "/healthz":
                self._send_json({"ok": True})
                return
            if _is_models_path(request_path):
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
            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND, error="not found")

        def do_POST(self) -> None:
            self._start_request_audit()
            request_path = _request_path(self.path)
            if not _is_chat_completion_path(request_path):
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND, error="not found")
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
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST, error=str(exc))
                return
            self._request_body_for_audit = body

            started = time.monotonic()
            platform_hint, agent_hint = _extract_route_context(self.path, self.headers)
            parsed = parse_chat_completion_request(
                body,
                agent_hint=agent_hint,
                platform_hint=platform_hint,
            )
            self._parsed_for_audit = parsed
            response_payload: Any
            status_code = HTTPStatus.OK
            upstream_model = None
            error = None

            if is_health_probe_request(parsed, body):
                response_payload = build_generic_chat_completion(parsed, body)
            elif cfg.mode == "debug":
                upstream_model = cfg.upstream_model
                try:
                    response_payload, status_code = forward_debug_request(body, cfg)
                    if int(status_code) >= 400:
                        error = f"upstream HTTP {status_code}"
                        response_payload = build_generic_chat_completion(parsed, body)
                        status_code = HTTPStatus.OK
                    else:
                        response_payload = normalize_tool_call_compatibility(response_payload)
                        fallback_error = _debug_fallback_error(response_payload, body)
                        if fallback_error:
                            error = fallback_error
                            response_payload = build_generic_chat_completion(parsed, body)
                            status_code = HTTPStatus.OK
                except Exception as exc:
                    error = f"upstream failed: {exc}"
                    response_payload = build_generic_chat_completion(parsed, body)
                    status_code = HTTPStatus.OK
            else:
                response_payload = build_generic_chat_completion(parsed, body)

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
                print(f"[alpha_proxy] failed to save capture: {exc}", file=sys.stderr)

            if body.get("stream") is True:
                self._send_stream(response_payload, status=status_code, error=error)
            else:
                self._send_json(response_payload, status=status_code, error=error)

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _authorized(self) -> bool:
            if not cfg.require_auth:
                return True
            token = cfg.local_api_key or ""
            if not token:
                return False
            auth = self.headers.get("authorization", "")
            x_api_key = self.headers.get("x-api-key", "")
            if auth.lower().startswith("bearer ") and hmac.compare_digest(auth[7:].strip(), token):
                return True
            return hmac.compare_digest(x_api_key.strip(), token)

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("content-length") or "0")
            except ValueError as exc:
                raise ValueError("invalid content-length") from exc
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise ValueError(f"invalid json body: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError("json body must be an object")
            return payload

        def _start_request_audit(self) -> None:
            self._request_started_at = time.monotonic()
            self._request_body_for_audit = None
            self._parsed_for_audit = None

        def _send_json(
            self,
            payload: Any,
            status: int | HTTPStatus = HTTPStatus.OK,
            error: str | None = None,
        ) -> None:
            self._save_http_audit(payload=payload, status=status, error=error)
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
            self.send_response(int(status))
            self.send_header("content-type", "text/event-stream; charset=utf-8")
            self.send_header("cache-control", "no-cache")
            self.send_header("connection", "close")
            self.end_headers()
            for event in build_chat_completion_stream_events(payload):
                data = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.wfile.write(b"data: " + data + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def _save_http_audit(
            self,
            *,
            payload: Any,
            status: int | HTTPStatus,
            error: str | None,
        ) -> None:
            try:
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
                print(f"[alpha_proxy] failed to save http audit: {exc}", file=sys.stderr)

    return ThreadingHTTPServer((cfg.host, cfg.port), AlphaProxyHandler)


def _request_path(raw_path: str) -> str:
    return urlsplit(raw_path).path or "/"


def _is_chat_completion_path(path: str) -> bool:
    normalized = path.rstrip("/")
    return normalized in {"/v1/chat/completions", "/chat/completions"} or normalized.endswith(
        ("/v1/chat/completions", "/chat/completions")
    )


def _is_models_path(path: str) -> bool:
    normalized = path.rstrip("/")
    return normalized in {"/v1/models", "/models"} or normalized.endswith(("/v1/models", "/models"))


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
    if normalized == "/healthz":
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
