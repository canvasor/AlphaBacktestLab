from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from .models import Candle, DatasetStats, NofxRequest
from .parser import NofxPromptError, parse_nofx_prompt


@dataclass(frozen=True)
class MarketDataset:
    candles: dict[tuple[str, str], tuple[Candle, ...]]
    stats: DatasetStats

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted({symbol for symbol, _timeframe in self.candles}))

    def series(self, symbol: str, timeframe: str = "15m") -> tuple[Candle, ...]:
        return self.candles.get((symbol.upper(), timeframe.lower()), ())


def build_market_dataset(requests: Iterable[NofxRequest]) -> MarketDataset:
    stats = DatasetStats()
    unique: dict[tuple[str, str, datetime], Candle] = {}

    for request in requests:
        stats.requests_seen += 1
        stats.first_request_at = stats.first_request_at or request.created_at
        stats.last_request_at = request.created_at
        try:
            snapshot = parse_nofx_prompt(request)
        except NofxPromptError as exc:
            stats.parse_errors += 1
            if len(stats.errors) < 20:
                stats.errors.append({"request_id": request.id, "error": str(exc)})
            continue

        stats.requests_parsed += 1
        for symbol_snapshot in snapshot.symbols.values():
            for frame in symbol_snapshot.timeframes.values():
                for candle in frame.candles:
                    stats.candles_seen += 1
                    if candle.is_current:
                        stats.current_candles_excluded += 1
                        continue
                    if candle.close_time > request.created_at:
                        stats.not_yet_closed_excluded += 1
                        continue
                    key = (candle.symbol, candle.timeframe, candle.timestamp)
                    previous = unique.get(key)
                    if previous is None:
                        unique[key] = candle
                    elif _same_prices(previous, candle):
                        stats.duplicate_candles += 1
                    else:
                        stats.conflicting_candles += 1
                        # Keep the earliest value observed after bar close to avoid revision leakage.
                        if candle.observed_at < previous.observed_at:
                            unique[key] = candle

    grouped: dict[tuple[str, str], list[Candle]] = defaultdict(list)
    for candle in unique.values():
        grouped[(candle.symbol, candle.timeframe)].append(candle)
    candles = {
        key: tuple(sorted(values, key=lambda candle: candle.timestamp))
        for key, values in grouped.items()
    }
    stats.unique_candles = len(unique)
    return MarketDataset(candles=candles, stats=stats)


def _same_prices(left: Candle, right: Candle, tolerance: float = 1e-9) -> bool:
    return all(abs(a - b) <= tolerance * max(1.0, abs(a), abs(b)) for a, b in zip(left.price_tuple(), right.price_tuple()))
