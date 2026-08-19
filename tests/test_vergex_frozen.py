from __future__ import annotations

import unittest

from alpha_backtest_lab.vergex.frozen import FrozenReportError, validate_prompt_data_gate


class VergexFrozenReportTest(unittest.TestCase):
    def test_prompt_data_gate_requires_expected_boolean_checks(self):
        gate = {
            "passed": True,
            "checks": {"requests_present": True, "parse_ratio": True},
        }

        self.assertIs(gate, validate_prompt_data_gate(gate))

        gate["checks"]["parse_ratio"] = False
        with self.assertRaisesRegex(FrozenReportError, "inconsistent"):
            validate_prompt_data_gate(gate)

    def test_prompt_data_gate_rejects_missing_required_check(self):
        with self.assertRaisesRegex(FrozenReportError, "inconsistent"):
            validate_prompt_data_gate(
                {"passed": True, "checks": {"requests_present": True}}
            )


if __name__ == "__main__":
    unittest.main()
