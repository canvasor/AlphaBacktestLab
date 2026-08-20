from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.vergex.frozen import (
    FrozenReportError,
    load_frozen_walkforward_report,
    validate_prompt_data_gate,
)


class VergexFrozenReportTest(unittest.TestCase):
    def test_accepts_append_only_database_when_frozen_oos_boundary_matches(self):
        report = frozen_report()
        source = FakeSource(
            identity="new",
            boundary={
                "request_count": 2,
                "first_request_id": 10,
                "last_request_id": 11,
            },
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frozen.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            loaded = load_frozen_walkforward_report(
                path, source=source, agent="ai500"
            )

        self.assertEqual(
            "append_only_oos_boundary", loaded["_database_validation"]["mode"]
        )

    def test_rejects_changed_frozen_oos_boundary(self):
        report = frozen_report()
        source = FakeSource(
            identity="new",
            boundary={
                "request_count": 3,
                "first_request_id": 10,
                "last_request_id": 12,
            },
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frozen.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(FrozenReportError, "boundary does not match"):
                load_frozen_walkforward_report(path, source=source, agent="ai500")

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


class FakeSource:
    def __init__(self, *, identity: str, boundary: dict[str, int]) -> None:
        self.identity = identity
        self.boundary = boundary

    def database_identity(self) -> dict[str, str]:
        return {"metadata_sha256": self.identity}

    def range_coverage(self, *, start: str, end: str) -> dict[str, int]:
        return self.boundary


def frozen_report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "run": {"agent": "ai500", "database_metadata_sha256": "old"},
        "versions": ["version"],
        "final_config": {"parameters": {"risk": 1}},
        "split": {"oos_start": "start", "oos_end": "end"},
        "data_gate": {
            "passed": True,
            "checks": {"requests_present": True, "parse_ratio": True},
        },
        "oos": {
            "data": {
                "requests_seen": 2,
                "first_request_id": 10,
                "last_request_id": 11,
            }
        },
    }


if __name__ == "__main__":
    unittest.main()
