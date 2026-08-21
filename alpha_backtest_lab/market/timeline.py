from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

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

    def retain_symbols(self, symbols: set[str]) -> int:
        """Drop inactive history so a persistent session has bounded symbol cardinality."""
        stale = [key for key in self._bars if key[0] not in symbols]
        for key in stale:
            del self._bars[key]
        return len(stale)

    def state_dict(self) -> dict[str, Any]:
        candles = []
        for (symbol, timeframe), stored in sorted(self._bars.items()):
            for timestamp in sorted(stored):
                candle = stored[timestamp]
                candles.append(
                    {
                        "symbol": candle.symbol,
                        "timeframe": candle.timeframe,
                        "timestamp": candle.timestamp.isoformat(),
                        "open": candle.open,
                        "high": candle.high,
                        "low": candle.low,
                        "close": candle.close,
                        "volume": candle.volume,
                        "observed_at": candle.observed_at.isoformat(),
                        "source_request_id": candle.source_request_id,
                        "is_current": candle.is_current,
                    }
                )
        return {
            "schema_version": 1,
            "max_bars_per_series": self.max_bars_per_series,
            "decision_delay_seconds": int(self.decision_delay.total_seconds()),
            "decision_timeframe": self.decision_timeframe,
            "conflicting_candles": self.conflicting_candles,
            "duplicate_candles": self.duplicate_candles,
            "candles": candles,
        }

    @classmethod
    def from_state_dict(cls, value: dict[str, Any]) -> "RollingMarketState":
        if value.get("schema_version") != 1:
            raise ValueError("unsupported rolling market state")
        delay_seconds = _state_int(value, "decision_delay_seconds", minimum=0)
        if delay_seconds % 60:
            raise ValueError("decision delay state must use whole minutes")
        state = cls(
            max_bars_per_series=_state_int(value, "max_bars_per_series", minimum=50),
            decision_delay_minutes=delay_seconds // 60,
            decision_timeframe=str(value.get("decision_timeframe", "")),
        )
        state.conflicting_candles = _state_int(
            value, "conflicting_candles", minimum=0
        )
        state.duplicate_candles = _state_int(value, "duplicate_candles", minimum=0)
        raw_candles = value.get("candles")
        if not isinstance(raw_candles, list):
            raise ValueError("rolling market state candles must be a list")
        for raw in raw_candles:
            if not isinstance(raw, dict):
                raise ValueError("rolling market candle state must be an object")
            candle = Candle(
                symbol=str(raw["symbol"]),
                timeframe=str(raw["timeframe"]),
                timestamp=datetime.fromisoformat(str(raw["timestamp"])),
                open=float(raw["open"]),
                high=float(raw["high"]),
                low=float(raw["low"]),
                close=float(raw["close"]),
                volume=float(raw["volume"]),
                observed_at=datetime.fromisoformat(str(raw["observed_at"])),
                source_request_id=int(raw["source_request_id"]),
                is_current=bool(raw.get("is_current", False)),
            )
            if candle.is_current:
                raise ValueError("rolling market state cannot persist a forming candle")
            key = (candle.symbol, candle.timeframe)
            if candle.timestamp in state._bars[key]:
                raise ValueError("rolling market state contains duplicate candle keys")
            state._bars[key][candle.timestamp] = candle
            state._trim(state._bars[key])
        return state

    def _trim(self, stored: dict[datetime, Candle]) -> None:
        overflow = len(stored) - self.max_bars_per_series
        if overflow <= 0:
            return
        for timestamp in sorted(stored)[:overflow]:
            del stored[timestamp]


def _state_int(value: dict[str, Any], key: str, *, minimum: int) -> int:
    item = value.get(key)
    if isinstance(item, bool) or not isinstance(item, int) or item < minimum:
        raise ValueError(f"rolling market state {key} is invalid")
    return item
