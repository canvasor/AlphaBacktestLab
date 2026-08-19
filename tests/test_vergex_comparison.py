from __future__ import annotations

import copy
import unittest

from scripts.compare_vergex_reports import ComparisonError, compare_reports


class VergexReportComparisonTest(unittest.TestCase):
    def test_compares_isolated_reports_and_selects_eligible_return_winner(self):
        code = candidate_report("code", total_return=1.0, gate_passed=True)
        llm = candidate_report("llm", total_return=2.0, gate_passed=True)

        report = compare_reports(code, llm)

        self.assertTrue(report["comparability"]["passed"])
        self.assertEqual("llm", report["selection"]["winner"])
        self.assertEqual(["code", "llm"], report["selection"]["eligible_candidates"])

    def test_rejects_old_mixed_llm_report(self):
        code = candidate_report("code", total_return=1.0, gate_passed=True)
        llm = candidate_report("llm", total_return=2.0, gate_passed=True)
        llm["accounts"]["code"] = copy.deepcopy(code["accounts"]["code"])

        with self.assertRaisesRegex(ComparisonError, "account isolation"):
            compare_reports(code, llm)

    def test_rejects_different_decision_window_or_timeline(self):
        code = candidate_report("code", total_return=1.0, gate_passed=False)
        llm = candidate_report("llm", total_return=2.0, gate_passed=False)
        llm["run"]["max_decisions"] = 30

        with self.assertRaisesRegex(ComparisonError, "max_decisions"):
            compare_reports(code, llm)

        llm["run"]["max_decisions"] = 40
        llm["timeline_sha256"] = "different"
        with self.assertRaisesRegex(ComparisonError, "different request timelines"):
            compare_reports(code, llm)

    def test_rejects_inconsistent_candidate_gate(self):
        code = candidate_report("code", total_return=1.0, gate_passed=True)
        llm = candidate_report("llm", total_return=2.0, gate_passed=True)
        llm["selection"]["deployment_allowed"] = False

        with self.assertRaisesRegex(ComparisonError, "selection is invalid"):
            compare_reports(code, llm)


def candidate_report(
    candidate: str, *, total_return: float, gate_passed: bool
) -> dict[str, object]:
    metrics = {
        "trade_count": 30,
        "total_return_pct": total_return,
        "profit_factor": 1.2,
        "net_pnl": total_return * 100,
        "max_drawdown_pct": 2.0,
        "stress_2x_cost_return_pct": total_return / 2,
    }
    return {
        "schema_version": 1,
        "run": {
            "engine": f"vergex_{candidate}_counterfactual_v1",
            "mode": candidate,
            "agent": "Nexus",
            "database_metadata_sha256": "database",
            "oos_start": "start",
            "oos_end": "end",
            "max_decisions": 40,
            "versions": ["version"],
            "frozen_strategy": {"name": "frozen", "parameters": {"risk": 1}},
            "account_config": {"initial_equity": 10_000},
        },
        "accounts": {candidate: {"metrics": metrics, "trades": []}},
        "policies": {candidate: {"decision_requests": 40}},
        "timeline_sha256": "timeline",
        "data": {
            "decision_requests": 40,
            "requests_seen": 42,
            "requests_parsed": 42,
            "first_request_id": 1,
            "last_request_id": 42,
            "first_market_at": "first",
            "last_market_at": "last",
            "max_bars_per_series": 512,
        },
        "selection": {
            "candidate": candidate,
            "gate": {"passed": gate_passed, "checks": {}},
            "deployment_allowed": gate_passed,
        },
    }


if __name__ == "__main__":
    unittest.main()
