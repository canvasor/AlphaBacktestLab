from __future__ import annotations

import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.market import Candle
from alpha_backtest_lab.vergex.account import PortfolioAccount, PortfolioConfig
from alpha_backtest_lab.vergex.actions import VergexAction


def bar(
    minute: int,
    *,
    symbol: str = "BTCUSDT",
    open_price: float = 100,
    high: float = 101,
    low: float = 99,
    close: float = 100,
) -> Candle:
    at = datetime(2026, 1, 1, 0, minute, tzinfo=UTC)
    return Candle(
        symbol=symbol,
        timeframe="5m",
        timestamp=at,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=100,
        observed_at=at,
        source_request_id=1,
    )


def open_action(*, fraction: float = 1.0) -> VergexAction:
    return VergexAction(
        name="open_long",
        call_id="open-1",
        symbol="BTCUSDT",
        quantity=10,
        quantity_type="USDT",
        leverage=2,
        stop_loss=99,
        take_profit=102,
        take_profit_fraction=fraction,
    )


class VergexPortfolioAccountTest(unittest.TestCase):
    def test_fills_at_next_five_minute_open_with_stable_id(self):
        config = PortfolioConfig(
            fee_bps=0, slippage_bps=0, execution_timeframe="5m", risk_fraction=0.01
        )
        account = PortfolioAccount(config)
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        self.assertTrue(
            account.submit(
                open_action(), decision_at=decision_at, decision_id="decision", sequence=0,
                min_order_notional=10,
            )
        )

        account.advance(completed_bars=(bar(0),), mark_prices={}, as_of=decision_at)
        self.assertEqual({}, account.positions)
        account.advance(
            completed_bars=(bar(5, low=99.5),),
            mark_prices={"BTCUSDT": 100},
            as_of=datetime(2026, 1, 1, 0, 10, tzinfo=UTC),
        )

        position = next(iter(account.positions.values()))
        self.assertTrue(position.position_id.startswith("pos_"))
        self.assertEqual(0.2, position.quantity)

    def test_stop_wins_ambiguous_bar_and_preserves_accounting(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m", risk_fraction=0.01)
        )
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(open_action(), decision_at=decision_at, decision_id="d", sequence=0)
        account.advance(
            completed_bars=(bar(5, high=103, low=98),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 10, tzinfo=UTC),
        )

        self.assertFalse(account.positions)
        self.assertEqual("stop_loss", account.trades[0].exit_reason)
        self.assertAlmostEqual(9999.8, account.balance)

    def test_partial_target_moves_stop_to_breakeven(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m", risk_fraction=0.01)
        )
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(open_action(fraction=0.5), decision_at=decision_at, decision_id="d", sequence=0)
        account.advance(
            completed_bars=(bar(5, high=103, low=99.5),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 10, tzinfo=UTC),
        )

        position = next(iter(account.positions.values()))
        self.assertAlmostEqual(0.1, position.quantity)
        self.assertEqual(position.entry_price, position.stop_loss)
        self.assertIsNone(position.take_profit)

    def test_rejects_risk_above_half_percent(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m")
        )
        oversized = VergexAction(
            name="open_long", call_id="big", symbol="BTCUSDT", quantity=1000,
            quantity_type="USDT", leverage=2, stop_loss=90,
        )
        at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(oversized, decision_at=at, decision_id="d", sequence=0)
        account.advance(
            completed_bars=(bar(5),), mark_prices={}, as_of=datetime(2026, 1, 1, 0, 10, tzinfo=UTC)
        )

        self.assertFalse(account.positions)
        self.assertEqual("risk_budget_exceeded", account.events[-1]["reason"])

    def test_reduces_position_by_percent_at_next_open(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m", risk_fraction=0.01)
        )
        first = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(open_action(), decision_at=first, decision_id="open", sequence=0)
        account.advance(
            completed_bars=(bar(5, low=99.5),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
        )
        position = next(iter(account.positions.values()))
        reduce = VergexAction(
            name="reduce_position",
            call_id="reduce",
            symbol="BTCUSDT",
            side="long",
            quantity=50,
            quantity_type="PERCENT",
            position_id=position.position_id,
        )
        account.submit(
            reduce,
            decision_at=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
            decision_id="reduce",
            sequence=0,
        )
        account.advance(
            completed_bars=(bar(10, low=99.5),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 11, tzinfo=UTC),
        )

        self.assertAlmostEqual(0.1, position.quantity)
        self.assertEqual("model_reduce", account.trades[-1].exit_reason)

    def test_rechecks_minimum_quantity_at_fill(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m", risk_fraction=0.01)
        )
        at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(
            open_action(),
            decision_at=at,
            decision_id="minimum",
            sequence=0,
            min_order_quantity=0.5,
        )
        account.advance(
            completed_bars=(bar(5, low=99.5),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
        )

        self.assertFalse(account.positions)
        self.assertEqual("below_min_order_quantity", account.events[-1]["reason"])


if __name__ == "__main__":
    unittest.main()
