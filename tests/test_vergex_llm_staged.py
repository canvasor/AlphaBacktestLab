from __future__ import annotations

import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from alpha_backtest_lab.nofx.llm import ReplayCache
from scripts.run_vergex_llm_staged import (
    _build_batch_command,
    _seed_stage2_cache,
    evaluate_report,
)


class VergexLlmStagedTest(unittest.TestCase):
    def test_parser_accepts_highoi_and_static(self):
        from scripts.run_vergex_llm_staged import build_parser

        args = build_parser().parse_args(
            [
                "--agent",
                "highoi",
                "--walkforward-report",
                "highoi.json",
                "--execute-llm",
            ]
        )

        self.assertEqual("highoi", args.agent)
        static_args = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--execute-llm",
            ]
        )
        self.assertEqual("static", static_args.agent)

    def test_batch_command_preserves_agent_report_and_budget(self):
        args = Namespace(
            db="capture.sqlite",
            agent="Nexus",
            walkforward_report="nexus.json",
            external_audit="external.json",
            research_development_only=True,
            max_output_tokens=1024,
            max_estimated_prompt_tokens=10_000,
            llm_thinking_mode="disabled",
            llm_strategy_version="vergex-llm-strategy-v2",
        )

        command = _build_batch_command(
            args,
            decisions=10,
            new_call_budget=10,
            cache=Path("cache.sqlite"),
            report=Path("report.json"),
        )

        self.assertEqual("Nexus", command[command.index("--agent") + 1])
        self.assertEqual("nexus.json", command[command.index("--walkforward-report") + 1])
        self.assertNotIn("--mode", command)
        self.assertEqual("10", command[command.index("--max-provider-calls") + 1])
        self.assertEqual(
            "vergex-llm-strategy-v2",
            command[command.index("--llm-strategy-version") + 1],
        )
        self.assertEqual("external.json", command[command.index("--external-audit") + 1])
        self.assertIn("--research-development-only", command)

    def test_schema_and_open_gates(self):
        report = sample_report()

        self.assertTrue(evaluate_report(report, require_open=False)["passed"])
        self.assertTrue(evaluate_report(report, require_open=True)["passed"])
        report["policies"]["llm"]["actions"] = {"watch": 10}
        self.assertFalse(evaluate_report(report, require_open=True)["passed"])

    def test_open_action_without_executed_trade_does_not_expand(self):
        report = sample_report()
        report["accounts"]["llm"]["metrics"]["trade_count"] = 0

        gate = evaluate_report(report, require_open=True)

        self.assertTrue(gate["checks"]["produced_open_action"])
        self.assertFalse(gate["checks"]["executed_trade"])
        self.assertFalse(gate["passed"])

    def test_gate_rejects_wrong_model_or_incomplete_telemetry(self):
        report = sample_report()
        report["run"]["model_identity_gate"]["passed"] = False
        report["policies"]["llm"]["usage"]["complete_responses"] = 9

        gate = evaluate_report(report, require_open=False)

        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["deepseek_model"])
        self.assertFalse(gate["checks"]["complete_provider_telemetry"])

    def test_missing_responses_reduce_validity_rate(self):
        report = sample_report()
        report["policies"]["llm"]["valid_responses"] = 8
        report["policies"]["llm"]["invalid_responses"] = 1
        report["policies"]["llm"]["usage"]["prompt_tokens"] = 36_000
        report["policies"]["llm"]["usage"]["complete_responses"] = 9

        gate = evaluate_report(report, require_open=False)

        self.assertEqual(0.8, gate["validity_rate"])
        self.assertEqual(4000, gate["average_actual_prompt_tokens"])
        self.assertFalse(gate["checks"]["validity_rate"])

    def test_stage2_cache_merges_stage1(self):
        with tempfile.TemporaryDirectory() as directory:
            first_path = Path(directory) / "first.sqlite"
            second_path = Path(directory) / "second.sqlite"
            first = ReplayCache(first_path)
            first.put("first", "one", {"prompt_tokens": 10})
            first.close()
            second = ReplayCache(second_path)
            second.put("second", "two", {"prompt_tokens": 20})
            second.close()

            _seed_stage2_cache(first_path, second_path)

            merged = ReplayCache(second_path)
            self.assertEqual("one", merged.get("first")[0])
            self.assertEqual("two", merged.get("second")[0])
            merged.close()


def sample_report() -> dict:
    return {
        "run": {
            "model_identity_gate": {"passed": True},
            "model": "deepseek-v4-flash:cloud",
            "max_decisions": 10,
            "max_provider_calls": 10,
            "max_estimated_prompt_tokens": 10_000,
            "llm_thinking_mode": "disabled",
        },
        "policies": {
            "llm": {
                "decision_requests": 10,
                "valid_responses": 10,
                "invalid_responses": 0,
                "finish_reason_stop": 10,
                "max_estimated_prompt_tokens": 5000,
                "provider_calls": 10,
                "errors": [],
                "actions": {"watch": 9, "open_long": 1},
                "usage": {
                    "prompt_tokens": 40_000,
                    "completion_tokens": 500,
                    "complete_responses": 10,
                },
            }
        },
        "accounts": {"llm": {"metrics": {"trade_count": 1}}},
    }


if __name__ == "__main__":
    unittest.main()
