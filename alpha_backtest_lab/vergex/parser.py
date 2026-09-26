from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import Candle, TimeframeSnapshot

from .models import FormingPeriod, VergexSnapshot, VergexSymbolSnapshot
from .profiles import get_agent_profile


class VergexPromptError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


_TIMESTAMP_RE = re.compile(
    r"(?m)^\*\*Timestamp\*\*:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+UTC\s*$"
)
_SYMBOL_RE = re.compile(r"(?m)^###\s+([A-Z0-9]{2,40}(?:USDT|USDC))\s*$")
_TIMEFRAME_RE = re.compile(
    r"(?m)^####\s+([A-Z0-9]{2,40}(?:USDT|USDC))\s+\((5m|15m|30m|1h|4h|1d)\)\s*$",
    re.IGNORECASE,
)
_SCORE_RE = re.compile(r"AI500 Smart Score\s*\(Score\s+([-+0-9.eE]+)\)", re.IGNORECASE)
_SIGNAL_SOURCES_RE = re.compile(r"(?mi)^\*\*Signal Sources\*\*:\s*(.+?)\s*$")
_SIGNAL_FLOW_RE = re.compile(
    r"\bFlow\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*([KMB]?)\b", re.IGNORECASE
)
_CURRENT_PRICE_RE = re.compile(
    r"(?mi)^-[ \t]*Current Price:[ \t]*([-+0-9.eE]+)"
    r"(?:[ \t]+(WARNING:[^\n]*))?[ \t]*$"
)
_MIN_ORDER_RE = re.compile(
    r"(?mi)^\*\*Min Order Size\*\*:\s*([-+0-9.eE]+)\s+USDT"
    r"(?:\s*\(([-+0-9.eE]+)\s+coins\))?\s*$"
)
_FORMING_RE = re.compile(
    r"(?ms)\*\*Current period \(forming, not yet closed\):\*\*\s*\n"
    r"-\s*Period:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+UTC\s*"
    r"(?:→|->)\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+UTC\s*"
    r"\((5m|15m|30m|1h|4h|1d)\).*?\n"
    r"-\s*Current price:\s*([-+0-9.eE]+)"
)
_TABLE_TIME_RE = re.compile(
    r"^(?:(\d{4})-)?(\d{2})-(\d{2})\s+(\d{2}):(\d{2})$"
)
_SYMBOL_TOKEN_RE = re.compile(r"\b[A-Z0-9]{2,40}(?:USDT|USDC)\b")
_H4_RE = re.compile(r"(?m)^####\s+.+$")
# Some source venues round or revise the open independently from high/low.  A
# bounded outward repair is conservative for range/risk calculations; larger
# violations remain hard failures and are reported by the audit.
OHLC_ROUNDING_TOLERANCE = 0.005


def parse_vergex_prompt(request: CapturedRequest) -> VergexSnapshot:
    if request.platform_name != "Vergex":
        raise VergexPromptError("wrong_platform", request.platform_name)
    profile = get_agent_profile(request.agent_name)
    text = request.user_prompt or ""
    market_time = _parse_market_time(text)
    account = _parse_metric_section(text, "Account Summary", required=True)
    performance = _parse_metric_section(text, "Performance Statistics", required=True)
    positions = _parse_optional_table_section(text, "Current Positions")
    orders = _parse_optional_table_section(text, "Open Orders")
    market_section = _extract_h2_section(text, "Market Data", required=True)
    symbol_matches = list(_SYMBOL_RE.finditer(market_section))
    if not symbol_matches:
        raise VergexPromptError("missing_symbols", "Market Data contains no candidates")

    symbols: dict[str, VergexSymbolSnapshot] = {}
    for index, match in enumerate(symbol_matches):
        symbol = match.group(1).upper()
        end = symbol_matches[index + 1].start() if index + 1 < len(symbol_matches) else len(market_section)
        section = market_section[match.end() : end]
        symbols[symbol] = _parse_symbol(
            request=request,
            symbol=symbol,
            section=section,
            market_time=market_time,
        )

    for symbol, snapshot in symbols.items():
        missing = set(profile.required_timeframes) - set(snapshot.timeframes)
        if missing:
            raise VergexPromptError(
                "missing_timeframe",
                f"{symbol} missing {','.join(sorted(missing))} for {profile.agent_name}",
            )

    raw_request = _strict_json_object(request.raw_request_json)
    tools = raw_request.get("tools")
    if not isinstance(tools, list) or not tools:
        functions = raw_request.get("functions")
        tools = functions if isinstance(functions, list) and functions else None
    tools_hash = _sha256_json(tools) if tools else None
    system_hash = _sha256_text(request.system_prompt)
    strategy_text = request.system_prompt.split("## Risk Management Rules", 1)[0]
    normalized_strategy = "\n".join(line.strip() for line in strategy_text.splitlines() if line.strip())
    excluded = _parse_excluded_symbols(text)
    excluded.update(symbol for symbol, value in symbols.items() if value.metadata.get("price_warning"))
    return VergexSnapshot(
        request_id=request.id,
        captured_at=request.created_at,
        market_time=market_time,
        agent_name=request.agent_name,
        account=account,
        performance=performance,
        positions=positions,
        open_orders=orders,
        symbols=symbols,
        excluded_symbols=frozenset(excluded),
        system_prompt_sha256=system_hash,
        strategy_rule_sha256=_sha256_text(normalized_strategy),
        tools_schema_sha256=tools_hash,
    )


def _parse_market_time(text: str) -> datetime:
    match = _TIMESTAMP_RE.search(text)
    if not match:
        raise VergexPromptError("missing_timestamp", "missing Trading Context timestamp")
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError as exc:
        raise VergexPromptError("invalid_timestamp", match.group(1)) from exc


def _parse_symbol(
    *,
    request: CapturedRequest,
    symbol: str,
    section: str,
    market_time: datetime,
) -> VergexSymbolSnapshot:
    score = _optional_float_match(_SCORE_RE, section)
    signal_match = _SIGNAL_SOURCES_RE.search(section)
    signal_sources = signal_match.group(1).strip() if signal_match else None
    signal_flow = _signal_flow_value(signal_sources)
    overview = section.split("####", 1)[0]
    if re.search(
        r"(?mi)^-[ \t]*Current Price:[^\n]*\(note: not a live price[^\n]*source kline_close_fallback",
        overview,
    ):
        raise VergexPromptError("stale_price_fallback", f"{symbol} overview uses non-live kline close")
    price_match = _CURRENT_PRICE_RE.search(overview)
    if price_match is None:
        raise VergexPromptError("missing_current_price", f"{symbol} missing overview price")
    current_price = _strict_float(price_match.group(1), "invalid_market_value")
    price_warning = price_match.group(2)
    min_order_match = _MIN_ORDER_RE.search(section)
    min_notional = _strict_float(min_order_match.group(1), "invalid_min_order") if min_order_match else None
    min_quantity = (
        _strict_float(min_order_match.group(2), "invalid_min_quantity")
        if min_order_match and min_order_match.group(2)
        else None
    )
    if current_price <= 0 or (min_notional is not None and min_notional <= 0):
        raise VergexPromptError("invalid_market_value", f"{symbol} price/minimum must be positive")

    timeframe_matches = list(_TIMEFRAME_RE.finditer(section))
    timeframes: dict[str, TimeframeSnapshot] = {}
    forming_periods: dict[str, FormingPeriod] = {}
    rounding_repairs = 0
    for index, match in enumerate(timeframe_matches):
        heading_symbol = match.group(1).upper()
        timeframe = match.group(2).lower()
        if heading_symbol != symbol:
            raise VergexPromptError("timeframe_symbol_mismatch", f"{heading_symbol} != {symbol}")
        if timeframe in timeframes:
            raise VergexPromptError("duplicate_timeframe", f"{symbol}/{timeframe}")
        next_h4 = _H4_RE.search(section, match.end())
        end = next_h4.start() if next_h4 else len(section)
        body = section[match.end() : end]
        candles, repairs = _parse_bar_table(
            body=body,
            request=request,
            symbol=symbol,
            timeframe=timeframe,
            market_time=market_time,
        )
        rounding_repairs += repairs
        timeframes[timeframe] = TimeframeSnapshot(timeframe=timeframe, candles=tuple(candles))
        forming_periods[timeframe] = _parse_forming_period(
            body=body,
            symbol=symbol,
            expected_timeframe=timeframe,
            market_time=market_time,
        )
    if not timeframes:
        raise VergexPromptError("missing_timeframes", symbol)
    funding_row = _parse_h4_table_row(section, "Funding Rates", symbol)
    oi_row = _parse_h4_table_row(section, "Open Interest", symbol)
    netflow_row = _parse_h4_table_row(section, "Institution Netflow", symbol)
    funding_rate = _percent_value(funding_row.get("Rate")) if funding_row else None
    oi_latest = _optional_table_float(oi_row.get("OI")) if oi_row else None
    oi_notional = _optional_table_float(oi_row.get("OI (USDT)")) if oi_row else None
    oi_changes = {
        key.removesuffix(" Chg"): value
        for key, raw in oi_row.items()
        if key.endswith(" Chg") and (value := _percent_value(raw)) is not None
    }
    netflow = {
        key: value
        for key, raw in netflow_row.items()
        if key != "Symbol" and (value := _optional_table_float(raw)) is not None
    }
    return VergexSymbolSnapshot(
        symbol=symbol,
        current_price=current_price,
        open_interest_latest=oi_latest,
        open_interest_average=None,
        funding_rate=funding_rate,
        timeframes=timeframes,
        metadata={
            **({"price_warning": price_warning} if price_warning else {}),
            "ohlc_rounding_repairs": rounding_repairs,
            "signal_sources": signal_sources,
            "signal_flow_usd": signal_flow,
            "open_interest_notional": oi_notional,
            "open_interest_changes_pct": oi_changes,
            "institution_netflow": netflow,
        },
        ai500_score=score,
        min_order_notional=min_notional,
        min_order_quantity=min_quantity,
        forming_periods=forming_periods,
    )


def _parse_bar_table(
    *,
    body: str,
    request: CapturedRequest,
    symbol: str,
    timeframe: str,
    market_time: datetime,
) -> tuple[list[Candle], int]:
    candles: list[Candle] = []
    seen: set[datetime] = set()
    rounding_repairs = 0
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != 6 or not _TABLE_TIME_RE.fullmatch(cells[0]):
            continue
        timestamp = _past_candle_time(cells[0], market_time)
        values = [_strict_float(cell, "invalid_ohlcv") for cell in cells[1:]]
        open_price, high, low, close, volume = values
        if any(not math.isfinite(value) for value in values):
            raise VergexPromptError("nonfinite_ohlcv", f"{symbol}/{timeframe}/{cells[0]}")
        if min(open_price, high, low, close) <= 0 or volume < 0:
            raise VergexPromptError("invalid_ohlcv", f"{symbol}/{timeframe}/{cells[0]}")
        expected_high = max(open_price, low, close)
        expected_low = min(open_price, high, close)
        scale = max(expected_high, 1e-12)
        if high < expected_high:
            if (expected_high - high) / scale > OHLC_ROUNDING_TOLERANCE:
                raise VergexPromptError("invalid_ohlc_bounds", f"{symbol}/{timeframe}/{cells[0]}")
            high = expected_high
            rounding_repairs += 1
        if low > expected_low:
            if (low - expected_low) / scale > OHLC_ROUNDING_TOLERANCE:
                raise VergexPromptError("invalid_ohlc_bounds", f"{symbol}/{timeframe}/{cells[0]}")
            low = expected_low
            rounding_repairs += 1
        candle = Candle(
            symbol=symbol,
            timeframe=timeframe,
            timestamp=timestamp,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=volume,
            observed_at=request.created_at,
            source_request_id=request.id,
        )
        if candle.close_time > market_time:
            raise VergexPromptError(
                "future_closed_candle", f"{symbol}/{timeframe}/{timestamp.isoformat()}"
            )
        if timestamp in seen:
            raise VergexPromptError("duplicate_prompt_candle", f"{symbol}/{timeframe}/{cells[0]}")
        seen.add(timestamp)
        candles.append(candle)
    if not candles:
        raise VergexPromptError("missing_bars", f"{symbol}/{timeframe}")
    if len(candles) > 512:
        raise VergexPromptError("too_many_bars", f"{symbol}/{timeframe}: {len(candles)}")
    return candles, rounding_repairs


def _parse_forming_period(
    *, body: str, symbol: str, expected_timeframe: str, market_time: datetime
) -> FormingPeriod:
    match = _FORMING_RE.search(body)
    if not match:
        raise VergexPromptError("missing_forming_period", f"{symbol}/{expected_timeframe}")
    start = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    end = datetime.strptime(match.group(2), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    timeframe = match.group(3).lower()
    price = _strict_float(match.group(4), "invalid_forming_price")
    if timeframe != expected_timeframe or not start <= market_time < end or price <= 0:
        raise VergexPromptError(
            "invalid_forming_period",
            f"{symbol}/{expected_timeframe}: {start.isoformat()}..{end.isoformat()}",
        )
    return FormingPeriod(symbol=symbol, timeframe=timeframe, start=start, end=end, current_price=price)


def _parse_metric_section(
    text: str, heading: str, *, required: bool
) -> dict[str, float | str]:
    section = _extract_h2_section(text, heading, required=required)
    values: dict[str, float | str] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 2 or cells[0] in {"Metric", "---"} or set(cells[0]) == {"-"}:
            continue
        key = cells[0]
        raw = cells[1]
        numeric = raw[:-1] if raw.endswith("%") else raw
        try:
            parsed = float(numeric)
            values[key] = parsed
        except ValueError:
            values[key] = raw
    if required and not values:
        raise VergexPromptError("missing_metric_rows", heading)
    return values


def _parse_optional_table_section(text: str, heading: str) -> tuple[dict[str, str], ...]:
    section = _extract_h2_section(text, heading, required=False)
    if not section or section.strip().lower() in {"none", "n/a"}:
        return ()
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in section.splitlines()
        if line.strip().startswith("|")
    ]
    if len(rows) < 2:
        return ()
    headers = rows[0]
    result: list[dict[str, str]] = []
    for row in rows[1:]:
        if len(row) == len(headers) and not _is_separator_row(row):
            result.append(dict(zip(headers, row)))
    return tuple(result)


def _parse_h4_table_row(text: str, heading: str, symbol: str) -> dict[str, str]:
    match = re.search(rf"(?m)^####\s+{re.escape(heading)}\s*$", text)
    if not match:
        return {}
    next_heading = _H4_RE.search(text, match.end())
    end = next_heading.start() if next_heading else len(text)
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in text[match.end() : end].splitlines()
        if line.strip().startswith("|")
    ]
    if len(rows) < 2:
        return {}
    headers = rows[0]
    for row in rows[1:]:
        if len(row) == len(headers) and not _is_separator_row(row) and row[0].upper() == symbol:
            return dict(zip(headers, row))
    return {}


def _is_separator_row(row: list[str]) -> bool:
    return all(cell and not cell.strip("-: ") for cell in row)


def _extract_h2_section(text: str, heading: str, *, required: bool) -> str:
    match = re.search(rf"(?m)^##\s+{re.escape(heading)}\s*$", text)
    if not match:
        if required:
            raise VergexPromptError("missing_section", heading)
        return ""
    next_heading = re.search(r"(?m)^##\s+.+$", text[match.end() :])
    end = match.end() + next_heading.start() if next_heading else len(text)
    return text[match.end() : end]


def _parse_excluded_symbols(text: str) -> set[str]:
    section = _extract_h2_section(text, "Excluded Coins", required=False)
    return {token.upper() for token in _SYMBOL_TOKEN_RE.findall(section)}


def _past_candle_time(raw: str, reference: datetime) -> datetime:
    match = _TABLE_TIME_RE.fullmatch(raw)
    if not match:
        raise VergexPromptError("invalid_candle_time", raw)
    explicit_year, month, day, hour, minute = match.groups()
    years = [int(explicit_year)] if explicit_year else [reference.year - 1, reference.year]
    candidates: list[datetime] = []
    for year in years:
        try:
            candidate = datetime(
                year, int(month), int(day), int(hour), int(minute), tzinfo=timezone.utc
            )
        except ValueError:
            continue
        if candidate <= reference:
            candidates.append(candidate)
    if not candidates:
        raise VergexPromptError("invalid_candle_time", raw)
    return max(candidates)


def _required_float_match(pattern: re.Pattern[str], text: str, code: str) -> float:
    match = pattern.search(text)
    if not match:
        raise VergexPromptError(code, "value not found")
    return _strict_float(match.group(1), code)


def _optional_float_match(pattern: re.Pattern[str], text: str) -> float | None:
    match = pattern.search(text)
    return _strict_float(match.group(1), "invalid_number") if match else None


def _strict_float(value: str, code: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise VergexPromptError(code, str(value)) from exc
    if not math.isfinite(parsed):
        raise VergexPromptError(code, str(value))
    return parsed


def _signal_flow_value(value: str | None) -> float | None:
    if value is None:
        return None
    match = _SIGNAL_FLOW_RE.search(value)
    if not match:
        return None
    number = _strict_float(match.group(1), "invalid_signal_flow")
    multiplier = {"": 1.0, "K": 1_000.0, "M": 1_000_000.0, "B": 1_000_000_000.0}[
        match.group(2).upper()
    ]
    return number * multiplier


def _optional_table_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value.replace(",", ""))
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _percent_value(value: str | None) -> float | None:
    if value is None:
        return None
    raw = value.strip()
    parsed = _optional_table_float(raw.removesuffix("%"))
    if parsed is None:
        return None
    return parsed / 100.0 if raw.endswith("%") else parsed


def _strict_json_object(value: str) -> dict[str, Any]:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise VergexPromptError("duplicate_json_key", key)
            result[key] = item
        return result

    try:
        parsed = json.loads(value, object_pairs_hook=reject_duplicates)
    except json.JSONDecodeError as exc:
        raise VergexPromptError("invalid_request_json", str(exc)) from exc
    if not isinstance(parsed, dict):
        raise VergexPromptError("invalid_request_json", "root is not an object")
    return parsed


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256_text(canonical)
