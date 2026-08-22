from __future__ import annotations

import unittest

from scripts.run_vergex_research_job import (
    _normalized_args,
    _validate_name,
    _validate_script_args,
)


class VergexResearchJobTest(unittest.TestCase):
    def test_normalizes_separator(self):
        self.assertEqual(["--agent", "hugeincrease"], _normalized_args(["--", "--agent", "hugeincrease"]))

    def test_requires_allowlisted_script_arguments(self):
        with self.assertRaisesRegex(SystemExit, "--output"):
            _validate_script_args("version-manifest", ["--agents", "hugeincrease"])
        _validate_script_args(
            "version-manifest",
            ["--agents", "hugeincrease", "--output", "manifest.json"],
        )

    def test_rejects_preflight_and_unsafe_name(self):
        with self.assertRaisesRegex(SystemExit, "preflight"):
            _validate_script_args(
                "code-backtest",
                [
                    "--agent",
                    "hugeincrease",
                    "--walkforward-report",
                    "wf.json",
                    "--output",
                    "code.json",
                    "--preflight",
                ],
            )
        with self.assertRaises(SystemExit):
            _validate_name("../job")


if __name__ == "__main__":
    unittest.main()
