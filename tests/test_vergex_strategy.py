from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from alpha_backtest_lab.market import Candle, RollingMarketState, SymbolMarketSnapshot, TimeframeSnapshot
from alpha_backtest_lab.vergex.account import PortfolioAccount, PortfolioConfig
from alpha_backtest_lab.vergex.models import FormingPeriod, VergexSnapshot, VergexSymbolSnapshot
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE
from alpha_backtest_lab.vergex.strategy import NexusTrendStrategy


class VergexStrategyTest(unittest.TestCase):
    def test_nexus_enters_bullish_rising_ema_trend(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        one_hour = tuple(
            Candle(
                symbol="BTCUSDT",
                timeframe="1h",
                timestamp=start + timedelta(hours=index),
                open=100 + index,
                high=102 + index,
                low=99 + index,
                close=101 + index,
                volume=100,
                observed_at=start + timedelta(hours=31),
                source_request_id=1,
            )
            for index in range(30)
        )
        five = tuple(
            Candle(
                symbol="BTCUSDT",
                timeframe="5m",
                timestamp=start + timedelta(minutes=5 * index),
                open=128,
                high=130,
                low=127,
                close=129,
                volume=100,
                observed_at=start + timedelta(hours=31),
                source_request_id=1,
            )
            for index in range(30)
        )
        symbol = VergexSymbolSnapshot(
            symbol="BTCUSDT",
            current_price=130,
            open_interest_latest=None,
            open_interest_average=None,
            funding_rate=None,
            timeframes={
                "1h": TimeframeSnapshot("1h", one_hour),
                "5m": TimeframeSnapshot("5m", five),
                "15m": TimeframeSnapshot("15m", five),
            },
            ai500_score=80,
            min_order_notional=10,
        )
        snapshot = VergexSnapshot(
            request_id=1,
            captured_at=start + timedelta(hours=31),
            market_time=start + timedelta(hours=31),
            agent_name="Nexus",
            account={},
            performance={},
            positions=(),
            open_orders=(),
            symbols={"BTCUSDT": symbol},
            excluded_symbols=frozenset(),
            system_prompt_sha256="x",
            strategy_rule_sha256="y",
            tools_schema_sha256=None,
        )
        market = RollingMarketState(decision_timeframe="5m")
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount(PortfolioConfig()).snapshot(snapshot.market_time)

        strategy = NexusTrendStrategy()
        actions = strategy.decide(snapshot, account, market)

        self.assertEqual("open_long", actions[0].name)
        self.assertEqual("COINS", actions[0].quantity_type)
        self.assertLess(actions[0].stop_loss, symbol.current_price)
        stop_risk = actions[0].quantity * (symbol.current_price - actions[0].stop_loss)
        self.assertAlmostEqual(47.5, stop_risk)
        self.assertEqual((), strategy.decide(snapshot, account, market))


if __name__ == "__main__":
    unittest.main()
