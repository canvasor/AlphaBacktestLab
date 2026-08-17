from __future__ import annotations

import unittest

from scripts.run_vergex_llm_backtest import _model_identity_gate, _selection


class VergexLlmBacktestTest(unittest.TestCase):
    def test_model_gate_allows_only_deepseek_v4_flash_family(self):
        self.assertTrue(_model_identity_gate("deepseek-v4-flash:cloud")["passed"])
        self.assertTrue(_model_identity_gate("deepseek-v4-flash")["passed"])
        self.assertFalse(_model_identity_gate("claude-opus-4.6")["passed"])

    def test_selection_counts_missing_llm_responses_as_invalid(self):
        accounts = {
            "llm": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": None,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                }
            }
        }
        policies = {
            "llm": {
                "decision_requests": 100,
                "valid_responses": 97,
                "invalid_responses": 1,
            }
        }

        selection = _selection(accounts, policies)

        self.assertFalse(selection["gates"]["llm"]["checks"]["llm_validity"])
        self.assertFalse(selection["gates"]["llm"]["checks"]["independent_market"])
        self.assertFalse(selection["deployment_allowed"])

    def test_positive_no_loss_sample_passes_pf_but_not_trade_gate(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 1,
                    "total_return_pct": 1,
                    "profit_factor": None,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                }
            }
        }

        gate = _selection(
            accounts, {"code": {}}, independent_market_passed=True
        )["gates"]["code"]

        self.assertTrue(gate["checks"]["profit_factor"])
        self.assertFalse(gate["checks"]["minimum_trades"])
        self.assertFalse(gate["passed"])

    def test_external_market_gate_is_fail_closed_by_default(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                }
            }
        }

        blocked = _selection(accounts, {"code": {}})
        allowed = _selection(
            accounts, {"code": {}}, independent_market_passed=True
        )

        self.assertFalse(blocked["deployment_allowed"])
        self.assertFalse(blocked["gates"]["code"]["checks"]["independent_market"])
        self.assertTrue(allowed["deployment_allowed"])


if __name__ == "__main__":
    unittest.main()
