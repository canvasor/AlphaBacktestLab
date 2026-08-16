from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Iterable

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import Candle, DatasetStats, MarketDataset

from .parser import VergexPromptError, parse_vergex_prompt


def build_vergex_market_dataset(requests: Iterable[CapturedRequest]) -> MarketDataset:
    stats = DatasetStats()
    unique: dict[tuple[str, str, datetime], Candle] = {}
    for request in requests:
        stats.requests_seen += 1
        stats.first_request_at = stats.first_request_at or request.created_at
        stats.last_request_at = request.created_at
        try:
            snapshot = parse_vergex_prompt(request)
        except VergexPromptError as exc:
            stats.parse_errors += 1
            if len(stats.errors) < 20:
                stats.errors.append({"request_id": request.id, "code": exc.code, "error": str(exc)})
            continue
        stats.requests_parsed += 1
        for symbol in snapshot.symbols.values():
            stats.current_candles_excluded += len(symbol.forming_periods)
            for frame in symbol.timeframes.values():
                for candle in frame.candles:
                    stats.candles_seen += 1
                    if candle.close_time > snapshot.market_time:
                        stats.not_yet_closed_excluded += 1
                        continue
                    key = (candle.symbol, candle.timeframe, candle.timestamp)
                    previous = unique.get(key)
                    if previous is None:
                        unique[key] = candle
                    elif previous.price_tuple() == candle.price_tuple():
                        stats.duplicate_candles += 1
                    else:
                        stats.conflicting_candles += 1
                        if candle.observed_at < previous.observed_at:
                            unique[key] = candle
    grouped: dict[tuple[str, str], list[Candle]] = defaultdict(list)
    for candle in unique.values():
        grouped[(candle.symbol, candle.timeframe)].append(candle)
    candles = {
        key: tuple(sorted(values, key=lambda item: item.timestamp))
        for key, values in grouped.items()
    }
    stats.unique_candles = len(unique)
    return MarketDataset(candles=candles, stats=stats)
