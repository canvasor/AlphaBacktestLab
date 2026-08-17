from __future__ import annotations

import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.vergex.account import PortfolioTrade
from alpha_backtest_lab.vergex.external_market import build_trade_market_requirements


class VergexExternalMarketTest(unittest.TestCase):
    def test_builds_fail_closed_requirements_only_for_traded_symbols(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)
        trade = PortfolioTrade(
            position_id="position",
            symbol="BTCUSDT",
            side="long",
            entry_at=start,
            exit_at=end,
            entry_price=100,
            exit_price=101,
            quantity=1,
            leverage=2,
            gross_pnl=1,
            entry_fee=0,
            exit_fee=0,
            slippage_cost=0,
            net_pnl=1,
            exit_reason="model_close",
        )

        manifest = build_trade_market_requirements(
            [trade], timeframe="5m", start=start, end=end
        )

        self.assertFalse(manifest["gate"]["passed"])
        self.assertEqual("BTCUSDT", manifest["requirements"][0]["symbol"])
        self.assertEqual("5m", manifest["requirements"][0]["timeframe"])
        self.assertEqual("missing", manifest["requirements"][0]["reference_status"])

    def test_empty_trades_fail_closed(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)

        manifest = build_trade_market_requirements([], timeframe="15m", start=start, end=end)

        self.assertFalse(manifest["gate"]["passed"])
        self.assertEqual([], manifest["requirements"])
        self.assertIn("no OOS trades", manifest["gate"]["failures"][0])

    def test_rejects_unsupported_timeframe(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)

        with self.assertRaisesRegex(ValueError, "unsupported timeframe"):
            build_trade_market_requirements([], timeframe="7m", start=start, end=end)


if __name__ == "__main__":
    unittest.main()
