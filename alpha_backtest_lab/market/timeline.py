from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from .models import Candle, DatasetStats, MarketDataset, SymbolMarketSnapshot


class MarketSnapshot(Protocol):
    symbols: dict[str, SymbolMarketSnapshot]


@dataclass(frozen=True)
class MarketUpdate:
    completed_bars: tuple[Candle, ...]
    current_bars: dict[str, Candle]
    mark_prices: dict[str, float]
    decision_due: bool


class RollingMarketState:
    """Retain a bounded, first-observation view of completed prompt candles."""

    def __init__(
        self,
        max_bars_per_series: int = 512,
        decision_delay_minutes: int = 20,
        decision_timeframe: str = "15m",
    ) -> None:
        if max_bars_per_series < 50:
            raise ValueError("max_bars_per_series must be at least 50")
        if decision_timeframe not in {"5m", "15m", "30m", "1h", "4h", "1d"}:
            raise ValueError("unsupported decision_timeframe")
        self.max_bars_per_series = max_bars_per_series
        self.decision_delay = timedelta(minutes=decision_delay_minutes)
        self.decision_timeframe = decision_timeframe
        self._bars: dict[tuple[str, str], dict[datetime, Candle]] = defaultdict(dict)
        self.conflicting_candles = 0
        self.duplicate_candles = 0

    def observe(self, snapshot: MarketSnapshot, as_of: datetime) -> MarketUpdate:
        newly_completed: list[Candle] = []
        current_bars: dict[str, Candle] = {}
        mark_prices: dict[str, float] = {}
        for symbol, market in snapshot.symbols.items():
            if market.current_price is not None:
                mark_prices[symbol] = market.current_price
            for timeframe, frame in market.timeframes.items():
                key = (symbol, timeframe)
                stored = self._bars[key]
                for candle in frame.candles:
                    if candle.is_current:
                        if timeframe == self.decision_timeframe and candle.timestamp <= as_of:
                            current_bars[symbol] = candle
                        continue
                    if candle.close_time > as_of:
                        continue
                    existing = stored.get(candle.timestamp)
                    if existing is not None:
                        if existing.price_tuple() == candle.price_tuple():
                            self.duplicate_candles += 1
                        else:
                            self.conflicting_candles += 1
                        continue
                    stored[candle.timestamp] = candle
                    newly_completed.append(candle)
                self._trim(stored)
        recent_decision_bars = [
            candle
            for candle in newly_completed
            if candle.timeframe == self.decision_timeframe
            and timedelta(0) <= as_of - candle.close_time <= self.decision_delay
        ]
        return MarketUpdate(
            completed_bars=tuple(
                sorted(newly_completed, key=lambda candle: (candle.close_time, candle.symbol))
            ),
            current_bars=current_bars,
            mark_prices=mark_prices,
            decision_due=bool(recent_decision_bars),
        )

    def to_dataset(self) -> MarketDataset:
        candles = {
            key: tuple(stored[timestamp] for timestamp in sorted(stored))
            for key, stored in self._bars.items()
        }
        return MarketDataset(
            candles=candles,
            stats=DatasetStats(unique_candles=sum(map(len, candles.values()))),
        )

    def _trim(self, stored: dict[datetime, Candle]) -> None:
        overflow = len(stored) - self.max_bars_per_series
        if overflow <= 0:
            return
        for timestamp in sorted(stored)[:overflow]:
            del stored[timestamp]
