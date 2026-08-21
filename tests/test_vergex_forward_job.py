from __future__ import annotations

import unittest

from scripts.run_vergex_forward_job import (
    _argument_value,
    _normalized_forward_args,
    _validate_forward_args,
    _validate_name,
)


VALID_ARGS = [
    "--execute-llm",
    "--walkforward-report",
    "walkforward.json",
    "--candidate-report",
    "candidate.json",
    "--candidate-sha256",
    "a" * 64,
    "--forward-start",
    "2026-08-21T00:00:00+00:00",
    "--state",
    "state.json",
    "--report",
    "report.json",
    "--cache",
    "cache.sqlite",
]


class VergexForwardJobTest(unittest.TestCase):
    def test_normalizes_argparse_separator(self):
        self.assertEqual(
            ["--agent", "ai500"],
            _normalized_forward_args(["--", "--agent", "ai500"]),
        )

    def test_requires_explicit_persistent_arguments(self):
        with self.assertRaisesRegex(SystemExit, "--cache"):
            _validate_forward_args(VALID_ARGS[:-2])
        _validate_forward_args(VALID_ARGS)

    def test_rejects_short_lived_modes_and_missing_values(self):
        with self.assertRaisesRegex(SystemExit, "cannot use"):
            _validate_forward_args([*VALID_ARGS, "--once"])
        with self.assertRaisesRegex(SystemExit, "explicit value"):
            _argument_value(["--state", "--report", "report.json"], "--state")

    def test_rejects_unsafe_job_name(self):
        with self.assertRaises(SystemExit):
            _validate_name("../job")
        _validate_name("ai500-v2-forward")


if __name__ == "__main__":
    unittest.main()
