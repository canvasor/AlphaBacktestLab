from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_BOILERPLATE_MARKERS = (
    "## Risk Management Rules",
    "## Pending Limit Order Protection Rules",
    "## Language Requirement",
)

STRATEGY_PARAMETER_MARKERS = (
    "仓位管理",
)

DEFAULT_STRATEGY_NAMES = {
    "template": "模板",
    "proxy": "AI500 中风险偏好",
    "proxyv2": "AI500 高风险偏好",
    "stocks": "美股",
}


@dataclass(frozen=True)
class StrategyParameters:
    data_source: str
    symbols: tuple[str, ...]
    excluded_coins: tuple[str, ...]
    decision_cycle: str
    position_mode: str
    max_position_leverage: str
    max_account_leverage: str
    hard_stop: str
    kline: str
    technical_indicators: tuple[str, ...]
    statistical_data: tuple[str, ...]


@dataclass(frozen=True)
class PromptLogicExtraction:
    platform_name: str
    agent_name: str
    strategy_name: str
    endpoint: str
    source_request_id: int
    source_created_at: str
    prompt_hash: str
    prompt_logic: str
    parameters: StrategyParameters
    markers: tuple[str, ...]
    boilerplate_found: bool


def normalize_prompt_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def derive_boilerplate_markers(template_prompt_logic: str, template_system_prompt: str) -> list[str]:
    template_logic = normalize_prompt_text(template_prompt_logic)
    template_system = normalize_prompt_text(template_system_prompt)
    if not template_logic:
        raise ValueError("template prompt logic is empty")

    logic_index = template_system.find(template_logic)
    if logic_index < 0:
        raise ValueError("template prompt logic was not found in the latest template request system prompt")

    suffix = template_system[logic_index + len(template_logic) :]
    markers: list[str] = []
    for match in re.finditer(r"(?m)^##\s+.+$", suffix):
        marker = match.group(0).strip()
        if marker not in markers:
            markers.append(marker)

    if markers:
        return markers

    return [marker for marker in DEFAULT_BOILERPLATE_MARKERS if marker in suffix]


def extract_prompt_logic(system_prompt: str, markers: Sequence[str]) -> str:
    prompt = normalize_prompt_text(system_prompt)
    stop_markers = [*STRATEGY_PARAMETER_MARKERS, *markers]
    marker_positions = [prompt.find(marker) for marker in stop_markers if marker and prompt.find(marker) >= 0]
    if not marker_positions:
        return prompt
    return prompt[: min(marker_positions)].strip()


def extract_latest_prompt_logic(
    *,
    db_path: str | Path,
    template_path: str | Path,
    platform_name: str,
    template_agent: str,
    strategy_agents: Sequence[str],
) -> list[PromptLogicExtraction]:
    template_prompt_logic = Path(template_path).read_text(encoding="utf-8")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        template_row = _fetch_latest_prompt_row(conn, platform_name, template_agent)
        if template_row is None:
            raise ValueError(f"no captured template request found for {platform_name}/{template_agent}")

        markers = tuple(derive_boilerplate_markers(template_prompt_logic, template_row["system_prompt"] or ""))
        results: list[PromptLogicExtraction] = []
        for agent_name in strategy_agents:
            row = _fetch_latest_prompt_row(conn, platform_name, agent_name)
            if row is None:
                raise ValueError(f"no captured strategy request found for {platform_name}/{agent_name}")
            system_prompt = row["system_prompt"] or ""
            prompt_logic = _clean_prompt_logic(extract_prompt_logic(system_prompt, markers))
            results.append(
                PromptLogicExtraction(
                    platform_name=row["platform_name"],
                    agent_name=row["agent_name"],
                    strategy_name=_strategy_name(row["agent_name"]),
                    endpoint=row["endpoint"],
                    source_request_id=int(row["id"]),
                    source_created_at=row["created_at"],
                    prompt_hash=row["prompt_hash"],
                    prompt_logic=prompt_logic,
                    parameters=_extract_strategy_parameters(row),
                    markers=markers,
                    boilerplate_found=prompt_logic != normalize_prompt_text(system_prompt),
                )
            )
        return results
    finally:
        conn.close()


def render_strategy_markdown(result: PromptLogicExtraction) -> str:
    params = result.parameters
    technical_indicators = " / ".join(params.technical_indicators)
    statistical_data = " / ".join(params.statistical_data)
    symbols = ", ".join(params.symbols)
    excluded_coins = ", ".join(params.excluded_coins)

    return "\n".join(
        [
            f"## {result.strategy_name}",
            "",
            "### 1. 交易范围",
            f"数据源：{params.data_source}",
            f"候选币种：{symbols}",
            f"排除币种：{excluded_coins}",
            "",
            "### 2. 基础规则",
            f"- AI决策周期：{params.decision_cycle}",
            f"- 仓位模式：{params.position_mode}",
            f"- 最大仓位杠杆： {params.max_position_leverage}",
            f"- 账户最大杠杆： {params.max_account_leverage}",
            f"- 硬止损：{params.hard_stop}",
            "",
            "### 3. 市场数据",
            f"- K线：{params.kline}",
            f"- 技术指标：{technical_indicators}",
            f"- 统计数据：{statistical_data}",
            "",
            "### 5. Prompt Logic",
            result.prompt_logic,
        ]
    ).rstrip() + "\n"


def _clean_prompt_logic(prompt_logic: str) -> str:
    prompt_logic = re.sub(
        r"通过实时监控\s+[^\n]+?\s+的 AI500 指标数据",
        "通过实时监控当前 AI500 候选池的 AI500 指标数据",
        prompt_logic,
    )
    prompt_logic = prompt_logic.replace("综合评分 与", "综合评分与")
    return prompt_logic.strip()


def _fetch_latest_prompt_row(conn: sqlite3.Connection, platform_name: str, agent_name: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, platform_name, agent_name, endpoint, symbols_json, system_prompt, user_prompt, prompt_hash, created_at
        FROM proxy_llm_requests
        WHERE lower(platform_name) = lower(?)
          AND lower(agent_name) = lower(?)
          AND system_prompt IS NOT NULL
          AND length(system_prompt) > 0
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (platform_name, agent_name),
    ).fetchone()


def _extract_strategy_parameters(row: sqlite3.Row) -> StrategyParameters:
    system_prompt = row["system_prompt"] or ""
    user_prompt = row["user_prompt"] or ""
    combined = system_prompt + "\n" + user_prompt

    max_position_leverage = _extract_line_value(r"Max Altcoin Leverage:\s*([^\n]+)", system_prompt)
    if not max_position_leverage:
        max_position_leverage = _extract_line_value(r"山寨币使用\s*([^，。\n]+)", system_prompt)
    max_account_leverage = _extract_line_value(r"Max Account Leverage[^:\n]*:\s*([^\n]+)", system_prompt)
    hard_stop = _extract_line_value(r"(?m)^-\s*Hard Stop[^:\n]*:\s*([^\n]+)", system_prompt)

    return StrategyParameters(
        data_source=_extract_data_source(combined, row["agent_name"]),
        symbols=_extract_symbols(row),
        excluded_coins=_extract_excluded_coins(combined),
        decision_cycle="15 min",
        position_mode=_extract_position_mode(system_prompt),
        max_position_leverage=_normalize_leverage(max_position_leverage),
        max_account_leverage=_normalize_leverage(max_account_leverage),
        hard_stop=_normalize_percent(hard_stop),
        kline=_extract_kline(user_prompt),
        technical_indicators=_extract_technical_indicators(user_prompt),
        statistical_data=_extract_statistical_data(user_prompt),
    )


def _extract_data_source(text: str, agent_name: str) -> str:
    sources: list[str] = []
    for match in re.finditer(r"\*\*Signal Sources\*\*:\s*([^\n]+)", text, flags=re.IGNORECASE):
        source = match.group(1).strip()
        if "AI500" in source.upper():
            source = "AI500"
        if source and source not in sources:
            sources.append(source)
    if sources:
        return " / ".join(sources)
    if agent_name.lower() != "stocks":
        return "AI500"
    return ""


def _extract_symbols(row: sqlite3.Row) -> tuple[str, ...]:
    system_prompt = row["system_prompt"] or ""
    user_prompt = row["user_prompt"] or ""
    match = re.search(r"通过实时监控\s+([^\n]+?)\s+的 AI500 指标数据", system_prompt)
    if match:
        symbols = tuple(part.strip() for part in re.split(r"[,，]", match.group(1)) if part.strip())
        if symbols:
            return symbols

    symbols = _parse_symbols(row["symbols_json"])
    if symbols:
        return symbols

    market_symbols: list[str] = []
    for match in re.finditer(r"(?m)^###\s+([A-Z][A-Z0-9]{1,30}(?:USDC|USDT)?)\s*$", user_prompt):
        symbol = match.group(1)
        if symbol not in market_symbols:
            market_symbols.append(symbol)
    return tuple(market_symbols)


def _parse_symbols(symbols_json: str) -> tuple[str, ...]:
    try:
        symbols = json.loads(symbols_json or "[]")
    except json.JSONDecodeError:
        return ()
    if not isinstance(symbols, list):
        return ()
    return tuple(str(symbol) for symbol in symbols if symbol)


def _extract_excluded_coins(text: str) -> tuple[str, ...]:
    for pattern in (r"Excluded Coins\s*[:：]\s*([^\n]+)", r"排除币种\s*[:：]\s*([^\n]+)"):
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        value = match.group(1).strip()
        if not value or value.lower() in {"none", "n/a", "无"}:
            return ()
        return tuple(part.strip() for part in re.split(r"[,，/]", value) if part.strip())
    return ()


def _extract_line_value(pattern: str, text: str) -> str:
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).strip().split("—", 1)[0].strip().rstrip("。")


def _extract_position_mode(system_prompt: str) -> str:
    if re.search(r"保证金模式\s*[:：]\s*Cross", system_prompt, flags=re.IGNORECASE):
        return "全仓"
    if re.search(r"保证金模式\s*[:：]\s*Isolated", system_prompt, flags=re.IGNORECASE):
        return "逐仓"
    return "全仓"


def _normalize_leverage(value: str) -> str:
    match = re.search(r"(\d+(?:\.\d+)?)\s*x?", value or "", flags=re.IGNORECASE)
    if not match:
        return ""
    number = match.group(1)
    if number.endswith(".0"):
        number = number[:-2]
    return f"{number}x"


def _normalize_percent(value: str) -> str:
    match = re.search(r"(\d+(?:\.\d+)?)\s*%", value or "")
    if not match:
        return ""
    number = match.group(1)
    if number.endswith(".0"):
        number = number[:-2]
    return f"{number}%"


def _extract_kline(user_prompt: str) -> str:
    matches = re.findall(r"####\s+[A-Z0-9]+(?:USDT|USDC)?\s*\(([^)]+)\)", user_prompt)
    unique = []
    for match in matches:
        if match not in unique:
            unique.append(match)
    primary = " / ".join(unique) if unique else "15m"
    return f"{primary} (1m|5m|15m|1h|4h|1d)"


def _extract_technical_indicators(user_prompt: str) -> tuple[str, ...]:
    checks = [
        ("RSI14", r"RSI\s*14|RSI14"),
        ("MACD", r"\bMACD\b"),
        ("BB", r"BB\s+Upper|Bollinger|\bBB\b"),
        ("EMA20", r"EMA\s*20|EMA20"),
        ("EMA50", r"EMA\s*50|EMA50"),
        ("ATR", r"ATR\s*\(?14\)?|\bATR\b"),
    ]
    return tuple(name for name, pattern in checks if re.search(pattern, user_prompt, flags=re.IGNORECASE))


def _extract_statistical_data(user_prompt: str) -> tuple[str, ...]:
    stats: list[str] = []
    if re.search(r"Open Interest|\bOI\b", user_prompt, flags=re.IGNORECASE):
        stats.append("OI")
    if re.search(r"Netflow", user_prompt, flags=re.IGNORECASE):
        stats.append("Netflow")
    if re.search(r"Funding Rates?", user_prompt, flags=re.IGNORECASE):
        stats.append("Funding Rates")
    return tuple(stats)


def _strategy_name(agent_name: str) -> str:
    return DEFAULT_STRATEGY_NAMES.get(agent_name.lower(), agent_name)
