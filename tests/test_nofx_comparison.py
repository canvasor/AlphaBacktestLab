from __future__ import annotations

import hashlib
import unittest
from copy import deepcopy

from alpha_backtest_lab.nofx.comparison import (
    ComparisonReportError,
    compare_accounts,
    compare_counterfactual_reports,
)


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

    def test_report_comparison_requires_matching_complete_timeline(self):
        code = counterfactual_report(
            "code",
            account_report(trades=2, total_return=2.0),
        )
        llm = counterfactual_report(
            "llm",
            account_report(trades=2, total_return=-1.0, profit_factor=0.5),
        )

        result = compare_counterfactual_reports(code, llm, external_audit())

        self.assertTrue(result["timeline"]["matched"])
        self.assertEqual("code", result["decision"]["descriptive_leader"])
        self.assertIsNone(result["decision"]["deployment_winner"])
        self.assertEqual("remain_in_research_mode", result["decision"]["action"])
        self.assertFalse(result["decision"]["descriptive_leader_is_deployable"])
        self.assertTrue(result["llm_provider_evidence"]["passed"])
        self.assertNotIn(
            "decision_samples",
            result["policy_stats"]["llm"],
        )

        mismatched = deepcopy(llm)
        mismatched["data"]["last_decision_request_id"] = 999
        with self.assertRaisesRegex(ComparisonReportError, "timelines differ"):
            compare_counterfactual_reports(code, mismatched, external_audit())

    def test_external_audit_can_veto_otherwise_eligible_modes(self):
        code = counterfactual_report("code", account_report())
        llm = counterfactual_report("llm", account_report())
        audit = external_audit()
        audit["gate"]["passed"] = False

        result = compare_counterfactual_reports(code, llm, audit)

        self.assertIsNone(result["decision"]["deployment_winner"])
        self.assertEqual(
            "independent market-data deployment prerequisite did not pass",
            result["comparison"]["reason"],
        )

    def test_code_is_selected_when_llm_provider_evidence_is_incomplete(self):
        code = counterfactual_report(
            "code",
            account_report(total_return=4.0),
        )
        llm = counterfactual_report(
            "llm",
            account_report(total_return=5.0),
        )
        llm["run"]["provider"] = "ollama-cloud"
        audit = external_audit()
        audit["unsupported_symbols"] = []
        audit["supported_symbols"] = [
            "BSBUSDT",
            "HYPEUSDT",
            "LABUSDT",
            "SUIUSDT",
            "ZECUSDT",
        ]

        result = compare_counterfactual_reports(code, llm, audit)

        self.assertFalse(result["llm_provider_evidence"]["passed"])
        self.assertEqual("code", result["decision"]["deployment_winner"])

    def test_external_audit_subset_cannot_verify_full_universe(self):
        code = counterfactual_report("code", account_report())
        llm = counterfactual_report("llm", account_report())
        audit = external_audit()
        audit["unsupported_symbols"] = []

        result = compare_counterfactual_reports(code, llm, audit)

        self.assertFalse(
            result["independent_market_data"]["full_universe_verified"]
        )
        self.assertIsNone(result["decision"]["deployment_winner"])

    def test_intermediate_decision_request_mismatch_is_rejected(self):
        code_ids = [*range(70975, 71014), 71897]
        llm_ids = [*code_ids]
        llm_ids[0] -= 1
        code = counterfactual_report("code", account_report(), request_ids=code_ids)
        llm = counterfactual_report("llm", account_report(), request_ids=llm_ids)

        with self.assertRaisesRegex(ComparisonReportError, "sequences differ"):
            compare_counterfactual_reports(code, llm, external_audit())

    def test_timeline_hash_requires_declared_algorithm(self):
        code = counterfactual_report("code", account_report())
        llm = counterfactual_report("llm", account_report())
        del code["data"]["decision_request_ids_hash_algorithm"]

        with self.assertRaisesRegex(ComparisonReportError, "timeline hash"):
            compare_counterfactual_reports(code, llm, external_audit())

    def test_missing_provider_identity_fails_llm_evidence(self):
        code = counterfactual_report("code", account_report())
        llm = counterfactual_report("llm", account_report())
        llm["run"]["provider"] = None

        result = compare_counterfactual_reports(code, llm, external_audit())

        self.assertFalse(result["llm_provider_evidence"]["passed"])
        self.assertFalse(
            result["llm_provider_evidence"]["checks"]["recognized_provider"]
        )


def counterfactual_report(
    mode: str,
    report: dict[str, object],
    *,
    request_ids: list[int] | None = None,
) -> dict[str, object]:
    request_ids = request_ids or [*range(70975, 71014), 71897]
    digest = hashlib.sha256()
    for request_id in request_ids:
        digest.update(f"{request_id}\n".encode("ascii"))
    cadence = (
        "first request observing a newly completed 15m candle"
        if mode == "llm"
        else "new-15m"
    )
    policies = {
        mode: (
            {
                "decision_requests": 40,
                "valid_responses": 40,
                "invalid_responses": 0,
                "finish_reason_stop": 40,
                "max_estimated_prompt_tokens": 5_000,
                "usage": {
                    "prompt_tokens": 150_000,
                    "completion_tokens": 5_000,
                },
                "decision_samples": [
                    {"request_id": request_id} for request_id in request_ids
                ],
            }
            if mode == "llm"
            else {}
        )
    }
    return {
        "run": {
            "mode": mode,
            "provider": "openai-compatible" if mode == "llm" else None,
            "engine": "nofx_counterfactual_v1",
            "split_ratio": 0.7,
            "split_at": "2026-07-01T00:13:30+00:00",
            "effective_start": "2026-07-01T00:13:30+00:00",
            "effective_end": None,
            "max_decisions": 40,
            "max_estimated_prompt_tokens": 10_000,
            "decision_cadence": cadence,
            "strategy_config": {"name": "strict"},
            "account_config": {"initial_equity": 10_000},
        },
        "data": {
            "requests_seen": 44,
            "requests_parsed": 44,
            "parse_errors": 0,
            "decision_requests": 40,
            "last_decision_request_id": 71897,
            "decision_request_ids_hash_algorithm": "sha256-request-id-lines-v1",
            "decision_request_ids_sha256": digest.hexdigest(),
        },
        "policies": policies,
        "accounts": {mode: report},
        "stopped_reason": None,
    }


def external_audit() -> dict[str, object]:
    return {
        "source": "hyperliquid-mainnet",
        "supported_symbols": ["HYPEUSDT"],
        "unsupported_symbols": ["LABUSDT"],
        "run": {"request_split_at": "2026-07-01T00:13:30+00:00"},
        "prompt_stream": {"parse_errors": 0},
        "gate": {"passed": True, "scope": "exactly_mapped_symbols"},
    }


if __name__ == "__main__":
    unittest.main()
