from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Iterable

from alpha_backtest_lab.market import TIMEFRAME_MINUTES

from .account import PortfolioTrade


def build_trade_market_requirements(
    trades: Iterable[PortfolioTrade],
    *,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> dict[str, object]:
    if timeframe not in TIMEFRAME_MINUTES:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    if end <= start:
        raise ValueError("end must be after start")
    items = list(trades)
    counts = Counter(trade.symbol for trade in items)
    requirements = [
        {
            "symbol": symbol,
            "timeframe": timeframe,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "trade_legs": counts[symbol],
            "reference_status": "missing",
        }
        for symbol in sorted(counts)
    ]
    failures = [f"{item['symbol']}: independent reference candles not supplied" for item in requirements]
    if not requirements:
        failures.append("no OOS trades available to define an external-market universe")
    return {
        "schema_version": 1,
        "scope": "symbols_traded_by_frozen_oos_baseline",
        "requirements": requirements,
        "thresholds": {
            "minimum_matched_candles": 100,
            "minimum_time_coverage": 0.98,
            "minimum_parse_ratio": 0.98,
            "maximum_close_p95_bps": 50,
            "maximum_close_bps": 200,
            "volume_used_for_gate": False,
        },
        "gate": {"passed": False, "failures": failures},
    }
