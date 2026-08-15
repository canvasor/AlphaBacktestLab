from __future__ import annotations

import unittest
from datetime import datetime, timezone

from alpha_backtest_lab.nofx.account import AccountConfig, OrderIntent, SimulatedAccount
from alpha_backtest_lab.nofx.models import Candle
from alpha_backtest_lab.nofx.prompt import AccountInjectionError, inject_account_state
from tests.test_nofx_parser import SAMPLE_PROMPT


UTC = timezone.utc


def candle(
    hour: int,
    minute: int,
    *,
    open_price: float = 100.0,
    high: float = 100.5,
    low: float = 99.5,
    close: float = 100.0,
    current: bool = False,
    timeframe: str = "15m",
) -> Candle:
    timestamp = datetime(2026, 1, 1, hour, minute, tzinfo=UTC)
    return Candle(
        symbol="TESTUSDT",
        timeframe=timeframe,
        timestamp=timestamp,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=100.0,
        observed_at=timestamp,
        source_request_id=1,
        is_current=current,
    )


class SimulatedAccountTest(unittest.TestCase):
    def test_fills_at_next_open_and_uses_stop_first_on_ambiguous_bar(self):
        account = SimulatedAccount(AccountConfig(fee_bps=0, slippage_bps=0))
        decision_at = datetime(2026, 1, 1, 10, 1, tzinfo=UTC)
        account.submit(
            OrderIntent(
                decision_at=decision_at,
                symbol="TESTUSDT",
                action="open_long",
                stop_loss=99.0,
                take_profit=103.0,
                position_size_usd=5_000.0,
                risk_usd=50.0,
            )
        )

        account.advance(
            completed_bars=(),
            current_bars={"TESTUSDT": candle(10, 0, current=True)},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 2, tzinfo=UTC),
        )
        self.assertIsNone(account.position)

        account.advance(
            completed_bars=(),
            current_bars={"TESTUSDT": candle(10, 15, current=True)},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 16, tzinfo=UTC),
        )
        self.assertIsNotNone(account.position)
        self.assertEqual(datetime(2026, 1, 1, 10, 15, tzinfo=UTC), account.position.entry_at)

        account.advance(
            completed_bars=(candle(10, 15, high=104.0, low=98.0),),
            current_bars={},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 31, tzinfo=UTC),
        )

        self.assertIsNone(account.position)
        self.assertEqual("stop_loss", account.trades[0].exit_reason)
        self.assertAlmostEqual(9_950.0, account.balance)

    def test_non_15m_bar_cannot_fill_or_manage_a_position(self):
        account = SimulatedAccount(AccountConfig(fee_bps=0, slippage_bps=0))
        decision_at = datetime(2026, 1, 1, 10, 1, tzinfo=UTC)
        account.submit(
            OrderIntent(
                decision_at=decision_at,
                symbol="TESTUSDT",
                action="open_long",
                stop_loss=99.0,
                take_profit=103.0,
                position_size_usd=5_000.0,
                risk_usd=50.0,
            )
        )

        account.advance(
            completed_bars=(candle(10, 15, timeframe="30m"),),
            current_bars={},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 46, tzinfo=UTC),
        )

        self.assertIsNone(account.position)
        self.assertIsNone(account.pending_order)
        self.assertEqual([], account.trades)
        self.assertEqual("entry_delay_exceeded", account.events[-1]["reason"])

    def test_execution_delay_skips_first_future_open(self):
        account = SimulatedAccount(
            AccountConfig(fee_bps=0, slippage_bps=0, execution_delay_minutes=15)
        )
        account.submit(
            OrderIntent(
                decision_at=datetime(2026, 1, 1, 10, 1, tzinfo=UTC),
                symbol="TESTUSDT",
                action="open_long",
                stop_loss=99.0,
                take_profit=103.0,
                position_size_usd=5_000.0,
                risk_usd=50.0,
            )
        )

        account.advance(
            completed_bars=(),
            current_bars={"TESTUSDT": candle(10, 15, current=True)},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 16, tzinfo=UTC),
        )
        self.assertIsNone(account.position)

        account.advance(
            completed_bars=(),
            current_bars={"TESTUSDT": candle(10, 30, current=True)},
            mark_prices={"TESTUSDT": 100.0},
            as_of=datetime(2026, 1, 1, 10, 31, tzinfo=UTC),
        )
        self.assertIsNotNone(account.position)
        self.assertEqual(datetime(2026, 1, 1, 10, 30, tzinfo=UTC), account.position.entry_at)

    def test_injects_only_simulated_account_state(self):
        account = SimulatedAccount(AccountConfig())
        as_of = datetime(2026, 7, 17, 13, 1, tzinfo=UTC)

        rendered = inject_account_state(SAMPLE_PROMPT, account.snapshot(as_of))

        self.assertIn("Account: Equity 10000.00", rendered)
        self.assertIn("Current Positions: None", rendered)
        self.assertNotIn("Equity 18.41", rendered)
        with self.assertRaises(AccountInjectionError):
            inject_account_state("Account: Equity 1", account.snapshot(as_of))


if __name__ == "__main__":
    unittest.main()
