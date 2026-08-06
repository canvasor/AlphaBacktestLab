from __future__ import annotations

import re
from datetime import datetime, timezone

from .models import Candle, NofxRequest, NofxSnapshot, SymbolSnapshot, TimeframeSnapshot


class NofxPromptError(ValueError):
    pass


_MARKET_TIME_RE = re.compile(
    r"(?m)^\s*(?:Time|Timestamp)\s*:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})(?:\s+UTC)?\b"
)
_MARKET_START_RE = re.compile(r"(?m)^===\s*([A-Z0-9]{2,30}(?:USDT|USDC))\s+Market Data\s*===\s*$")
_TIMEFRAME_RE = re.compile(r"(?m)^===\s*(15M|30M|1H|4H)\s+Timeframe\b[^=]*===\s*$", re.IGNORECASE)
_CANDLE_RE = re.compile(
    r"^\s*(\d{2}-\d{2})\s+(\d{2}:\d{2})\s+"
    r"([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+"
    r"([-+0-9.eE]+)\s+([-+0-9.eE]+)(.*)$"
)
_CURRENT_PRICE_RE = re.compile(r"\bcurrent_price\s*=\s*([-+0-9.eE]+)", re.IGNORECASE)
_OI_RE = re.compile(
    r"Open Interest:\s*Latest:\s*([-+0-9.eE]+)\s+Average:\s*([-+0-9.eE]+)", re.IGNORECASE
)
_FUNDING_RE = re.compile(r"Funding Rate:\s*([-+0-9.eE]+)", re.IGNORECASE)
_ACCOUNT_RE = re.compile(r"(?m)^Account:\s*Equity\s+([-+0-9.eE]+)")
_INDICATOR_RE = re.compile(
    r"(?m)^(EMA20|EMA50|MACD|RSI7|RSI14|ATR14|BOLL Upper|BOLL Middle|BOLL Lower):\s*(.+?)\s*$",
    re.IGNORECASE,
)
_TIMEFRAME_NAMES = {"15M": "15m", "30M": "30m", "1H": "1h", "4H": "4h"}


def parse_nofx_prompt(request: NofxRequest) -> NofxSnapshot:
    text = request.user_prompt or ""
    market_time = _parse_market_time(text)
    market_matches = list(_MARKET_START_RE.finditer(text))
    if not market_matches:
        raise NofxPromptError("no NOFX market-data sections found")

    symbols: dict[str, SymbolSnapshot] = {}
    for index, match in enumerate(market_matches):
        symbol = match.group(1).upper()
        end = market_matches[index + 1].start() if index + 1 < len(market_matches) else len(text)
        section = text[match.end() : end]
        symbols[symbol] = _parse_symbol_section(
            section=section,
            symbol=symbol,
            request=request,
            market_time=market_time,
        )

    account_match = _ACCOUNT_RE.search(text)
    positions_match = re.search(r"(?ms)^Current Positions:\s*(.*?)\n\s*## Candidate Coins", text)
    positions_text = positions_match.group(1).strip() if positions_match else ""
    return NofxSnapshot(
        request_id=request.id,
        captured_at=request.created_at,
        market_time=market_time,
        account_equity=_to_float(account_match.group(1)) if account_match else None,
        has_positions=bool(positions_text and positions_text.lower() != "none"),
        symbols=symbols,
    )


def _parse_market_time(text: str) -> datetime:
    match = _MARKET_TIME_RE.search(text)
    if not match:
        raise NofxPromptError("missing Time/Timestamp header")
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise NofxPromptError(f"invalid market time: {match.group(1)}") from exc


def _parse_symbol_section(
    *,
    section: str,
    symbol: str,
    request: NofxRequest,
    market_time: datetime,
) -> SymbolSnapshot:
    current_price = _match_float(_CURRENT_PRICE_RE, section)
    oi_match = _OI_RE.search(section)
    funding_rate = _match_float(_FUNDING_RE, section)
    timeframe_matches = list(_TIMEFRAME_RE.finditer(section))
    timeframes: dict[str, TimeframeSnapshot] = {}

    for index, match in enumerate(timeframe_matches):
        timeframe = _TIMEFRAME_NAMES[match.group(1).upper()]
        end = timeframe_matches[index + 1].start() if index + 1 < len(timeframe_matches) else len(section)
        body = section[match.end() : end]
        candles = _parse_candles(
            body=body,
            symbol=symbol,
            timeframe=timeframe,
            request=request,
            market_time=market_time,
        )
        indicators = _parse_indicators(body)
        timeframes[timeframe] = TimeframeSnapshot(
            timeframe=timeframe,
            candles=tuple(candles),
            indicators=indicators,
        )

    return SymbolSnapshot(
        symbol=symbol,
        current_price=current_price,
        open_interest_latest=_to_float(oi_match.group(1)) if oi_match else None,
        open_interest_average=_to_float(oi_match.group(2)) if oi_match else None,
        funding_rate=funding_rate,
        timeframes=timeframes,
    )


def _parse_candles(
    *,
    body: str,
    symbol: str,
    timeframe: str,
    request: NofxRequest,
    market_time: datetime,
) -> list[Candle]:
    candles: list[Candle] = []
    for line in body.splitlines():
        match = _CANDLE_RE.match(line)
        if not match:
            continue
        values = [_to_float(match.group(i)) for i in range(3, 8)]
        if any(value is None for value in values):
            continue
        timestamp = _nearest_candle_time(match.group(1), match.group(2), market_time)
        candles.append(
            Candle(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=timestamp,
                open=values[0],
                high=values[1],
                low=values[2],
                close=values[3],
                volume=values[4],
                observed_at=request.created_at,
                source_request_id=request.id,
                is_current="current" in match.group(8).lower(),
            )
        )
    return candles


def _parse_indicators(body: str) -> dict[str, tuple[float, ...] | float]:
    indicators: dict[str, tuple[float, ...] | float] = {}
    for match in _INDICATOR_RE.finditer(body):
        key = match.group(1).lower().replace(" ", "_")
        raw = match.group(2).strip()
        if raw.startswith("[") and raw.endswith("]"):
            values = tuple(
                value
                for part in raw[1:-1].split(",")
                if (value := _to_float(part.strip())) is not None
            )
            indicators[key] = values
        else:
            value = _to_float(raw)
            if value is not None:
                indicators[key] = value
    return indicators


def _nearest_candle_time(month_day: str, hour_minute: str, reference: datetime) -> datetime:
    month, day = (int(part) for part in month_day.split("-"))
    hour, minute = (int(part) for part in hour_minute.split(":"))
    candidates: list[datetime] = []
    for year in (reference.year - 1, reference.year, reference.year + 1):
        try:
            candidates.append(datetime(year, month, day, hour, minute, tzinfo=timezone.utc))
        except ValueError:
            continue
    if not candidates:
        raise NofxPromptError(f"invalid candle time: {month_day} {hour_minute}")
    return min(candidates, key=lambda value: abs((value - reference).total_seconds()))


def _match_float(pattern: re.Pattern[str], text: str) -> float | None:
    match = pattern.search(text)
    return _to_float(match.group(1)) if match else None


def _to_float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
