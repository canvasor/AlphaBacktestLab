from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .source import VergexRequestSource


class FrozenReportError(ValueError):
    pass


def load_frozen_walkforward_report(
    path: str | Path,
    *,
    source: VergexRequestSource,
    agent: str,
) -> dict[str, Any]:
    path = Path(path)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrozenReportError(f"cannot load walk-forward report: {path}") from exc
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise FrozenReportError("unsupported walk-forward report")
    run = report.get("run")
    if not isinstance(run, dict) or run.get("agent") != agent:
        raise FrozenReportError("walk-forward report does not match agent")
    versions = report.get("versions")
    if not isinstance(versions, list) or not versions or not all(
        isinstance(value, str) and value for value in versions
    ):
        raise FrozenReportError("walk-forward report has no valid frozen versions")
    final_config = report.get("final_config")
    if (
        not isinstance(final_config, dict)
        or not isinstance(final_config.get("parameters"), dict)
        or not final_config["parameters"]
    ):
        raise FrozenReportError("walk-forward report has no valid frozen strategy")
    split = report.get("split")
    if not isinstance(split, dict) or not all(
        isinstance(split.get(key), str) and split[key]
        for key in ("oos_start", "oos_end")
    ):
        raise FrozenReportError("walk-forward report has no valid frozen OOS window")
    database_validation = _validate_database_identity(report, source)
    validate_prompt_data_gate(report.get("data_gate"))
    report["_database_validation"] = database_validation
    return report


def _validate_database_identity(
    report: dict[str, Any], source: VergexRequestSource
) -> dict[str, Any]:
    run = report["run"]
    expected = run.get("database_metadata_sha256")
    observed = source.database_identity()["metadata_sha256"]
    if not isinstance(expected, str) or not expected:
        raise FrozenReportError("walk-forward report has no database identity")
    if observed == expected:
        return {
            "mode": "exact_metadata",
            "frozen_database_metadata_sha256": expected,
            "observed_database_metadata_sha256": observed,
            "passed": True,
        }

    split = report.get("split")
    oos = report.get("oos")
    data = oos.get("data") if isinstance(oos, dict) else None
    if not isinstance(split, dict) or not isinstance(data, dict):
        raise FrozenReportError(
            "walk-forward report database identity does not match --db"
        )
    current = source.range_coverage(
        start=str(split.get("oos_start", "")), end=str(split.get("oos_end", ""))
    )
    expected_boundary = {
        "request_count": data.get("requests_seen"),
        "first_request_id": data.get("first_request_id"),
        "last_request_id": data.get("last_request_id"),
    }
    current_boundary = {
        key: current.get(key)
        for key in ("request_count", "first_request_id", "last_request_id")
    }
    if (
        any(not isinstance(value, int) for value in expected_boundary.values())
        or current_boundary != expected_boundary
    ):
        raise FrozenReportError(
            "walk-forward report database identity changed and frozen OOS boundary does not match"
        )
    return {
        "mode": "append_only_oos_boundary",
        "frozen_database_metadata_sha256": expected,
        "observed_database_metadata_sha256": observed,
        "oos_boundary": current_boundary,
        "passed": True,
    }


def validate_prompt_data_gate(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("passed"), bool):
        raise FrozenReportError("walk-forward report is missing a valid prompt data gate")
    checks = value.get("checks")
    required = {"requests_present", "parse_ratio"}
    if (
        not isinstance(checks, dict)
        or not required.issubset(checks)
        or any(not isinstance(result, bool) for result in checks.values())
        or value["passed"] is not all(checks.values())
    ):
        raise FrozenReportError("walk-forward report prompt data gate is inconsistent")
    return value


__all__ = [
    "FrozenReportError",
    "load_frozen_walkforward_report",
    "validate_prompt_data_gate",
]
