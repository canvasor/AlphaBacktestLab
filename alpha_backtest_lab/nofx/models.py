from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from alpha_backtest_lab.market.models import (
    TIMEFRAME_MINUTES,
    Candle,
    DatasetStats,
    SymbolMarketSnapshot,
    TimeframeSnapshot,
)


@dataclass(frozen=True)
class NofxRequest:
    id: int
    created_at: datetime
    request_id: str
    prompt_hash: str
    system_prompt: str
    user_prompt: str
    raw_response_json: str | None = None


SymbolSnapshot = SymbolMarketSnapshot


@dataclass(frozen=True)
class NofxSnapshot:
    request_id: int
    captured_at: datetime
    market_time: datetime
    account_equity: float | None
    has_positions: bool
    symbols: dict[str, SymbolSnapshot]
