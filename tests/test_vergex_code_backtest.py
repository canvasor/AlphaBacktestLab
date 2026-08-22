from __future__ import annotations

import unittest

from scripts.run_vergex_code_backtest import (
    _force_research_only_gate,
    _prompt_data_gate_for_window,
    _resolve_window,
)


class VergexCodeBacktestTest(unittest.TestCase):
    def test_development_window_stops_before_embargo_and_oos(self):
        frozen = {
            "split": {
                "development_start": "2026-05-01T00:00:00+00:00",
                "development_end": "2026-06-30T04:00:00+00:00",
                "oos_start": "2026-07-01T00:00:00+00:00",
                "oos_end": "2026-08-01T00:00:00+00:00",
            }
        }

        development = _resolve_window(frozen, research_development_only=True)
        oos = _resolve_window(frozen, research_development_only=False)

        self.assertEqual(frozen["split"]["development_end"], development["end"])
        self.assertFalse(development["deployment_eligible"])
        self.assertEqual(frozen["split"]["oos_start"], oos["start"])
        self.assertTrue(oos["deployment_eligible"])

    def test_research_gate_uses_observed_data_and_cannot_deploy(self):
        observed = _prompt_data_gate_for_window(
            {
                "versions": {
                    "selected": {"requests_seen": 100, "requests_accepted": 99}
                }
            },
            frozen_versions=("selected",),
            frozen_gate={"passed": False},
            deployment_eligible=False,
        )
        gate = _force_research_only_gate(
            {"passed": True, "checks": {"positive_return": True}}
        )

        self.assertTrue(observed["passed"])
        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["frozen_oos_window"])


if __name__ == "__main__":
    unittest.main()
