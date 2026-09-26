import unittest

from scripts.analyze_vergex_postfreeze_reports import analyze, summarize


class AttributionTest(unittest.TestCase):
    def report(self):
        trade = dict(position_id="p", symbol="BTCUSDT", side="long",
                     exit_at="2026-09-01T12:00:00+00:00", exit_reason="data_gap_exit",
                     net_pnl=7.0, gross_pnl=10.0, entry_fee=1.0, exit_fee=2.0,
                     slippage_cost=4.0)
        return {
            "run": {"mode": "code", "window": {
                "start": "2026-09-01T00:00:00+00:00", "end": "2026-09-02T00:00:00+00:00"}},
            "accounts": {"code": {"trades": [trade], "metrics": {
                "net_pnl": 7.0, "fees": 3.0, "slippage_cost": 4.0}}},
            "policies": {"code": {}}, "data": {"errors": [], "parse_errors": 0},
        }

    def test_cost_decomposition_and_exit_bins(self):
        result = analyze(self.report())
        self.assertEqual(14, result["ledger"]["pre_fee_pre_slippage_pnl_proxy"])
        self.assertEqual(0, result["ledger"]["cost_2x_pnl_proxy"])
        self.assertEqual(7, result["by_exit_time_quarter"]["Q3"]["net_pnl"])
        self.assertEqual(7, result["unverifiable_exit_legs"]["net_pnl"])
        self.assertEqual(0, result["other_exit_legs"]["trade_legs"])

    def test_rejects_unreconciled_ledger(self):
        report = self.report()
        report["accounts"]["code"]["metrics"]["net_pnl"] = 8
        with self.assertRaisesRegex(ValueError, "reconcile"):
            analyze(report)

    def test_partial_exit_legs_do_not_double_count_positions(self):
        trade = self.report()["accounts"]["code"]["trades"][0]
        result = summarize([trade, trade])
        self.assertEqual(1, result["positions"])
        self.assertEqual(2, result["trade_legs"])
        self.assertEqual(14, result["net_pnl"])
