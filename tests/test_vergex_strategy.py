from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from alpha_backtest_lab.market import Candle, RollingMarketState, SymbolMarketSnapshot, TimeframeSnapshot
from alpha_backtest_lab.vergex.account import PortfolioAccount, PortfolioConfig
from alpha_backtest_lab.vergex.models import (
    AgentProfile,
    FormingPeriod,
    VergexSnapshot,
    VergexSymbolSnapshot,
)
from alpha_backtest_lab.vergex.profiles import (
    HIGHOI_PROFILE,
    HUGEINCREASE_PROFILE,
    NEXUS_PROFILE,
    STATIC_PROFILE,
)
from alpha_backtest_lab.vergex.strategy import (
    HighOiNetflowTrendStrategy,
    HugeIncreaseRegimeStrategy,
    NexusTrendStrategy,
    StaticRangeReversalStrategy,
    StaticRangeStrategyConfig,
    VergexCodePolicy,
)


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

    def test_hugeincrease_enters_symmetric_trend_pullback(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)

        def series(timeframe: str, minutes: int, step: float) -> tuple[Candle, ...]:
            return tuple(
                Candle(
                    symbol="BTCUSDT",
                    timeframe=timeframe,
                    timestamp=start + timedelta(minutes=minutes * index),
                    open=100 + step * index - 0.2,
                    high=100 + step * index + 0.5,
                    low=100 + step * index - 0.6,
                    close=100 + step * index,
                    volume=100,
                    observed_at=start + timedelta(hours=72),
                    source_request_id=2,
                )
                for index in range(60)
            )

        five = series("5m", 5, 0.01)
        fifteen = series("15m", 15, 0.1)
        hourly = series("1h", 60, 0.4)
        symbol = VergexSymbolSnapshot(
            symbol="BTCUSDT",
            current_price=106,
            open_interest_latest=None,
            open_interest_average=None,
            funding_rate=None,
            timeframes={
                "5m": TimeframeSnapshot("5m", five),
                "15m": TimeframeSnapshot("15m", fifteen),
                "1h": TimeframeSnapshot("1h", hourly),
            },
            min_order_notional=10,
        )
        snapshot = VergexSnapshot(
            request_id=2,
            captured_at=start + timedelta(hours=72),
            market_time=start + timedelta(hours=72),
            agent_name="hugeincrease",
            account={},
            performance={},
            positions=(),
            open_orders=(),
            symbols={"BTCUSDT": symbol},
            excluded_symbols=frozenset(),
            system_prompt_sha256="huge",
            strategy_rule_sha256="regime",
            tools_schema_sha256=None,
        )
        market = RollingMarketState(decision_timeframe="5m")
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount().snapshot(snapshot.market_time)

        action = HugeIncreaseRegimeStrategy().decide(snapshot, account, market)[0]

        self.assertEqual("open_long", action.name)
        self.assertEqual("trend_pullback", action.reasoning)
        self.assertLess(action.stop_loss, symbol.current_price)
        self.assertGreater(action.take_profit, symbol.current_price)

        zero_volume = replace(
            symbol,
            timeframes={
                timeframe: TimeframeSnapshot(
                    timeframe,
                    tuple(replace(candle, volume=0) for candle in frame.candles),
                )
                for timeframe, frame in symbol.timeframes.items()
            },
        )
        zero_snapshot = replace(snapshot, symbols={"BTCUSDT": zero_volume})
        zero_market = RollingMarketState(decision_timeframe="5m")
        zero_market.observe(zero_snapshot, zero_snapshot.market_time)
        self.assertEqual(
            (), HugeIncreaseRegimeStrategy().decide(zero_snapshot, account, zero_market)
        )

        highoi_symbol = replace(
            symbol,
            metadata={"signal_sources": ("Netflow Top",), "signal_flow_usd": 14_390_000.0},
        )
        highoi_snapshot = replace(
            snapshot,
            agent_name="highoi",
            symbols={"BTCUSDT": highoi_symbol},
        )
        highoi_market = RollingMarketState(decision_timeframe="5m")
        highoi_market.observe(highoi_snapshot, highoi_snapshot.market_time)

        highoi_action = HighOiNetflowTrendStrategy().decide(
            highoi_snapshot, account, highoi_market
        )[0]

        self.assertEqual("open_long", highoi_action.name)
        self.assertEqual("netflow_trend_pullback", highoi_action.reasoning)
        negative_flow = replace(
            highoi_symbol, metadata={"signal_flow_usd": -14_390_000.0}
        )
        self.assertEqual(
            (),
            HighOiNetflowTrendStrategy().decide(
                replace(highoi_snapshot, symbols={"BTCUSDT": negative_flow}),
                account,
                highoi_market,
            ),
        )

    def test_static_enters_fixed_universe_range_edge_reversal(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        observed_at = start + timedelta(days=20)

        def range_series(timeframe: str, minutes: int) -> tuple[Candle, ...]:
            closes = (96.0, 100.0, 104.0, 108.0, 104.0, 100.0)
            return tuple(
                Candle(
                    symbol="ETHUSDT",
                    timeframe=timeframe,
                    timestamp=start + timedelta(minutes=minutes * index),
                    open=closes[index % len(closes)] - 0.2,
                    high=closes[index % len(closes)] + 1.0,
                    low=closes[index % len(closes)] - 1.0,
                    close=closes[index % len(closes)],
                    volume=100,
                    observed_at=observed_at,
                    source_request_id=3,
                )
                for index in range(60)
            )

        fifteen = list(range_series("15m", 15))
        fifteen[-2] = replace(
            fifteen[-2], open=99.2, high=99.5, low=98.5, close=99.0
        )
        fifteen[-1] = replace(
            fifteen[-1], open=96.0, high=97.0, low=92.0, close=96.5
        )
        symbol = VergexSymbolSnapshot(
            symbol="ETHUSDT",
            current_price=96.0,
            open_interest_latest=None,
            open_interest_average=None,
            funding_rate=None,
            timeframes={
                "15m": TimeframeSnapshot("15m", tuple(fifteen)),
                "1h": TimeframeSnapshot("1h", range_series("1h", 60)),
                "4h": TimeframeSnapshot("4h", range_series("4h", 240)),
            },
            min_order_notional=10,
        )
        snapshot = VergexSnapshot(
            request_id=3,
            captured_at=observed_at,
            market_time=observed_at,
            agent_name="static",
            account={},
            performance={},
            positions=(),
            open_orders=(),
            symbols={"ETHUSDT": symbol},
            excluded_symbols=frozenset(),
            system_prompt_sha256="static",
            strategy_rule_sha256="range",
            tools_schema_sha256=None,
        )
        market = RollingMarketState(decision_timeframe="15m")
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount().snapshot(snapshot.market_time)
        config = StaticRangeStrategyConfig(
            range_lookback=18,
            minimum_confirmations=1,
            minimum_reward_risk=1.5,
            require_range_regime=False,
            require_atr_contraction=False,
            use_rsi=False,
            use_macd=False,
            use_positioning=False,
        )

        action = StaticRangeReversalStrategy(config).decide(
            snapshot, account, market
        )[0]

        self.assertEqual("open_long", action.name)
        self.assertEqual("static_range_edge_reversal", action.reasoning)
        self.assertLess(action.stop_loss, 95.0)
        self.assertEqual(102.0, action.take_profit)
        self.assertNotIn("BTCUSDT", StaticRangeReversalStrategy.AUTHORIZED_SYMBOLS)

    def test_code_policy_does_not_route_unknown_agent_to_nexus(self):
        unknown = AgentProfile(
            agent_name="unknown",
            decision_timeframe="5m",
            required_timeframes=("5m",),
            max_position_leverage=1,
            max_account_leverage=1,
            decision_delay_minutes=5,
            long_only=True,
            strategy_name="unknown",
        )

        with self.assertRaisesRegex(ValueError, "unsupported"):
            VergexCodePolicy(unknown)

        self.assertEqual(
            "hugeincrease_regime_v1", VergexCodePolicy(HUGEINCREASE_PROFILE).config()["strategy"]
        )
        self.assertEqual(
            "highoi_netflow_trend_v1", VergexCodePolicy(HIGHOI_PROFILE).config()["strategy"]
        )
        self.assertEqual(
            "static_range_reversal_v1",
            VergexCodePolicy(STATIC_PROFILE).config()["strategy"],
        )


if __name__ == "__main__":
    unittest.main()
