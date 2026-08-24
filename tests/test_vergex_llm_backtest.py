from __future__ import annotations

import contextlib
import io
import unittest
from datetime import UTC, datetime, timedelta

from alpha_backtest_lab.vergex.gates import (
    evaluate_candidate_gate,
    single_candidate_selection,
)
from scripts.run_vergex_llm_backtest import (
    TimeStratifiedDecisionSelector,
    _force_research_only_gate,
    _model_identity_gate,
    _prompt_data_gate_for_window,
    _resolve_window,
    _strategy_config,
    _validate_args,
    build_parser,
)
from alpha_backtest_lab.vergex.strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
)


class VergexLlmBacktestTest(unittest.TestCase):
    def test_default_output_budget_avoids_observed_static_truncation(self):
        args = build_parser().parse_args(
            ["--agent", "static", "--walkforward-report", "static.json"]
        )

        self.assertEqual(4096, args.max_output_tokens)

    def test_full_history_window_is_explicitly_research_only(self):
        frozen = {
            "split": {
                "development_start": "2026-05-01T00:00:00+00:00",
                "development_end": "2026-06-30T04:00:00+00:00",
                "oos_start": "2026-07-01T00:00:00+00:00",
                "oos_end": "2026-08-01T00:00:00+00:00",
            }
        }

        research = _resolve_window(frozen, research_full_history=True)
        development = _resolve_window(
            frozen,
            research_full_history=False,
            research_development_only=True,
        )
        oos = _resolve_window(frozen, research_full_history=False)
        gate = _force_research_only_gate(
            {"passed": True, "checks": {"positive_return": True}}
        )

        self.assertEqual("full_history_research", research["kind"])
        self.assertEqual(frozen["split"]["development_start"], research["start"])
        self.assertFalse(research["deployment_eligible"])
        self.assertEqual("development_research", development["kind"])
        self.assertEqual(frozen["split"]["development_end"], development["end"])
        self.assertFalse(development["deployment_eligible"])
        self.assertEqual("frozen_oos", oos["kind"])
        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["frozen_oos_window"])
        self.assertTrue(gate["diagnostic_checks_without_window_passed"])

    def test_development_research_requires_embargo_boundary(self):
        with self.assertRaisesRegex(SystemExit, "no development_end"):
            _resolve_window(
                {
                    "split": {
                        "development_start": "2026-05-01T00:00:00+00:00",
                        "oos_start": "2026-07-01T00:00:00+00:00",
                        "oos_end": "2026-08-01T00:00:00+00:00",
                    }
                },
                research_full_history=False,
                research_development_only=True,
            )

    def test_research_windows_are_mutually_exclusive(self):
        parser = build_parser()
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(
                    [
                        "--agent",
                        "ai500",
                        "--walkforward-report",
                        "frozen.json",
                        "--research-full-history",
                        "--research-development-only",
                    ]
                )

    def test_stratified_research_requires_development_window(self):
        args = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-stratified",
            ]
        )

        with self.assertRaisesRegex(SystemExit, "requires"):
            _validate_args(args)

    def test_time_stratified_selector_uses_midpoints_without_future_selection(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)
        selector = TimeStratifiedDecisionSelector.from_window(
            start.isoformat(), (start + timedelta(minutes=40)).isoformat(), 4
        )
        selected = [
            at
            for minute in range(41)
            if selector(at := start + timedelta(minutes=minute))
        ]

        self.assertEqual(
            [5, 15, 25, 35],
            [int((at - start).total_seconds() / 60) for at in selected],
        )
        report = selector.report()
        self.assertEqual(4, report["selected_decisions"])
        self.assertEqual(0, report["missed_anchors"])
        self.assertEqual("time_stratified_development", report["mode"])

    def test_strategy_config_is_explicit_for_each_supported_agent(self):
        self.assertIsInstance(_strategy_config("ai500", {}), Ai500StrategyConfig)
        self.assertIsInstance(_strategy_config("Nexus", {}), NexusStrategyConfig)
        self.assertIsInstance(
            _strategy_config("hugeincrease", {}), HugeIncreaseStrategyConfig
        )
        self.assertIsInstance(_strategy_config("highoi", {}), HighOiStrategyConfig)
        self.assertIsInstance(_strategy_config("static", {}), StaticRangeStrategyConfig)
        with self.assertRaisesRegex(ValueError, "unsupported Vergex LLM agent"):
            _strategy_config("unsupported", {})

    def test_research_data_gate_uses_observed_window(self):
        frozen = {"passed": True, "checks": {"requests_present": True}}
        data = {
            "versions": {
                "selected": {"requests_seen": 100, "requests_accepted": 97},
                "ignored": {"requests_seen": 100, "requests_accepted": 100},
            }
        }

        research = _prompt_data_gate_for_window(
            data,
            frozen_versions=("selected",),
            frozen_gate=frozen,
            deployment_eligible=False,
        )
        oos = _prompt_data_gate_for_window(
            data,
            frozen_versions=("selected",),
            frozen_gate=frozen,
            deployment_eligible=True,
        )

        self.assertFalse(research["passed"])
        self.assertEqual(0.97, research["parse_ratio"])
        self.assertIs(frozen, oos)

    def test_llm_runner_has_no_compare_mode(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(
                    [
                        "--agent",
                        "ai500",
                        "--walkforward-report",
                        "frozen.json",
                        "--mode",
                        "compare",
                    ]
                )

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

        gate = evaluate_candidate_gate(
            candidate="llm",
            account=accounts["llm"],
            policy=policies["llm"],
            prompt_data_gate={"passed": False},
        )
        selection = single_candidate_selection("llm", gate)

        self.assertFalse(selection["gate"]["checks"]["llm_validity"])
        self.assertFalse(selection["gate"]["checks"]["prompt_market_data"])
        self.assertFalse(selection["deployment_allowed"])

    def test_llm_validity_excludes_explicit_no_call_warmup(self):
        metrics = {
            "trade_count": 30,
            "total_return_pct": 1,
            "profit_factor": 1.2,
            "net_pnl": 100,
            "max_drawdown_pct": 1,
            "stress_2x_cost_return_pct": 0.5,
        }
        gate = evaluate_candidate_gate(
            candidate="llm",
            account={"metrics": metrics},
            policy={
                "decision_requests": 450,
                "warmup_skips": 350,
                "provider_eligible_decisions": 100,
                "valid_responses": 98,
            },
            prompt_data_gate=prompt_data_gate(),
        )

        self.assertTrue(gate["checks"]["llm_validity"])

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

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )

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

        blocked_gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate={"passed": False},
        )
        allowed_gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
        )
        blocked = single_candidate_selection("code", blocked_gate)
        allowed = single_candidate_selection("code", allowed_gate)

        self.assertFalse(blocked["deployment_allowed"])
        self.assertFalse(blocked["gate"]["checks"]["prompt_market_data"])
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

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )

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

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=report,
        )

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
