from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone

from alpha_backtest_lab.nofx.backtest import ExecutionConfig, run_backtest
from alpha_backtest_lab.nofx.dataset import MarketDataset
from alpha_backtest_lab.nofx.models import Candle, DatasetStats
from alpha_backtest_lab.nofx.strategy import EntrySignal, StrategyConfig


UTC = timezone.utc


def candle(hour: int, minute: int, price: float) -> Candle:
    timestamp = datetime(2026, 1, 1, hour, minute, tzinfo=UTC)
    return Candle(
        symbol="TESTUSDT",
        timeframe="15m",
        timestamp=timestamp,
        open=price,
        high=price + 0.2,
        low=price - 0.2,
        close=price + 0.1,
        volume=100,
        observed_at=timestamp,
        source_request_id=1,
    )


class NofxBacktestTest(unittest.TestCase):
    def test_signal_after_bar_close_executes_at_next_available_open(self):
        candles = (candle(10, 15, 100), candle(10, 30, 101), candle(10, 45, 102))
        dataset = MarketDataset(
            candles={("TESTUSDT", "15m"): candles},
            stats=DatasetStats(first_request_at=datetime(2026, 1, 1, 10, 21, tzinfo=UTC)),
        )
        signal = EntrySignal(
            signal_at=datetime(2026, 1, 1, 10, 21, tzinfo=UTC),
            symbol="TESTUSDT",
            side="long",
            reference_price=100,
            atr=10,
            score=90,
            reason="test",
            stop_distance_fraction=0.02,
            reward_risk=4.0,
            notional_fraction=0.1,
        )
        second_signal = replace(signal, signal_at=datetime(2026, 1, 1, 10, 31, tzinfo=UTC))

        result = run_backtest(
            dataset,
            (signal, second_signal),
            strategy_config=StrategyConfig(max_holding_bars=1, max_trades_per_day=1),
            execution_config=ExecutionConfig(fee_bps=0, slippage_bps=0),
            start=datetime(2026, 1, 1, 10, 21, tzinfo=UTC),
        )

        self.assertEqual(1, len(result.trades))
        self.assertEqual(datetime(2026, 1, 1, 10, 30, tzinfo=UTC), result.trades[0].entry_at)
        self.assertEqual("time_exit", result.trades[0].exit_reason)
        self.assertAlmostEqual(1000.0 / 101.0, result.trades[0].quantity, places=6)


if __name__ == "__main__":
    unittest.main()
