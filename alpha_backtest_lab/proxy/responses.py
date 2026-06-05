from __future__ import annotations

import copy
import json
import re
import secrets
import time
from typing import Any

from .prompt_parser import ParsedPrompt


_CAPTURE_WAIT_REASONING = "信号模糊，暂无明显趋势，空仓等待明确触发。"
_CAPTURE_HOLD_REASONING = "当前持仓信号未失效，趋势延续但确认度一般，继续持有，等待更明确的止盈、止损或反转信号。"


def build_generic_chat_completion(parsed: ParsedPrompt, request_body: dict[str, Any]) -> dict[str, Any]:
    message, finish_reason = _build_message(parsed, request_body)
    return {
        "id": f"chatcmpl-alpha-proxy-{secrets.token_hex(8)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": parsed.requested_model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }


def is_health_probe_request(parsed: ParsedPrompt, request_body: dict[str, Any]) -> bool:
    if _find_safe_watch_tool(request_body):
        return False
    prompt = (parsed.user_prompt or "").strip()
    return prompt.lower() in {
        "reply with exactly: ok",
        "reply exactly: ok",
        "respond with exactly: ok",
    }


def normalize_tool_call_compatibility(response_payload: Any) -> Any:
    if not isinstance(response_payload, dict):
        return response_payload
    choices = response_payload.get("choices")
    if not isinstance(choices, list):
        return response_payload

    normalized = copy.deepcopy(response_payload)
    for choice in normalized.get("choices", []):
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        tool_calls = _valid_tool_calls(message.get("tool_calls"))
        if not tool_calls:
            message.pop("tool_calls", None)
            continue
        message["tool_calls"] = tool_calls
        first_tool_call = tool_calls[0]
        function = first_tool_call["function"]
        name = function.get("name")
        arguments = function.get("arguments")
        if name and not message.get("function_call"):
            message["function_call"] = {
                "name": str(name),
                "arguments": str(arguments if arguments is not None else "{}"),
            }
        message["content"] = None
        choice["finish_reason"] = "function_call"
    return normalized


def build_chat_completion_stream_events(response_payload: Any) -> list[dict[str, Any]]:
    if not isinstance(response_payload, dict):
        return []
    choices = response_payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return []

    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice, dict) else {}
    if not isinstance(message, dict):
        message = {}

    base = {
        "id": str(response_payload.get("id") or f"chatcmpl-alpha-proxy-{secrets.token_hex(8)}"),
        "object": "chat.completion.chunk",
        "created": int(response_payload.get("created") or time.time()),
        "model": str(response_payload.get("model") or "unknown"),
    }
    events = [
        {
            **base,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
    ]

    delta: dict[str, Any] = {}
    tool_calls = _valid_tool_calls(message.get("tool_calls"))
    if tool_calls:
        delta["tool_calls"] = [
            {
                "index": index,
                "id": tool_call["id"],
                "type": "function",
                "function": tool_call["function"],
            }
            for index, tool_call in enumerate(tool_calls)
        ]
        function_call = message.get("function_call")
        if isinstance(function_call, dict):
            delta["function_call"] = {
                "name": str(function_call.get("name") or tool_calls[0]["function"]["name"]),
                "arguments": str(function_call.get("arguments") or tool_calls[0]["function"]["arguments"]),
            }
        else:
            delta["function_call"] = {
                "name": tool_calls[0]["function"]["name"],
                "arguments": tool_calls[0]["function"]["arguments"],
            }
    else:
        content = message.get("content")
        if content is not None:
            delta["content"] = str(content)

    if delta:
        events.append(
            {
                **base,
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
        )

    finish_reason = "tool_calls" if tool_calls else str(choice.get("finish_reason") or "stop")
    events.append(
        {
            **base,
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
        }
    )
    return events


def _valid_tool_calls(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    valid = []
    for index, tool_call in enumerate(value):
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        arguments = function.get("arguments")
        if not name:
            continue
        if arguments is None:
            arguments = "{}"
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        try:
            json.loads(arguments)
        except Exception:
            continue
        valid.append(
            {
                "id": str(tool_call.get("id") or f"call_alpha_proxy_{secrets.token_hex(6)}"),
                "type": "function",
                "function": {
                    "name": str(name),
                    "arguments": arguments,
                },
            }
        )
    return valid


def _build_message(parsed: ParsedPrompt, request_body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    if is_health_probe_request(parsed, request_body):
        return ({"role": "assistant", "content": "OK"}, "stop")

    tool_name = _find_safe_watch_tool(request_body)
    if tool_name:
        tool_calls = _watch_tool_calls(parsed, tool_name)
        first_function = tool_calls[0]["function"]
        return (
            {
                "role": "assistant",
                "content": None,
                "function_call": {
                    "name": first_function["name"],
                    "arguments": first_function["arguments"],
                },
                "tool_calls": tool_calls,
            },
            "function_call",
        )

    if parsed.platform_name == "Nofx":
        return _build_nofx_capture_message(parsed)

    if (request_body.get("response_format") or {}).get("type") == "json_object":
        return (
            {
                "role": "assistant",
                "content": json.dumps({"actions": [_numeric_watch_action(parsed)]}, ensure_ascii=False, separators=(",", ":")),
            },
            "stop",
        )

    return ({"role": "assistant", "content": _CAPTURE_WAIT_REASONING}, "stop")


def _build_nofx_capture_message(parsed: ParsedPrompt) -> tuple[dict[str, Any], str]:
    position_symbols = _extract_nofx_position_symbols(parsed.user_prompt)
    if position_symbols:
        decisions = [{"symbol": symbol, "action": "hold"} for symbol in position_symbols]
        reasoning = _CAPTURE_HOLD_REASONING
    else:
        symbols = parsed.symbols or [_primary_symbol(parsed)]
        decisions = [{"symbol": symbol, "action": "wait"} for symbol in symbols]
        reasoning = _CAPTURE_WAIT_REASONING

    decision_json = _serialize_nofx_decisions(decisions)
    content = (
        f"<reasoning>\n{reasoning}\n</reasoning>\n\n"
        f"<decision>\n```json\n{decision_json}\n```\n</decision>"
    )
    return ({"role": "assistant", "content": content}, "stop")


def _extract_nofx_position_symbols(prompt: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"(?m)^\s*\d+\.\s+([A-Z0-9]{2,30}(?:USDT|USDC))\s+(?:LONG|SHORT)\b", prompt or ""):
        symbol = match.group(1)
        if symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _serialize_nofx_decisions(decisions: list[dict[str, str]]) -> str:
    payload = json.dumps(decisions, ensure_ascii=False, indent=2)
    parsed = json.loads(payload)
    if not isinstance(parsed, list):
        raise ValueError("nofx decisions must serialize to a JSON array")
    return payload


def _watch_tool_calls(parsed: ParsedPrompt, tool_name: str) -> list[dict[str, Any]]:
    symbols = parsed.symbols or ["UNKNOWN"]
    return [
        {
            "id": f"call_alpha_proxy_{secrets.token_hex(6)}",
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": json.dumps(_watch_action(parsed, symbol), ensure_ascii=False, separators=(",", ":")),
            },
        }
        for symbol in symbols
    ]


def _find_safe_watch_tool(request_body: dict[str, Any]) -> str | None:
    tools = request_body.get("tools")
    if isinstance(tools, list):
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            function = tool.get("function") if tool.get("type") == "function" else None
            name = function.get("name") if isinstance(function, dict) else None
            if name and str(name).lower() in {"watch", "observe", "wait"}:
                return str(name)
    functions = request_body.get("functions")
    if isinstance(functions, list):
        for function in functions:
            if isinstance(function, dict) and str(function.get("name") or "").lower() in {"watch", "observe", "wait"}:
                return str(function["name"])
    return None


def _watch_action(parsed: ParsedPrompt, symbol: str | None = None) -> dict[str, Any]:
    return {
        "symbol": symbol or _primary_symbol(parsed),
        "reasoning": _CAPTURE_WAIT_REASONING,
        "confidence": 50,
    }


def _numeric_watch_action(parsed: ParsedPrompt) -> dict[str, Any]:
    action = _watch_action(parsed)
    action["action"] = 10
    return action


def _primary_symbol(parsed: ParsedPrompt) -> str:
    return parsed.symbols[0] if parsed.symbols else "UNKNOWN"
