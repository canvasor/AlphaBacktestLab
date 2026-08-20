from __future__ import annotations

import unittest

from scripts.run_vergex_llm_job import (
    _normalized_backtest_args,
    _validate_backtest_args,
    _validate_name,
)


class VergexLlmJobTest(unittest.TestCase):
    def test_normalizes_argparse_separator(self):
        self.assertEqual(
            ["--agent", "ai500"],
            _normalized_backtest_args(["--", "--agent", "ai500"]),
        )

    def test_requires_resumable_explicit_llm_job_arguments(self):
        with self.assertRaisesRegex(SystemExit, "--cache"):
            _validate_backtest_args(["--execute-llm", "--output", "report.json"])
        _validate_backtest_args(
            ["--execute-llm", "--output", "report.json", "--cache", "cache.sqlite"]
        )

    def test_rejects_unsafe_job_name(self):
        with self.assertRaises(SystemExit):
            _validate_name("../job")
        _validate_name("ai500-v2-development")


if __name__ == "__main__":
    unittest.main()
