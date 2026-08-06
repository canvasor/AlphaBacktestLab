from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class ParsedPrompt:
    requested_model: str
    platform_name: str
    agent_name: str
    prompt_agent_name: Optional[str]
    system_prompt: str
    user_prompt: str
    market_timestamp: Optional[str]
    symbols: list[str]
    prompt_hash: str
    snapshot: dict[str, Any]


def parse_chat_completion_request(
    body: dict[str, Any],
    agent_hint: Optional[str] = None,
    platform_hint: Optional[str] = None,
) -> ParsedPrompt:
    requested_model = str(body.get("model") or "UNKNOWN").strip() or "UNKNOWN"
    system_parts: list[str] = []
    user_parts: list[str] = []

    messages = body.get("messages") or []
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "").lower()
            text = _content_to_text(message.get("content"))
            if not text:
                continue
            if role in {"system", "developer"}:
                system_parts.append(text)
            elif role == "user":
                user_parts.append(text)

    system_prompt = "\n\n".join(system_parts).strip()
    user_prompt = "\n\n".join(user_parts).strip()
    if not user_prompt and messages:
        user_prompt = "\n\n".join(
            _content_to_text(item.get("content"))
            for item in messages
            if isinstance(item, dict) and str(item.get("role") or "").lower() not in {"system", "developer"}
        ).strip()

    prompt_agent_name = _extract_prompt_agent_name(system_prompt + "\n" + user_prompt)
    platform_name = (
        _extract_body_platform_name(body)
        or _clean_platform_name(platform_hint)
        or "UNKNOWN"
    )
    agent_name = (
        _extract_body_agent_name(body)
        or _clean_agent_name(agent_hint)
        or prompt_agent_name
        or "UNKNOWN"
    )
    market_timestamp = _extract_market_timestamp(user_prompt)
    symbols = _extract_symbols(user_prompt)
    prompt_hash = _prompt_hash(system_prompt, user_prompt)
    snapshot = {
        "platform_name": platform_name,
        "market_timestamp": market_timestamp,
        "symbols": symbols,
        "system_prompt_chars": len(system_prompt),
        "user_prompt_chars": len(user_prompt),
        "prompt_agent_name": prompt_agent_name,
    }

    return ParsedPrompt(
        requested_model=requested_model,
        platform_name=platform_name,
        agent_name=agent_name,
        prompt_agent_name=prompt_agent_name,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        market_timestamp=market_timestamp,
        symbols=symbols,
        prompt_hash=prompt_hash,
        snapshot=snapshot,
    )


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") in {"text", "input_text"}:
                    parts.append(str(item.get("text") or ""))
                elif "text" in item:
                    parts.append(str(item.get("text") or ""))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
            else:
                parts.append(str(item))
        return "\n".join(part for part in parts if part).strip()
    return str(content)


def _extract_prompt_agent_name(text: str) -> Optional[str]:
    match = re.search(r"(?im)\bAgent\s*[:：]\s*([A-Za-z0-9_.:-]+)", text or "")
    return _clean_agent_name(match.group(1)) if match else None


def _extract_body_agent_name(body: dict[str, Any]) -> Optional[str]:
    for key in ("agent_name", "agent", "vergex_agent", "strategy_name", "strategy"):
        value = _clean_agent_name(body.get(key))
        if value:
            return value

    metadata = body.get("metadata")
    if isinstance(metadata, dict):
        for key in ("agent_name", "agent", "vergex_agent", "strategy_name", "strategy"):
            value = _clean_agent_name(metadata.get(key))
            if value:
                return value
    return None


def _extract_body_platform_name(body: dict[str, Any]) -> Optional[str]:
    for key in ("platform_name", "platform", "source_platform", "trading_platform"):
        value = _clean_platform_name(body.get(key))
        if value:
            return value

    metadata = body.get("metadata")
    if isinstance(metadata, dict):
        for key in ("platform_name", "platform", "source_platform", "trading_platform"):
            value = _clean_platform_name(metadata.get(key))
            if value:
                return value
    return None


def _clean_platform_name(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "_", text)
    canonical = {
        "vergex": "Vergex",
        "nofx": "Nofx",
    }
    return canonical.get(cleaned.lower(), cleaned)


def _clean_agent_name(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "_", text)
    canonical = {
        "kronos": "Kronos",
        "nexus": "Nexus",
    }
    return canonical.get(cleaned.lower(), cleaned)


def _extract_market_timestamp(text: str) -> Optional[str]:
    match = re.search(r"(?im)^\s*\*{0,2}(?:Timestamp|Time)\*{0,2}\s*[:：]\s*(.+?)(?:\s+\|\s+.*)?\s*$", text or "")
    if not match:
        return None
    raw = match.group(1).strip()
    return _normalize_timestamp(raw)


def _normalize_timestamp(raw: str) -> str:
    value = raw.strip()
    if value.endswith(" UTC"):
        value = value[:-4].strip()
        try:
            dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
            return dt.replace(tzinfo=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        except ValueError:
            return raw
    if value.endswith("Z"):
        return value
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo:
            return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except ValueError:
        pass
    return raw


def _extract_symbols(text: str) -> list[str]:
    symbols = set()
    patterns = [
        r"(?m)^#{3,6}\s+([A-Z0-9]{2,30}(?:USDT|USDC))\b",
        r"(?im)^===\s*([A-Z0-9]{2,30}(?:USDT|USDC))\s+Market Data\s*===",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text or ""):
            symbols.add(match.group(1))
    return sorted(symbols)


def _prompt_hash(system_prompt: str, user_prompt: str) -> str:
    payload = json.dumps(
        {"system_prompt": system_prompt or "", "user_prompt": user_prompt or ""},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
