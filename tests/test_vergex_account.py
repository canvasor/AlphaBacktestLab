from __future__ import annotations

import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.market import Candle
from alpha_backtest_lab.vergex.account import (
    PortfolioAccount,
    PortfolioConfig,
    PortfolioPosition,
)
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
    def test_state_round_trip_preserves_pending_execution_and_accounting(self):
        config = PortfolioConfig(
            fee_bps=0,
            slippage_bps=0,
            execution_timeframe="5m",
            risk_fraction=0.01,
        )
        account = PortfolioAccount(config)
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(
            open_action(),
            decision_at=decision_at,
            decision_id="restart",
            sequence=0,
        )

        restored = PortfolioAccount.from_state_dict(
            account.state_dict(), expected_config=config
        )
        for current in (account, restored):
            current.advance(
                completed_bars=(bar(5, low=99.5),),
                mark_prices={"BTCUSDT": 100},
                as_of=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
            )
            current.advance(
                completed_bars=(bar(10, high=103, low=100),),
                mark_prices={"BTCUSDT": 102},
                as_of=datetime(2026, 1, 1, 0, 11, tzinfo=UTC),
            )

        self.assertEqual(account.state_dict(), restored.state_dict())
        self.assertEqual("take_profit", restored.trades[0].exit_reason)

    def test_snapshot_position_order_does_not_depend_on_hashed_id(self):
        account = PortfolioAccount()
        opened = datetime(2026, 1, 1, tzinfo=UTC)
        for position_id, symbol in (("aaa", "ETHUSDT"), ("zzz", "BTCUSDT")):
            account.positions[position_id] = PortfolioPosition(
                position_id=position_id,
                symbol=symbol,
                side="long",
                opened_at=opened,
                entry_price=100,
                quantity=1,
                leverage=2,
                stop_loss=90,
                take_profit=None,
                take_profit_fraction=1,
                entry_fees=0,
                entry_slippage_cost=0,
            )

        snapshot = account.snapshot(opened)

        self.assertEqual(["BTCUSDT", "ETHUSDT"], [item.symbol for item in snapshot.positions])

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

    def test_position_order_waits_for_its_own_symbol_bar(self):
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
        close = VergexAction(
            name="close_position",
            call_id="close",
            symbol="BTCUSDT",
            side="long",
            position_id=position.position_id,
        )
        account.submit(
            close,
            decision_at=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
            decision_id="close",
            sequence=0,
        )

        account.advance(
            completed_bars=(bar(10, symbol="ETHUSDT", open_price=1),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 11, tzinfo=UTC),
        )
        self.assertIn(position.position_id, account.positions)
        account.advance(
            completed_bars=(bar(10, open_price=101),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 11, tzinfo=UTC),
        )

        self.assertNotIn(position.position_id, account.positions)
        self.assertEqual(101, account.trades[-1].exit_price)

    def test_closes_position_after_market_data_gap(self):
        account = PortfolioAccount(
            PortfolioConfig(
                fee_bps=0,
                slippage_bps=0,
                execution_timeframe="5m",
                risk_fraction=0.01,
                max_position_data_gap_minutes=30,
            )
        )
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(open_action(), decision_at=decision_at, decision_id="open", sequence=0)
        account.advance(
            completed_bars=(bar(5, low=99.5),),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 6, tzinfo=UTC),
        )

        account.advance(
            completed_bars=(),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 41, tzinfo=UTC),
        )

        self.assertFalse(account.positions)
        self.assertEqual("data_gap_exit", account.trades[-1].exit_reason)

    def test_expires_order_when_symbol_has_no_future_market(self):
        account = PortfolioAccount(
            PortfolioConfig(fee_bps=0, slippage_bps=0, execution_timeframe="5m")
        )
        decision_at = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        account.submit(open_action(), decision_at=decision_at, decision_id="open", sequence=0)

        account.advance(
            completed_bars=(),
            mark_prices={},
            as_of=datetime(2026, 1, 1, 0, 22, tzinfo=UTC),
        )

        self.assertFalse(account.pending_orders)
        self.assertEqual("order_expired_without_market", account.events[-1]["reason"])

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
