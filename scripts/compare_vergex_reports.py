#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact


class ComparisonError(ValueError):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare separate Vergex code-only and LLM-only OOS reports."
    )
    parser.add_argument("--code-report", required=True)
    parser.add_argument("--llm-report", required=True)
    parser.add_argument("--output", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        code = _load_report(Path(args.code_report), "code")
        llm = _load_report(Path(args.llm_report), "LLM")
        report = compare_reports(
            code,
            llm,
            code_report=args.code_report,
            llm_report=args.llm_report,
        )
    except ComparisonError as exc:
        raise SystemExit(str(exc)) from exc
    write_json_artifact(args.output, report)
    print(
        json.dumps(
            {
                "output": args.output,
                "agent": report["run"]["agent"],
                "winner": report["selection"]["winner"],
                "deployment_allowed": report["selection"]["deployment_allowed"],
                "candidate_gates": {
                    name: candidate["gate"]
                    for name, candidate in report["candidates"].items()
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def compare_reports(
    code: dict[str, Any],
    llm: dict[str, Any],
    *,
    code_report: str = "code.json",
    llm_report: str = "llm.json",
) -> dict[str, Any]:
    code_run = _validate_candidate_report(code, candidate="code")
    llm_run = _validate_candidate_report(llm, candidate="llm")
    if code_run.get("price_quality_policy", "legacy") != llm_run.get("price_quality_policy", "legacy"):
        raise ComparisonError("code and LLM use different price quality execution contracts")
    identity_fields = (
        "agent",
        "window",
        "observed_database_metadata_sha256",
        "database_metadata_sha256",
        "oos_start",
        "oos_end",
        "max_decisions",
        "versions",
        "frozen_strategy",
        "account_config",
    )
    mismatched = [
        field for field in identity_fields if code_run.get(field) != llm_run.get(field)
    ]
    if mismatched:
        raise ComparisonError(
            "code and LLM reports are not comparable: " + ", ".join(mismatched)
        )
    if code.get("system_prompt_sha256_allowlist") != llm.get("system_prompt_sha256_allowlist"):
        raise ComparisonError("code and LLM reports have different replay allowlists")
    if code.get("timeline_sha256") != llm.get("timeline_sha256"):
        raise ComparisonError("code and LLM reports have different request timelines")
    code_data = code.get("data")
    llm_data = llm.get("data")
    if not isinstance(code_data, dict) or not isinstance(llm_data, dict):
        raise ComparisonError("candidate report data statistics are missing")
    comparable_data_fields = (
        "decision_requests",
        "requests_seen",
        "requests_parsed",
        "first_request_id",
        "last_request_id",
        "first_market_at",
        "last_market_at",
        "max_bars_per_series",
    )
    data_mismatched = [
        field for field in comparable_data_fields if code_data.get(field) != llm_data.get(field)
    ]
    if data_mismatched:
        raise ComparisonError(
            "code and LLM reports processed different data: " + ", ".join(data_mismatched)
        )

    candidates = {
        "code": _candidate_summary(code, "code", code_report),
        "llm": _candidate_summary(llm, "llm", llm_report),
    }
    eligible = [name for name, value in candidates.items() if value["gate"]["passed"]]
    winner = (
        max(
            eligible,
            key=lambda name: float(candidates[name]["metrics"]["total_return_pct"]),
        )
        if eligible
        else None
    )
    return {
        "schema_version": 1,
        "run": {
            "engine": "vergex_report_comparison_v1",
            "git_commit": _git_commit(),
            "agent": code_run["agent"],
            "window": code_run.get("window"),
            "database_metadata_sha256": code_run["database_metadata_sha256"],
            "oos_start": code_run["oos_start"],
            "oos_end": code_run["oos_end"],
            "max_decisions": code_run["max_decisions"],
            "versions": code_run["versions"],
            "timeline_sha256": code["timeline_sha256"],
            "code_report": code_report,
            "llm_report": llm_report,
        },
        "comparability": {
            "passed": True,
            "same_frozen_contract": True,
            "same_request_timeline": True,
            "same_decision_count": True,
            "separate_accounts": True,
        },
        "candidates": candidates,
        "selection": {
            "winner": winner,
            "eligible_candidates": sorted(eligible),
            "deployment_allowed": winner is not None,
            "action": (
                "eligible_for_paper_trading"
                if winner is not None
                else "remain_in_research_mode"
            ),
        },
    }


def _validate_candidate_report(
    report: dict[str, Any], *, candidate: str
) -> dict[str, Any]:
    if report.get("schema_version") != 1:
        raise ComparisonError(f"unsupported {candidate} report")
    run = report.get("run")
    if not isinstance(run, dict) or run.get("mode") != candidate:
        raise ComparisonError(f"{candidate} report is not {candidate}-only")
    expected_engine = f"vergex_{candidate}_counterfactual_v1"
    accepted_engines = {expected_engine}
    if run.get("window", {}).get("kind") == "post_freeze_research":
        accepted_engines.add(f"vergex_{candidate}_research_counterfactual_v1")
        if run["window"].get("deployment_eligible") is not False:
            raise ComparisonError("post-freeze report must remain research-only")
        if report.get("selection", {}).get("deployment_allowed") is not False:
            raise ComparisonError("post-freeze report cannot allow deployment")
    if run.get("engine") not in accepted_engines:
        raise ComparisonError(f"unexpected {candidate} report engine")
    accounts = report.get("accounts")
    policies = report.get("policies")
    if not isinstance(accounts, dict) or set(accounts) != {candidate}:
        raise ComparisonError(f"{candidate} report account isolation failed")
    if not isinstance(policies, dict) or set(policies) != {candidate}:
        raise ComparisonError(f"{candidate} report policy isolation failed")
    selection = report.get("selection")
    if (
        not isinstance(selection, dict)
        or selection.get("candidate") != candidate
        or not isinstance(selection.get("gate"), dict)
        or not isinstance(selection["gate"].get("passed"), bool)
        or not isinstance(selection.get("deployment_allowed"), bool)
        or selection["deployment_allowed"] is not selection["gate"]["passed"]
    ):
        raise ComparisonError(f"{candidate} report selection is invalid")
    return run


def _candidate_summary(
    report: dict[str, Any], candidate: str, source_report: str
) -> dict[str, Any]:
    account = report["accounts"][candidate]
    metrics = account.get("metrics")
    if not isinstance(metrics, dict):
        raise ComparisonError(f"{candidate} report metrics are missing")
    return {
        "source_report": source_report,
        "metrics": metrics,
        "policy": report["policies"][candidate],
        "gate": report["selection"]["gate"],
    }


def _load_report(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ComparisonError(f"cannot load {label} report: {path}") from exc
    if not isinstance(value, dict):
        raise ComparisonError(f"{label} report root must be an object")
    return value


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


if __name__ == "__main__":
    raise SystemExit(main())
