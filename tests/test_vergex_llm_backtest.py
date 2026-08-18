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
        self.assertFalse(selection["gates"]["llm"]["checks"]["prompt_market_data"])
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
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }

        gate = _selection(
            accounts,
            {"code": {}},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )["gates"]["code"]

        self.assertTrue(gate["checks"]["profit_factor"])
        self.assertFalse(gate["checks"]["minimum_trades"])
        self.assertFalse(gate["passed"])

    def test_prompt_market_data_gate_is_fail_closed_by_default(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }

        blocked = _selection(accounts, {"code": {}})
        allowed = _selection(
            accounts, {"code": {}}, prompt_data_gate=prompt_data_gate()
        )

        self.assertFalse(blocked["deployment_allowed"])
        self.assertFalse(blocked["gates"]["code"]["checks"]["prompt_market_data"])
        self.assertTrue(allowed["deployment_allowed"])
        self.assertFalse(allowed["market_data_policy"]["external_audit_required"])

    def test_external_market_is_diagnostic_and_does_not_backfill(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "ETHUSDT"}],
            }
        }

        gate = _selection(
            accounts,
            {"code": {}},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )["gates"]["code"]

        self.assertTrue(gate["passed"])
        self.assertFalse(gate["market_data"]["external_backfill"])
        self.assertEqual(
            ["ETHUSDT"], gate["external_market_diagnostic"]["missing_symbols"]
        )

    def test_partial_report_allows_an_account_using_only_verified_symbols(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }
        report = external_audit()
        report["gate"] = {"passed": False, "integrity_passed": True}

        gate = _selection(
            accounts,
            {"code": {}},
            prompt_data_gate=prompt_data_gate(),
            external_audit=report,
        )["gates"]["code"]

        self.assertTrue(gate["passed"])
        self.assertFalse(
            gate["external_market_diagnostic"]["report_all_symbols_passed"]
        )


def external_audit() -> dict[str, object]:
    return {
        "gate": {"passed": True},
        "audit": {
            "by_symbol": {"BTCUSDT": {"gate": {"passed": True}}},
        },
    }


def prompt_data_gate() -> dict[str, object]:
    return {
        "passed": True,
        "checks": {"requests_present": True, "parse_ratio": True},
        "parse_ratio": 1.0,
    }


if __name__ == "__main__":
    unittest.main()
