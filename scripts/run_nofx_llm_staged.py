#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx.source import NofxRequestSource

COUNTERFACTUAL_SCRIPT = ROOT / "scripts" / "run_nofx_counterfactual.py"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run gated NOFX LLM batches: 10 schema checks, then 30 additional decisions."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--output-dir", default="reports/nofx_llm_stages")
    parser.add_argument("--cache-dir", default="/tmp/nofx_llm_stages")
    parser.add_argument("--provider", choices=("openai", "ollama"), default="ollama")
    parser.add_argument("--stage1-decisions", type=int, default=10)
    parser.add_argument("--decision-cadence", choices=("new-15m", "utc-daily"), default="utc-daily")
    parser.add_argument("--stage2-additional-decisions", type=int, default=30)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--llm-thinking-mode", choices=("disabled", "enabled"), default="disabled")
    parser.add_argument("--execute-llm", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.execute_llm:
        raise SystemExit("real LLM calls require explicit --execute-llm")
    if args.stage1_decisions < 1 or args.stage2_additional_decisions < 1:
        raise SystemExit("stage decision counts must be positive")
    total_decisions = args.stage1_decisions + args.stage2_additional_decisions
    available_utc_days = None
    if args.decision_cadence == "utc-daily":
        source = NofxRequestSource(args.db, batch_size=4)
        split_at = source.timestamp_at_fraction(0.7)
        available_utc_days = source.count_request_utc_days(start=split_at)
    capacity_gate = evaluate_decision_capacity(
        args.decision_cadence,
        available_utc_days=available_utc_days,
        requested_decisions=total_decisions,
    )
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if not capacity_gate["passed"]:
        manifest = {
            "provider": args.provider,
            "decision_cadence": args.decision_cadence,
            "capacity_gate": capacity_gate,
            "stage1": None,
            "stage2": None,
            "expansion_gate": {
                "passed": False,
                "action": "insufficient_utc_days",
            },
        }
        _write_manifest(output_dir / "manifest.json", manifest)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    stage1_report = output_dir / "stage1_schema.json"
    stage1_cache = cache_dir / "stage1_schema.sqlite"
    _run_batch(
        args,
        decisions=args.stage1_decisions,
        new_call_budget=args.stage1_decisions,
        cache=stage1_cache,
        report=stage1_report,
    )
    first = _load_report(stage1_report)
    stage1_gate = evaluate_report(first, require_open=False)
    manifest: dict[str, object] = {
        "decision_cadence": args.decision_cadence,
        "capacity_gate": capacity_gate,
        "provider": args.provider,
        "stage1": {
            "report": str(stage1_report),
            "cache": str(stage1_cache),
            "gate": stage1_gate,
        },
        "stage2": None,
        "expansion_gate": {"passed": False, "action": "stop_after_stage1"},
    }
    if not stage1_gate["passed"]:
        _write_manifest(output_dir / "manifest.json", manifest)
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    stage2_report = output_dir / "stage2_behavior.json"
    stage2_cache = cache_dir / "stage2_behavior.sqlite"
    _seed_stage2_cache(stage1_cache, stage2_cache)
    _run_batch(
        args,
        decisions=total_decisions,
        new_call_budget=args.stage2_additional_decisions,
        cache=stage2_cache,
        report=stage2_report,
    )
    second = _load_report(stage2_report)
    stage2_gate = evaluate_report(second, require_open=True)
    manifest["stage2"] = {
        "report": str(stage2_report),
        "cache": str(stage2_cache),
        "gate": stage2_gate,
        "total_decisions": total_decisions,
        "additional_call_budget": args.stage2_additional_decisions,
    }
    manifest["expansion_gate"] = {
        "passed": stage2_gate["passed"],
        "action": "eligible_for_larger_llm_research" if stage2_gate["passed"] else "stop_after_stage2",
    }
    _write_manifest(output_dir / "manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def evaluate_decision_capacity(
    decision_cadence: str,
    *,
    available_utc_days: int | None,
    requested_decisions: int,
) -> dict[str, object]:
    applies = decision_cadence == "utc-daily"
    available = available_utc_days if applies else None
    passed = not applies or (
        available is not None and available >= requested_decisions
    )
    return {
        "passed": passed,
        "applies": applies,
        "available_utc_days_upper_bound": available,
        "requested_decisions": requested_decisions,
    }


def evaluate_report(report: dict[str, object], *, require_open: bool) -> dict[str, object]:
    policy = report["policies"]["llm"]
    valid = int(policy.get("valid_responses", 0))
    invalid = int(policy.get("invalid_responses", 0))
    evaluated = valid + invalid
    expected_decisions = int(report["run"].get("max_decisions") or 0)
    decision_requests = int(policy.get("decision_requests", 0))
    validity_rate = valid / evaluated if evaluated else 0.0
    actions = policy.get("actions", {})
    open_actions = (
        int(actions.get("open_long", 0))
        + int(actions.get("open_short", 0))
    )
    usage = policy.get("usage", {})
    prompt_tokens = int(usage.get("prompt_tokens", 0))
    completion_tokens = int(usage.get("completion_tokens", 0))
    average_actual_prompt_tokens = prompt_tokens / evaluated if evaluated else None
    max_estimated = int(policy.get("max_estimated_prompt_tokens", 0))
    token_limit = int(report["run"]["max_estimated_prompt_tokens"])
    checks = {
        "completed_decisions": (
            expected_decisions > 0
            and decision_requests == expected_decisions
            and evaluated == expected_decisions
        ),
        "validity_rate": validity_rate >= 0.98,
        "no_recorded_errors": not policy.get("errors"),
        "complete_finish_reasons": (
            int(policy.get("finish_reason_stop", 0))
            + int(policy.get("finish_reason_length", 0))
            == expected_decisions
        ),
        "estimated_prompt_tokens": 0 < max_estimated <= token_limit,
        "actual_average_prompt_tokens": (
            average_actual_prompt_tokens is not None
            and average_actual_prompt_tokens > 0
            and average_actual_prompt_tokens <= token_limit
        ),
        "positive_completion_tokens": completion_tokens > 0,
        "no_length_truncation": int(policy.get("finish_reason_length", 0)) == 0,
    }
    if report["run"].get("provider") == "ollama-cloud":
        complete_responses = int(usage.get("complete_responses", 0))
        checks["complete_provider_telemetry"] = (
            expected_decisions > 0 and complete_responses == expected_decisions
        )
    if report["run"].get("llm_thinking_mode") == "disabled":
        checks["no_unexpected_thinking"] = int(usage.get("thinking_responses", 0)) == 0
    if require_open:
        checks["produced_open_action"] = open_actions > 0
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "valid_responses": valid,
        "invalid_responses": invalid,
        "decision_requests": decision_requests,
        "expected_decisions": expected_decisions,
        "validity_rate": round(validity_rate, 6),
        "average_actual_prompt_tokens": (
            round(average_actual_prompt_tokens, 2)
            if average_actual_prompt_tokens is not None
            else None
        ),
        "max_estimated_prompt_tokens": max_estimated,
        "open_actions": open_actions,
    }


def _run_batch(
    args: argparse.Namespace,
    *,
    decisions: int,
    new_call_budget: int,
    cache: Path,
    report: Path,
) -> None:
    command = _build_batch_command(
        args,
        decisions=decisions,
        new_call_budget=new_call_budget,
        cache=cache,
        report=report,
    )
    result = subprocess.run(command, cwd=ROOT, stdout=subprocess.DEVNULL, check=False)
    if result.returncode:
        raise SystemExit(f"LLM batch failed with exit code {result.returncode}; inspect {report}")


def _build_batch_command(
    args: argparse.Namespace,
    *,
    decisions: int,
    new_call_budget: int,
    cache: Path,
    report: Path,
) -> list[str]:
    return [
        sys.executable,
        str(COUNTERFACTUAL_SCRIPT),
        "--mode",
        "llm",
        "--provider",
        args.provider,
        "--execute-llm",
        "--window",
        "out-of-sample",
        "--db",
        args.db,
        "--decision-cadence",
        args.decision_cadence,
        "--batch-size",
        "4",
        "--max-decisions",
        str(decisions),
        "--max-provider-calls",
        str(new_call_budget),
        "--max-output-tokens",
        str(args.max_output_tokens),
        "--max-estimated-prompt-tokens",
        str(args.max_estimated_prompt_tokens),
        "--llm-prompt-mode",
        "compact",
        "--llm-thinking-mode",
        args.llm_thinking_mode,
        "--cache",
        str(cache),
        "--max-cache-mib",
        "50",
        "--output",
        str(report),
    ]


def _load_report(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _seed_stage2_cache(stage1: Path, stage2: Path) -> None:
    if not stage2.exists():
        shutil.copy2(stage1, stage2)
        return
    conn = sqlite3.connect(stage2)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_replay_cache (
                cache_key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("ATTACH DATABASE ? AS stage1", (str(stage1.resolve()),))
        conn.execute(
            """
            INSERT OR REPLACE INTO main.llm_replay_cache(cache_key, content, usage_json, created_at)
            SELECT cache_key, content, usage_json, created_at
            FROM stage1.llm_replay_cache
            """
        )
        conn.commit()
        conn.execute("DETACH DATABASE stage1")
    finally:
        conn.close()


def _write_manifest(path: Path, body: dict[str, object]) -> None:
    rendered = json.dumps(body, ensure_ascii=False, indent=2)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(rendered + "\n", encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
