from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from alpha_backtest_lab.nofx.account import AccountConfig, SimulatedAccount, SimulatedTrade
from alpha_backtest_lab.nofx.walkforward import (
    aggregate_validation,
    build_walkforward_windows,
    select_training_candidate,
)


UTC = timezone.utc


class NofxWalkForwardTest(unittest.TestCase):
    def test_windows_are_chronological_and_do_not_leak(self):
        first = datetime(2026, 5, 23, tzinfo=UTC)
        last = datetime(2026, 7, 17, tzinfo=UTC)
        windows = build_walkforward_windows(first, last, train_days=21, validation_days=8, folds=4)

        self.assertEqual(4, len(windows))
        self.assertEqual(last, windows[-1].validation_end - timedelta(microseconds=1))
        for window in windows:
            self.assertEqual(window.train_end, window.validation_start)
            self.assertLess(window.train_start, window.train_end)
            self.assertLess(window.validation_start, window.validation_end)

    def test_training_selection_uses_gate_then_objective(self):
        weak = self._account([-20.0] * 10)
        strong = self._account([20.0] * 10)

        selected, report = select_training_candidate({"weak": weak, "strong": strong})

        self.assertEqual("strong", selected)
        self.assertTrue(report["selection_gate_passed"])

    def test_aggregate_validation_gate(self):
        accounts = [self._account([20.0] * 8) for _ in range(4)]

        aggregate = aggregate_validation(accounts, minimum_trades=30)

        self.assertEqual(32, aggregate["trade_count"])
        self.assertTrue(aggregate["gate"]["passed"])

    @staticmethod
    def _account(pnls: list[float]) -> SimulatedAccount:
        account = SimulatedAccount(AccountConfig(fee_bps=0, slippage_bps=0))
        at = datetime(2026, 1, 1, tzinfo=UTC)
        account.trades = [
            SimulatedTrade(
                symbol="BTCUSDT",
                side="long",
                entry_at=at,
                exit_at=at,
                entry_price=100.0,
                exit_price=100.0,
                quantity=1.0,
                leverage=1.0,
                gross_pnl=pnl,
                fees=0.0,
                slippage_cost=0.0,
                net_pnl=pnl,
                return_pct=pnl / 100.0,
                bars_held=1,
                exit_reason="take_profit" if pnl > 0 else "stop_loss",
            )
            for pnl in pnls
        ]
        account.balance = account.config.initial_equity + sum(pnls)
        account.equity_curve = [(at, account.balance)]
        return account


if __name__ == "__main__":
    unittest.main()
