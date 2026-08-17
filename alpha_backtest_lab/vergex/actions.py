from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping


class VergexActionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class VergexAction:
    name: str
    call_id: str
    symbol: str | None = None
    side: str | None = None
    quantity: float | None = None
    quantity_type: str = "USDT"
    leverage: float | None = None
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    position_id: str | None = None
    order_id: str | None = None
    priority: int = 100
    confidence: int | None = None
    reasoning: str = ""
    take_profit_fraction: float = 1.0


_SYMBOL_RE = re.compile(r"^[^\s,;:|/\\]{1,30}(?:USDT|USDC)$", re.IGNORECASE)
_REQUIRED = {
    "hold": {"symbol", "side"},
    "watch": {"symbol"},
    "open_long": {"symbol", "quantity", "leverage"},
    "open_short": {"symbol", "quantity", "leverage"},
    "close_position": {"symbol", "side", "position_id"},
    "add_position": {"symbol", "side", "quantity", "leverage"},
    "reduce_position": {"symbol", "side", "quantity", "position_id"},
    "update_stop_loss": {"symbol", "side", "stop_loss", "position_id"},
    "update_take_profit": {"symbol", "side", "take_profit", "position_id"},
    "cancel_order": {"order_id"},
}
_COMMON = {"confidence", "priority", "reasoning"}
_ALLOWED = {
    "hold": {"symbol", "side"} | _COMMON,
    "watch": {"symbol"} | _COMMON,
    "open_long": {
        "symbol", "quantity", "quantity_type", "leverage", "price", "stop_loss", "take_profit"
    } | _COMMON,
    "open_short": {
        "symbol", "quantity", "quantity_type", "leverage", "price", "stop_loss", "take_profit"
    } | _COMMON,
    "close_position": {"symbol", "side", "position_id", "quantity", "quantity_type"} | _COMMON,
    "add_position": {
        "symbol", "side", "quantity", "quantity_type", "leverage", "price", "stop_loss", "take_profit"
    } | _COMMON,
    "reduce_position": {"symbol", "side", "quantity", "quantity_type", "position_id"} | _COMMON,
    "update_stop_loss": {"symbol", "side", "stop_loss", "position_id"} | _COMMON,
    "update_take_profit": {"symbol", "side", "take_profit", "position_id"} | _COMMON,
    "cancel_order": {"order_id", "symbol"} | _COMMON,
}
_MANAGED_ALLOWED = {
    "hold": {"symbol", "side"},
    "watch": {"symbol"},
    "open_long": {"symbol", "leverage"},
    "open_short": {"symbol", "leverage"},
    "close_position": {"symbol", "side", "position_id"},
}


def parse_action_response(
    payload: str | Mapping[str, Any], *, managed_risk: bool = False
) -> tuple[VergexAction, ...]:
    root = _strict_object(payload) if isinstance(payload, str) else dict(payload)
    choices = root.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise VergexActionError("missing_choices", "OpenAI response has no first choice")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise VergexActionError("missing_message", "first choice has no message object")
    calls = message.get("tool_calls")
    raw_calls: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(calls, list) and calls:
        for index, call in enumerate(calls):
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                raise VergexActionError("invalid_tool_call", str(index))
            raw_calls.append((str(call.get("id") or f"tool_{index}"), call["function"]))
    elif isinstance(message.get("function_call"), dict):
        raw_calls.append(("legacy_0", message["function_call"]))
    else:
        raise VergexActionError("missing_tool_calls", "response did not select a tool")
    return tuple(
        _parse_call(call_id, function, managed_risk=managed_risk)
        for call_id, function in raw_calls
    )


def validate_action_context(
    action: VergexAction,
    *,
    candidate_symbols: set[str] | frozenset[str],
    positions: Mapping[str, tuple[str, str]],
    pending_order_ids: set[str] | frozenset[str],
    max_position_leverage: float,
    long_only: bool,
) -> None:
    candidates = {symbol.upper() for symbol in candidate_symbols}
    existing_symbols = {symbol for symbol, _side in positions.values()}
    if action.symbol and action.name != "cancel_order":
        allowed_symbols = candidates | existing_symbols
        if action.symbol not in allowed_symbols:
            raise VergexActionError("symbol_not_available", action.symbol)
    if action.name.startswith("open_") and action.symbol not in candidates:
        raise VergexActionError("symbol_not_candidate", str(action.symbol))
    if long_only and action.name == "open_short":
        raise VergexActionError("long_only", action.name)
    if action.leverage is not None and action.leverage > max_position_leverage:
        raise VergexActionError("leverage_exceeded", str(action.leverage))
    if action.position_id:
        position = positions.get(action.position_id)
        if position is None:
            raise VergexActionError("unknown_position", action.position_id)
        if position != (action.symbol, action.side):
            raise VergexActionError("position_mismatch", action.position_id)
    if action.name == "add_position":
        matching = [
            position_id
            for position_id, identity in positions.items()
            if identity == (action.symbol, action.side)
        ]
        if len(matching) != 1:
            raise VergexActionError("position_not_unique", f"{action.symbol}/{action.side}")
    if action.name == "cancel_order" and action.order_id not in pending_order_ids:
        raise VergexActionError("unknown_order", str(action.order_id))


def _parse_call(
    call_id: str, function: Mapping[str, Any], *, managed_risk: bool
) -> VergexAction:
    name = function.get("name")
    if not isinstance(name, str) or name not in _REQUIRED:
        raise VergexActionError("unknown_action", str(name))
    if managed_risk and name not in _MANAGED_ALLOWED:
        raise VergexActionError("action_not_managed", name)
    raw_arguments = function.get("arguments", {})
    if isinstance(raw_arguments, str):
        arguments = _strict_object(raw_arguments)
    elif isinstance(raw_arguments, dict):
        arguments = raw_arguments
    else:
        raise VergexActionError("invalid_arguments", name)
    required = (
        {"symbol", "leverage"}
        if managed_risk and name in {"open_long", "open_short"}
        else _REQUIRED[name]
    )
    missing = required - set(arguments)
    if missing:
        raise VergexActionError("missing_argument", f"{name}: {','.join(sorted(missing))}")
    allowed = _MANAGED_ALLOWED[name] if managed_risk else _ALLOWED[name]
    unknown = set(arguments) - allowed
    if unknown:
        raise VergexActionError("unknown_argument", f"{name}: {','.join(sorted(unknown))}")

    symbol = arguments.get("symbol")
    if symbol is not None:
        if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
            raise VergexActionError("invalid_symbol", str(symbol))
        symbol = symbol.upper()
    side = arguments.get("side")
    if side is not None:
        if not isinstance(side, str) or side.upper() not in {"LONG", "SHORT"}:
            raise VergexActionError("invalid_side", str(side))
        side = side.lower()
    quantity_type = arguments.get("quantity_type", "USDT")
    if not isinstance(quantity_type, str) or quantity_type.upper() not in {
        "USDT", "COINS", "PERCENT"
    }:
        raise VergexActionError("invalid_quantity_type", str(quantity_type))
    quantity = _optional_positive(arguments, "quantity")
    leverage = _optional_positive(arguments, "leverage")
    if leverage is not None and not leverage.is_integer():
        raise VergexActionError("invalid_leverage", str(leverage))
    if quantity is not None and quantity_type.upper() == "PERCENT" and quantity > 100:
        raise VergexActionError("invalid_quantity", "PERCENT quantity cannot exceed 100")
    price = _optional_nonnegative(arguments, "price")
    stop_loss = _optional_positive(arguments, "stop_loss")
    take_profit = _optional_positive(arguments, "take_profit")
    confidence = arguments.get("confidence")
    if confidence is not None and (
        isinstance(confidence, bool) or not isinstance(confidence, int) or not 0 <= confidence <= 100
    ):
        raise VergexActionError("invalid_confidence", str(confidence))
    priority = arguments.get("priority", 100)
    if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
        raise VergexActionError("invalid_priority", str(priority))
    reasoning = arguments.get("reasoning", "")
    if not isinstance(reasoning, str):
        raise VergexActionError("invalid_reasoning", "reasoning must be <= 100 characters")
    if len(reasoning) > 100:
        raise VergexActionError("invalid_reasoning", "reasoning must be <= 100 characters")
    position_id = _optional_id(arguments, "position_id")
    order_id = _optional_id(arguments, "order_id")
    return VergexAction(
        name=name,
        call_id=call_id,
        symbol=symbol,
        side=side,
        quantity=quantity,
        quantity_type=quantity_type.upper(),
        leverage=leverage,
        price=price if price else None,
        stop_loss=stop_loss,
        take_profit=take_profit,
        position_id=position_id,
        order_id=order_id,
        priority=priority,
        confidence=confidence,
        reasoning=reasoning,
    )


def _strict_object(value: str) -> dict[str, Any]:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise VergexActionError("duplicate_json_key", key)
            result[key] = item
        return result

    try:
        parsed = json.loads(value, object_pairs_hook=reject_duplicates)
    except json.JSONDecodeError as exc:
        raise VergexActionError("invalid_json", str(exc)) from exc
    if not isinstance(parsed, dict):
        raise VergexActionError("invalid_json", "root is not an object")
    return parsed


def _optional_positive(values: Mapping[str, Any], key: str) -> float | None:
    if key not in values:
        return None
    value = _number(values[key], key)
    if value <= 0:
        raise VergexActionError(f"invalid_{key}", str(value))
    return value


def _optional_nonnegative(values: Mapping[str, Any], key: str) -> float | None:
    if key not in values:
        return None
    value = _number(values[key], key)
    if value < 0:
        raise VergexActionError(f"invalid_{key}", str(value))
    return value


def _number(value: Any, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VergexActionError(f"invalid_{key}", str(value))
    parsed = float(value)
    if not math.isfinite(parsed):
        raise VergexActionError(f"invalid_{key}", str(value))
    return parsed


def _optional_id(values: Mapping[str, Any], key: str) -> str | None:
    if key not in values:
        return None
    value = values[key]
    if not isinstance(value, str) or not value or len(value) > 128:
        raise VergexActionError(f"invalid_{key}", str(value))
    return value
