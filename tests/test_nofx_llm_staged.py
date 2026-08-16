from __future__ import annotations

import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from alpha_backtest_lab.nofx.llm import ReplayCache
from scripts.run_nofx_llm_staged import (
    _build_batch_command,
    _seed_stage2_cache,
    evaluate_decision_capacity,
    evaluate_report,
)


class NofxLlmStagedTest(unittest.TestCase):
    def test_batch_command_keeps_db_and_cadence_values_with_their_flags(self):
        args = Namespace(
            provider="ollama",
            db="capture.sqlite",
            decision_cadence="utc-daily",
            max_output_tokens=4096,
            max_estimated_prompt_tokens=10_000,
            llm_thinking_mode="disabled",
        )

        command = _build_batch_command(
            args,
            decisions=10,
            new_call_budget=10,
            cache=Path("cache.sqlite"),
            report=Path("report.json"),
        )

        self.assertEqual("capture.sqlite", command[command.index("--db") + 1])
        self.assertEqual(
            "utc-daily",
            command[command.index("--decision-cadence") + 1],
        )

    def test_schema_gate_and_behavior_gate(self):
        report = {
            "run": {"max_decisions": 10, "max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "valid_responses": 10,
                    "decision_requests": 10,
                    "invalid_responses": 0,
                    "finish_reason_stop": 10,
                    "errors": [],
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 38_000, "completion_tokens": 1_000},
                    "actions": {"wait": 9, "open_long": 1},
                }
            },
        }

        self.assertTrue(evaluate_report(report, require_open=False)["passed"])
        self.assertTrue(evaluate_report(report, require_open=True)["passed"])

    def test_gate_rejects_truncation_and_no_open(self):
        report = {
            "run": {"max_decisions": 10, "max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "valid_responses": 10,
                    "decision_requests": 10,
                    "invalid_responses": 0,
                    "finish_reason_stop": 9,
                    "finish_reason_length": 1,
                    "errors": [],
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 38_000, "completion_tokens": 1_000},
                    "actions": {"wait": 10},
                }
            },
        }

        self.assertFalse(evaluate_report(report, require_open=False)["passed"])
        self.assertFalse(evaluate_report(report, require_open=True)["passed"])

    def test_gate_rejects_thinking_when_disabled(self):
        report = {
            "run": {
                "max_decisions": 10,
                "max_estimated_prompt_tokens": 10_000,
                "llm_thinking_mode": "disabled",
            },
            "policies": {
                "llm": {
                    "valid_responses": 10,
                    "invalid_responses": 0,
                    "decision_requests": 10,
                    "finish_reason_stop": 10,
                    "errors": [],
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {
                        "prompt_tokens": 38_000,
                        "completion_tokens": 1_000,
                        "thinking_responses": 1,
                    },
                    "actions": {"wait": 10},
                }
            },
        }

        gate = evaluate_report(report, require_open=False)

        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["no_unexpected_thinking"])

    def test_gate_rejects_incomplete_sample(self):
        report = {
            "run": {"max_decisions": 10, "max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "decision_requests": 1,
                    "valid_responses": 1,
                    "invalid_responses": 0,
                    "finish_reason_stop": 1,
                    "errors": [],
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 3_800, "completion_tokens": 100},
                    "actions": {"wait": 1},
                }
            },
        }

        gate = evaluate_report(report, require_open=False)

        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["completed_decisions"])

    def test_gate_rejects_incomplete_ollama_telemetry(self):
        report = {
            "run": {
                "provider": "ollama-cloud",
                "max_decisions": 10,
                "max_estimated_prompt_tokens": 10_000,
            },
            "policies": {
                "llm": {
                    "decision_requests": 10,
                    "valid_responses": 10,
                    "invalid_responses": 0,
                    "finish_reason_stop": 10,
                    "errors": [],
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {
                        "prompt_tokens": 38_000,
                        "completion_tokens": 1_000,
                        "complete_responses": 9,
                    },
                    "actions": {"wait": 10},
                }
            },
        }

        gate = evaluate_report(report, require_open=False)

        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["complete_provider_telemetry"])

    def test_gate_rejects_missing_provider_evidence(self):
        report = {
            "run": {"max_decisions": 10, "max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "decision_requests": 10,
                    "valid_responses": 10,
                    "invalid_responses": 0,
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 38_000},
                    "actions": {"wait": 10},
                }
            },
        }

        gate = evaluate_report(report, require_open=False)

        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["complete_finish_reasons"])
        self.assertFalse(gate["checks"]["positive_completion_tokens"])

    def test_daily_capacity_gate_stops_before_undersized_batch(self):
        daily = evaluate_decision_capacity(
            "utc-daily",
            available_utc_days=17,
            requested_decisions=40,
        )
        all_updates = evaluate_decision_capacity(
            "new-15m",
            available_utc_days=None,
            requested_decisions=40,
        )

        self.assertFalse(daily["passed"])
        self.assertEqual(17, daily["available_utc_days_upper_bound"])
        self.assertTrue(all_updates["passed"])

    def test_stage2_cache_merges_stage1_entries_when_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            stage1_path = Path(directory) / "stage1.sqlite"
            stage2_path = Path(directory) / "stage2.sqlite"
            stage1 = ReplayCache(stage1_path)
            stage1.put("first", "one", {"prompt_tokens": 10})
            stage1.close()
            stage2 = ReplayCache(stage2_path)
            stage2.put("second", "two", {"prompt_tokens": 20})
            stage2.put("first", "stale", {"prompt_tokens": 5})
            stage2.close()

            _seed_stage2_cache(stage1_path, stage2_path)

            merged = ReplayCache(stage2_path)
            self.assertEqual("one", merged.get("first")[0])
            self.assertEqual("two", merged.get("second")[0])
            merged.close()


if __name__ == "__main__":
    unittest.main()
