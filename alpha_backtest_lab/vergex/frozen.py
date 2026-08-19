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
    identity = source.database_identity()["metadata_sha256"]
    if run.get("database_metadata_sha256") != identity:
        raise FrozenReportError("walk-forward report database identity does not match --db")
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
    validate_prompt_data_gate(report.get("data_gate"))
    return report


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
