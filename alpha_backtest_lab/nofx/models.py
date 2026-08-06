from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


TIMEFRAME_MINUTES = {
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
}


@dataclass(frozen=True)
class NofxRequest:
    id: int
    created_at: datetime
    request_id: str
    prompt_hash: str
    system_prompt: str
    user_prompt: str
    raw_response_json: str | None = None


@dataclass(frozen=True)
class Candle:
    symbol: str
    timeframe: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    observed_at: datetime
    source_request_id: int
    is_current: bool = False

    @property
    def close_time(self) -> datetime:
        return self.timestamp + timedelta(minutes=TIMEFRAME_MINUTES[self.timeframe])

    def price_tuple(self) -> tuple[float, float, float, float, float]:
        return (self.open, self.high, self.low, self.close, self.volume)


@dataclass(frozen=True)
class TimeframeSnapshot:
    timeframe: str
    candles: tuple[Candle, ...]
    indicators: dict[str, tuple[float, ...] | float] = field(default_factory=dict)


@dataclass(frozen=True)
class SymbolSnapshot:
    symbol: str
    current_price: float | None
    open_interest_latest: float | None
    open_interest_average: float | None
    funding_rate: float | None
    timeframes: dict[str, TimeframeSnapshot]


@dataclass(frozen=True)
class NofxSnapshot:
    request_id: int
    captured_at: datetime
    market_time: datetime
    account_equity: float | None
    has_positions: bool
    symbols: dict[str, SymbolSnapshot]


@dataclass
class DatasetStats:
    requests_seen: int = 0
    requests_parsed: int = 0
    parse_errors: int = 0
    candles_seen: int = 0
    current_candles_excluded: int = 0
    not_yet_closed_excluded: int = 0
    duplicate_candles: int = 0
    conflicting_candles: int = 0
    unique_candles: int = 0
    first_request_at: datetime | None = None
    last_request_at: datetime | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
