from __future__ import annotations

import unittest

from alpha_backtest_lab.nofx.comparison import compare_accounts


def account_report(
    *,
    trades: int = 30,
    total_return: float = 5.0,
    drawdown: float = 4.0,
    stress_return: float = 2.0,
    profit_factor: float = 1.2,
) -> dict[str, object]:
    return {
        "metrics": {
            "trade_count": trades,
            "total_return_pct": total_return,
            "max_drawdown_pct": drawdown,
            "stress_2x_cost_return_pct": stress_return,
            "profit_factor": profit_factor,
        }
    }


class NofxComparisonTest(unittest.TestCase):
    def test_all_deployment_gates_must_pass(self):
        result = compare_accounts(
            {"code": account_report(stress_return=-0.01)},
            {"code": {}},
        )

        self.assertIsNone(result["winner"])
        self.assertFalse(result["evaluations"]["code"]["passed"])
        self.assertFalse(
            result["evaluations"]["code"]["gates"]["positive_under_2x_cost"]
        )

    def test_code_wins_exact_tie_after_llm_validity_gate(self):
        report = account_report()
        result = compare_accounts(
            {"llm": report, "code": report},
            {
                "llm": {"valid_responses": 98, "invalid_responses": 2},
                "code": {},
            },
        )

        self.assertTrue(result["evaluations"]["llm"]["passed"])
        self.assertEqual("code", result["winner"])


if __name__ == "__main__":
    unittest.main()
