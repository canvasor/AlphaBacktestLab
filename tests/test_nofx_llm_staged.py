from __future__ import annotations

import unittest
import tempfile
from pathlib import Path

from alpha_backtest_lab.nofx.llm import ReplayCache
from scripts.run_nofx_llm_staged import _seed_stage2_cache, evaluate_report


class NofxLlmStagedTest(unittest.TestCase):
    def test_schema_gate_and_behavior_gate(self):
        report = {
            "run": {"max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "valid_responses": 10,
                    "invalid_responses": 0,
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 38_000},
                    "actions": {"wait": 9, "open_long": 1},
                }
            },
        }

        self.assertTrue(evaluate_report(report, require_open=False)["passed"])
        self.assertTrue(evaluate_report(report, require_open=True)["passed"])

    def test_gate_rejects_truncation_and_no_open(self):
        report = {
            "run": {"max_estimated_prompt_tokens": 10_000},
            "policies": {
                "llm": {
                    "valid_responses": 10,
                    "invalid_responses": 0,
                    "finish_reason_length": 1,
                    "max_estimated_prompt_tokens": 5_600,
                    "usage": {"prompt_tokens": 38_000},
                    "actions": {"wait": 10},
                }
            },
        }

        self.assertFalse(evaluate_report(report, require_open=False)["passed"])
        self.assertFalse(evaluate_report(report, require_open=True)["passed"])

    def test_stage2_cache_merges_stage1_entries_when_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            stage1_path = Path(directory) / "stage1.sqlite"
            stage2_path = Path(directory) / "stage2.sqlite"
            stage1 = ReplayCache(stage1_path)
            stage1.put("first", "one", {"prompt_tokens": 10})
            stage1.close()
            stage2 = ReplayCache(stage2_path)
            stage2.put("second", "two", {"prompt_tokens": 20})
            stage2.close()

            _seed_stage2_cache(stage1_path, stage2_path)

            merged = ReplayCache(stage2_path)
            self.assertEqual("one", merged.get("first")[0])
            self.assertEqual("two", merged.get("second")[0])
            merged.close()


if __name__ == "__main__":
    unittest.main()
