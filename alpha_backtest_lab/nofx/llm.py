from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol

import requests

from .account import AccountSnapshot, OrderIntent
from .models import NofxRequest, NofxSnapshot
from .parser import NofxPromptError, parse_nofx_prompt
from .strategy import EntrySignal


ALLOWED_ACTIONS = {"open_long", "open_short", "close_long", "close_short", "hold", "wait"}
_DECISION_RE = re.compile(r"<decision>\s*(.*?)\s*</decision>", re.IGNORECASE | re.DOTALL)


class LlmDecisionError(ValueError):
    pass


class LlmProviderCallBudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderResult:
    content: str
    usage: dict[str, Any] = field(default_factory=dict)
    cached: bool = False


@dataclass(frozen=True)
class ValidatedDecision:
    symbol: str
    action: str
    confidence: float | None = None
    leverage: float | None = None
    position_size_usd: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    risk_usd: float | None = None


@dataclass(frozen=True)
class LlmReplayResult:
    stats: dict[str, Any]
    entry_signals: tuple[EntrySignal, ...]
    errors: tuple[dict[str, Any], ...]


class ReplayProvider(Protocol):
    name: str

    def complete(self, request: NofxRequest) -> ProviderResult:
        ...


class CapturedResponseProvider:
    name = "captured"

    def complete(self, request: NofxRequest) -> ProviderResult:
        if not request.raw_response_json:
            raise LlmDecisionError("captured response is missing")
        return ProviderResult(content=extract_chat_content(request.raw_response_json))


class OpenAICompatibleProvider:
    name = "openai-compatible"

    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 120.0,
        strategy_suffix: str = "",
        cache: "ReplayCache | None" = None,
        delay_seconds: float = 0.0,
        max_output_tokens: int = 4096,
        max_retries: int = 2,
        max_network_calls: int | None = None,
        thinking_mode: str | None = None,
    ) -> None:
        if not api_base or not api_key or not model:
            raise ValueError("api_base, api_key, and model are required")
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.strategy_suffix = strategy_suffix.strip()
        self.cache = cache
        self.delay_seconds = max(delay_seconds, 0.0)
        self.max_output_tokens = max(1, max_output_tokens)
        self.max_retries = max(0, max_retries)
        if thinking_mode not in {None, "enabled", "disabled"}:
            raise ValueError("thinking_mode must be 'enabled', 'disabled', or None")
        self.thinking_mode = thinking_mode
        if max_network_calls is not None and max_network_calls < 0:
            raise ValueError("max_network_calls cannot be negative")
        self.max_network_calls = max_network_calls
        self.logical_calls = 0
        self.network_calls = 0

    def complete(self, request: NofxRequest) -> ProviderResult:
        cache_key = self.cache_key(request)
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached:
                return ProviderResult(content=cached[0], usage=cached[1], cached=True)

        self.logical_calls += 1
        system_prompt = request.system_prompt
        if self.strategy_suffix:
            system_prompt = f"{system_prompt}\n\n{self.strategy_suffix}".strip()
        response = None
        for attempt in range(self.max_retries + 1):
            if self.max_network_calls is not None and self.network_calls >= self.max_network_calls:
                raise LlmProviderCallBudgetExceeded(
                    f"provider call budget exhausted after {self.max_network_calls} HTTP attempts"
                )
            self.network_calls += 1
            response = None
            try:
                body = {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": request.user_prompt},
                    ],
                    "stream": False,
                    "temperature": 0,
                    "max_tokens": self.max_output_tokens,
                }
                if self.thinking_mode is not None:
                    body["thinking"] = {"type": self.thinking_mode}
                response = requests.post(
                    f"{self.api_base}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json=body,
                    timeout=self.timeout_seconds,
                )
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    break
                response.raise_for_status()
            except requests.RequestException:
                if not _retryable_failure(response) or attempt >= self.max_retries:
                    raise
                time.sleep(min(2**attempt, 4))
        assert response is not None
        payload = response.json()
        try:
            content = extract_chat_content(payload, allow_reasoning=True)
        except LlmDecisionError as exc:
            content = f"<invalid-response>{exc}</invalid-response>"
        usage = payload.get("usage") if isinstance(payload, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        try:
            finish_reason = payload["choices"][0].get("finish_reason")
        except (KeyError, IndexError, TypeError):
            finish_reason = None
        if finish_reason:
            usage = {**usage, "finish_reason": finish_reason}
        if self.cache:
            self.cache.put(cache_key, content, usage)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        return ProviderResult(content=content, usage=usage)

    def cache_key(self, request: NofxRequest) -> str:
        material = "\0".join(
            (
                self.api_base,
                self.model,
                str(self.max_output_tokens),
                f"thinking={self.thinking_mode}",
                "temperature=0",
                self.strategy_suffix,
                request.system_prompt,
                request.user_prompt,
            )
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def is_cached(self, request: NofxRequest) -> bool:
        return bool(self.cache and self.cache.get(self.cache_key(request)))

    def config_summary(self) -> dict[str, object]:
        return {
            "provider": self.name,
            "model": self.model,
            "temperature": 0,
            "max_output_tokens": self.max_output_tokens,
            "max_retries": self.max_retries,
            "thinking_mode": self.thinking_mode,
            "logical_calls": self.logical_calls,
            "network_calls": self.network_calls,
            "max_network_calls": self.max_network_calls,
            "api_key_configured": bool(self.api_key),
        }


class OllamaCloudProvider(OpenAICompatibleProvider):
    """Ollama native chat provider with explicit thinking control."""

    name = "ollama-cloud"

    def __init__(self, **kwargs: Any) -> None:
        api_base = str(kwargs.pop("api_base", ""))
        super().__init__(api_base=_ollama_native_base(api_base), **kwargs)

    def complete(self, request: NofxRequest) -> ProviderResult:
        cache_key = self.cache_key(request)
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached:
                return ProviderResult(content=cached[0], usage=cached[1], cached=True)

        self.logical_calls += 1
        system_prompt = request.system_prompt
        if self.strategy_suffix:
            system_prompt = f"{system_prompt}\n\n{self.strategy_suffix}".strip()
        response = None
        for attempt in range(self.max_retries + 1):
            if self.max_network_calls is not None and self.network_calls >= self.max_network_calls:
                raise LlmProviderCallBudgetExceeded(
                    f"provider call budget exhausted after {self.max_network_calls} HTTP attempts"
                )
            self.network_calls += 1
            response = None
            try:
                body: dict[str, Any] = {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": request.user_prompt},
                    ],
                    "stream": False,
                    "options": {
                        "temperature": 0,
                        "num_predict": self.max_output_tokens,
                    },
                }
                if self.thinking_mode is not None:
                    body["think"] = self.thinking_mode == "enabled"
                tools = _request_tools(request)
                if tools:
                    body["tools"] = tools
                response = requests.post(
                    f"{self.api_base}/api/chat",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=self.timeout_seconds,
                )
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    break
                response.raise_for_status()
            except requests.RequestException:
                if not _retryable_failure(response) or attempt >= self.max_retries:
                    raise
                time.sleep(min(2**attempt, 4))
        assert response is not None
        payload = response.json()
        telemetry_errors: list[str] = []
        done_reason = payload.get("done_reason")
        if payload.get("done") is not True:
            telemetry_errors.append("response is not complete")
        if done_reason not in {"stop", "length"}:
            telemetry_errors.append("response has an unrecognized done_reason")
        prompt_tokens = _usage_integer(payload.get("prompt_eval_count"))
        completion_tokens = _usage_integer(payload.get("eval_count"))
        if prompt_tokens is None or prompt_tokens <= 0:
            telemetry_errors.append("prompt_eval_count must be a positive integer")
        if completion_tokens is None or completion_tokens <= 0:
            telemetry_errors.append("eval_count must be a positive integer")
        try:
            content, thinking_present = extract_ollama_content(payload, allow_reasoning=True)
        except LlmDecisionError as exc:
            telemetry_errors.append(str(exc))
            content = ""
            thinking_present = False
        if telemetry_errors:
            content = f"<invalid-response>{'; '.join(telemetry_errors)}</invalid-response>"
        prompt_tokens = prompt_tokens or 0
        completion_tokens = completion_tokens or 0
        usage: dict[str, Any] = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "complete_responses": 0 if telemetry_errors else 1,
        }
        if isinstance(done_reason, str) and done_reason:
            usage["finish_reason"] = done_reason
        if thinking_present:
            usage["thinking_responses"] = 1
        if self.cache:
            self.cache.put(cache_key, content, usage)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        return ProviderResult(content=content, usage=usage)

    def cache_key(self, request: NofxRequest) -> str:
        material = "\0".join(
            (
                "ollama-native-chat-v3",
                self.api_base,
                self.model,
                str(self.max_output_tokens),
                f"thinking={self.thinking_mode}",
                "temperature=0",
                self.strategy_suffix,
                request.system_prompt,
                request.user_prompt,
                json.dumps(
                    _request_tools(request),
                    ensure_ascii=True,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


class ReplayCache:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_replay_cache (
                cache_key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self.conn.commit()

    def get(self, cache_key: str) -> tuple[str, dict[str, Any]] | None:
        row = self.conn.execute(
            "SELECT content, usage_json FROM llm_replay_cache WHERE cache_key = ?", (cache_key,)
        ).fetchone()
        if not row:
            return None
        try:
            usage = json.loads(row[1])
        except json.JSONDecodeError:
            usage = {}
        return str(row[0]), usage if isinstance(usage, dict) else {}

    def put(self, cache_key: str, content: str, usage: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO llm_replay_cache(cache_key, content, usage_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                cache_key,
                content,
                json.dumps(usage, ensure_ascii=False, separators=(",", ":")),
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def extract_chat_content(payload: str | dict[str, Any], *, allow_reasoning: bool = False) -> str:
    if isinstance(payload, str):
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return payload
    else:
        value = payload
    try:
        message = value["choices"][0]["message"]
        content = message.get("content")
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmDecisionError("response does not contain choices[0].message.content") from exc
    if (not isinstance(content, str) or not content.strip()) and allow_reasoning:
        reasoning = message.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning.strip():
            content = reasoning
    if not isinstance(content, str) or not content.strip():
        raise LlmDecisionError("response content is empty")
    return content


def extract_ollama_content(
    payload: dict[str, Any], *, allow_reasoning: bool = False
) -> tuple[str, bool]:
    try:
        message = payload["message"]
        content = message.get("content")
        thinking = message.get("thinking")
    except (KeyError, TypeError) as exc:
        raise LlmDecisionError("response does not contain message.content") from exc
    thinking_present = isinstance(thinking, str) and bool(thinking.strip())
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        normalized: list[dict[str, Any]] = []
        for index, call in enumerate(tool_calls):
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                raise LlmDecisionError(f"invalid Ollama tool call at index {index}")
            function = call["function"]
            name = function.get("name")
            arguments = function.get("arguments")
            if not isinstance(name, str) or not name or not isinstance(arguments, dict):
                raise LlmDecisionError(f"invalid Ollama tool function at index {index}")
            normalized.append(
                {
                    "id": str(call.get("id") or f"ollama_{index}"),
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }
            )
        content = json.dumps(
            {"choices": [{"message": {"content": content or "", "tool_calls": normalized}}]},
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
    if (not isinstance(content, str) or not content.strip()) and allow_reasoning and thinking_present:
        content = thinking
    if not isinstance(content, str) or not content.strip():
        raise LlmDecisionError("response content is empty")
    return content, thinking_present


def _request_tools(request: Any) -> list[dict[str, Any]]:
    raw = getattr(request, "raw_request_json", None)
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LlmDecisionError("request tools JSON is invalid") from exc
    tools = payload.get("tools") if isinstance(payload, dict) else None
    if tools is None:
        return []
    if not isinstance(tools, list) or not all(isinstance(tool, dict) for tool in tools):
        raise LlmDecisionError("request tools must be a JSON array of objects")
    return tools


def _ollama_native_base(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return base.rstrip("/")


def _usage_integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _retryable_failure(response: Any) -> bool:
    if response is None:
        return True
    status_code = getattr(response, "status_code", None)
    return status_code == 429 or (isinstance(status_code, int) and status_code >= 500)


def parse_decisions(content: str) -> list[dict[str, Any]]:
    match = _DECISION_RE.search(content or "")
    if not match:
        raise LlmDecisionError("missing <decision> block")
    block = match.group(1).strip()
    block = re.sub(r"^```(?:json)?\s*", "", block, flags=re.IGNORECASE)
    block = re.sub(r"\s*```$", "", block)
    start = block.find("[")
    end = block.rfind("]")
    if start < 0 or end < start:
        raise LlmDecisionError("decision block does not contain a JSON array")
    try:
        value = json.loads(block[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LlmDecisionError(f"decision JSON is invalid: {exc.msg}") from exc
    if not isinstance(value, list):
        raise LlmDecisionError("decision JSON must be an array")
    if not all(isinstance(item, dict) for item in value):
        raise LlmDecisionError("every decision must be an object")
    return value


def validate_decisions(
    decisions: list[dict[str, Any]],
    snapshot: NofxSnapshot,
    account: AccountSnapshot | None = None,
    *,
    managed_risk: bool = False,
) -> tuple[list[ValidatedDecision], list[str]]:
    valid: list[ValidatedDecision] = []
    errors: list[str] = []
    open_count = 0
    for index, raw in enumerate(decisions):
        symbol = str(raw.get("symbol") or "").upper().strip()
        action = str(raw.get("action") or "").lower().strip()
        prefix = f"decision[{index}]"
        if action not in ALLOWED_ACTIONS:
            errors.append(f"{prefix}: unsupported action {action!r}")
            continue
        if symbol not in snapshot.symbols:
            errors.append(f"{prefix}: symbol {symbol!r} is not in the captured candidate set")
            continue
        decision = ValidatedDecision(
            symbol=symbol,
            action=action,
            confidence=_number(raw.get("confidence")),
            leverage=_number(raw.get("leverage")),
            position_size_usd=_number(raw.get("position_size_usd")),
            stop_loss=_number(raw.get("stop_loss")),
            take_profit=_number(raw.get("take_profit")),
            risk_usd=_number(raw.get("risk_usd")),
        )
        if action.startswith("open_"):
            open_count += 1
            errors.extend(
                _validate_open(
                    prefix,
                    decision,
                    snapshot,
                    account,
                    managed_risk=managed_risk,
                )
            )
            if account and (account.position is not None or account.pending_order is not None):
                errors.append(f"{prefix}: cannot open while a position or order exists")
        elif action.startswith("close_") and account:
            expected_side = "long" if action == "close_long" else "short"
            if account.position is None:
                errors.append(f"{prefix}: cannot close without a position")
            elif account.position.symbol != symbol or account.position.side != expected_side:
                errors.append(f"{prefix}: close action does not match the simulated position")
        valid.append(decision)
    if open_count > 1:
        errors.append("at most one open decision is allowed per request")
    if errors:
        return [], errors
    return valid, []


def replay_requests(requests: Iterable[NofxRequest], provider: ReplayProvider) -> LlmReplayResult:
    counters: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    errors: list[dict[str, Any]] = []
    entry_signals: list[EntrySignal] = []
    token_usage: Counter[str] = Counter()
    for request in requests:
        counters["requests_seen"] += 1
        try:
            snapshot = parse_nofx_prompt(request)
            counters["requests_parsed"] += 1
            result = provider.complete(request)
            counters["cache_hits" if result.cached else "provider_calls"] += 1
            for key, value in result.usage.items():
                if isinstance(value, (int, float)):
                    token_usage[key] += value
            raw_decisions = parse_decisions(result.content)
            decisions, validation_errors = validate_decisions(raw_decisions, snapshot)
            if validation_errors:
                raise LlmDecisionError("; ".join(validation_errors))
            counters["valid_responses"] += 1
            for decision in decisions:
                action_counts[decision.action] += 1
                signal = _entry_signal(decision, snapshot, request.created_at)
                if signal:
                    entry_signals.append(signal)
        except (LlmDecisionError, NofxPromptError, requests.RequestException) as exc:
            counters["invalid_responses"] += 1
            if len(errors) < 20:
                errors.append({"request_id": request.id, "created_at": request.created_at.isoformat(), "error": str(exc)})

    stats: dict[str, Any] = dict(counters)
    stats["provider"] = provider.name
    stats["actions"] = dict(sorted(action_counts.items()))
    stats["usage"] = dict(token_usage)
    stats["entry_signal_count"] = len(entry_signals)
    return LlmReplayResult(
        stats=stats,
        entry_signals=tuple(sorted(entry_signals, key=lambda signal: (signal.signal_at, signal.symbol))),
        errors=tuple(errors),
    )


def _validate_open(
    prefix: str,
    decision: ValidatedDecision,
    snapshot: NofxSnapshot,
    account: AccountSnapshot | None = None,
    *,
    managed_risk: bool = False,
) -> list[str]:
    errors: list[str] = []
    required = {
        "confidence": decision.confidence,
        "leverage": decision.leverage,
    }
    if not managed_risk:
        required.update(
            {
                "position_size_usd": decision.position_size_usd,
                "stop_loss": decision.stop_loss,
                "take_profit": decision.take_profit,
                "risk_usd": decision.risk_usd,
            }
        )
    missing = [key for key, value in required.items() if value is None]
    if missing:
        return [f"{prefix}: missing numeric fields {', '.join(missing)}"]
    assert decision.confidence is not None
    assert decision.leverage is not None
    if decision.confidence < 84:
        errors.append(f"{prefix}: confidence must be >= 84")
    if not 0 < decision.leverage <= 2:
        errors.append(f"{prefix}: leverage must be in (0, 2]")
    if managed_risk:
        return errors

    assert decision.position_size_usd is not None
    assert decision.risk_usd is not None
    assert decision.stop_loss is not None
    assert decision.take_profit is not None
    if decision.position_size_usd <= 0:
        errors.append(f"{prefix}: position_size_usd must be positive")
    if decision.risk_usd <= 0:
        errors.append(f"{prefix}: risk_usd must be positive")
    equity = account.equity if account else snapshot.account_equity
    if equity and decision.position_size_usd > equity * 0.5 + 1e-9:
        errors.append(f"{prefix}: position_size_usd exceeds 50% of account equity")
    market = snapshot.symbols[decision.symbol]
    price = market.current_price
    if not price or price <= 0:
        errors.append(f"{prefix}: current market price is unavailable")
        return errors
    if decision.action == "open_long":
        risk = price - decision.stop_loss
        reward = decision.take_profit - price
    else:
        risk = decision.stop_loss - price
        reward = price - decision.take_profit
    if risk <= 0 or reward <= 0:
        errors.append(f"{prefix}: stop_loss/take_profit are on the wrong side of current price")
    elif reward / risk < 3.0:
        errors.append(f"{prefix}: reward/risk must be >= 3.0")
    return errors


def decision_to_order(
    decision: ValidatedDecision,
    decision_at: datetime,
    *,
    managed_risk: bool = False,
    atr: float | None = None,
) -> OrderIntent:
    if (
        managed_risk
        and decision.action.startswith("open_")
        and (atr is None or not math.isfinite(atr) or atr <= 0)
    ):
        raise LlmDecisionError("managed-risk open requires a positive finite ATR")

    return OrderIntent(
        decision_at=decision_at,
        symbol=decision.symbol,
        action=decision.action,
        score=decision.confidence or 0.0,
        reason=f"validated LLM {decision.action}",
        leverage=decision.leverage or 1.0,
        position_size_usd=None if managed_risk else decision.position_size_usd,
        risk_usd=None if managed_risk else decision.risk_usd,
        stop_loss=None if managed_risk else decision.stop_loss,
        take_profit=None if managed_risk else decision.take_profit,
        atr=atr if managed_risk else None,
    )


def _entry_signal(
    decision: ValidatedDecision,
    snapshot: NofxSnapshot,
    signal_at: datetime,
) -> EntrySignal | None:
    if decision.action not in {"open_long", "open_short"}:
        return None
    market = snapshot.symbols[decision.symbol]
    price = market.current_price
    if not price or decision.stop_loss is None or decision.take_profit is None:
        return None
    stop_distance = abs(price - decision.stop_loss)
    reward_distance = abs(decision.take_profit - price)
    notional_fraction = (
        decision.position_size_usd / snapshot.account_equity
        if decision.position_size_usd is not None and snapshot.account_equity
        else None
    )
    frame = market.timeframes.get("15m")
    atr = None
    if frame:
        raw_atr = frame.indicators.get("atr14")
        if isinstance(raw_atr, float):
            atr = raw_atr
    return EntrySignal(
        signal_at=signal_at,
        symbol=decision.symbol,
        side="long" if decision.action == "open_long" else "short",
        reference_price=price,
        atr=atr or max(stop_distance / 1.2, price * 0.0025),
        score=decision.confidence or 84.0,
        reason=f"validated LLM {decision.action}",
        stop_distance_fraction=stop_distance / price,
        reward_risk=reward_distance / stop_distance,
        notional_fraction=notional_fraction,
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None
