from __future__ import annotations

import unittest
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from alpha_backtest_lab.market import Candle, RollingMarketState, SymbolMarketSnapshot, TimeframeSnapshot


@dataclass(frozen=True)
class Snapshot:
    symbols: dict[str, SymbolMarketSnapshot]


class MarketTimelineTest(unittest.TestCase):
    def test_supports_five_minute_decision_cadence(self):
        candle = Candle(
            symbol="BTCUSDT",
            timeframe="5m",
            timestamp=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            open=10,
            high=11,
            low=9,
            close=10.5,
            volume=100,
            observed_at=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
            source_request_id=1,
        )
        market = SymbolMarketSnapshot(
            symbol="BTCUSDT",
            current_price=10.6,
            open_interest_latest=None,
            open_interest_average=None,
            funding_rate=None,
            timeframes={"5m": TimeframeSnapshot("5m", (candle,))},
        )
        state = RollingMarketState(decision_timeframe="5m", decision_delay_minutes=10)

        update = state.observe(
            Snapshot({"BTCUSDT": market}), datetime(2026, 1, 1, 0, 6, tzinfo=UTC)
        )

        self.assertTrue(update.decision_due)
        self.assertEqual((candle,), update.completed_bars)
        self.assertEqual(1, state.to_dataset().stats.unique_candles)

        restored = RollingMarketState.from_state_dict(state.state_dict())

        self.assertEqual(state.state_dict(), restored.state_dict())
        duplicate = restored.observe(
            Snapshot({"BTCUSDT": market}), datetime(2026, 1, 1, 0, 6, tzinfo=UTC)
        )
        self.assertFalse(duplicate.decision_due)
        self.assertEqual((), duplicate.completed_bars)
        self.assertEqual(1, restored.duplicate_candles)

    def test_retain_symbols_bounds_persistent_history(self):
        candle = Candle(
            symbol="BTCUSDT",
            timeframe="5m",
            timestamp=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            open=10,
            high=11,
            low=9,
            close=10.5,
            volume=100,
            observed_at=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
            source_request_id=1,
        )
        btc = SymbolMarketSnapshot(
            symbol="BTCUSDT",
            current_price=10.6,
            open_interest_latest=None,
            open_interest_average=None,
            funding_rate=None,
            timeframes={"5m": TimeframeSnapshot("5m", (candle,))},
        )
        eth_candle = replace(candle, symbol="ETHUSDT", source_request_id=2)
        eth = replace(
            btc,
            symbol="ETHUSDT",
            timeframes={"5m": TimeframeSnapshot("5m", (eth_candle,))},
        )
        state = RollingMarketState(decision_timeframe="5m")
        state.observe(
            Snapshot({"BTCUSDT": btc, "ETHUSDT": eth}),
            datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
        )

        removed = state.retain_symbols({"ETHUSDT"})

        self.assertEqual(1, removed)
        self.assertEqual(
            {"ETHUSDT"}, {key[0] for key in state.to_dataset().candles}
        )


if __name__ == "__main__":
    unittest.main()
