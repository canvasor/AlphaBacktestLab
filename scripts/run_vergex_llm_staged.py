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

BACKTEST_SCRIPT = ROOT / "scripts" / "run_vergex_llm_backtest.py"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run gated Vergex LLM batches: 10 schema decisions, then 30 additional."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument(
        "--agent",
        required=True,
        choices=("ai500", "Nexus", "hugeincrease", "highoi", "static"),
    )
    parser.add_argument("--walkforward-report", required=True)
    parser.add_argument("--external-audit")
    parser.add_argument("--output-dir", default="reports/vergex_llm_stages")
    parser.add_argument("--cache-dir", default="/tmp/vergex_llm_stages")
    parser.add_argument(
        "--research-development-only",
        action="store_true",
        help="Run both stages before the frozen OOS boundary and keep results research-only.",
    )
    parser.add_argument("--stage1-decisions", type=int, default=10)
    parser.add_argument("--stage2-additional-decisions", type=int, default=30)
    parser.add_argument("--max-output-tokens", type=int, default=1024)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--llm-thinking-mode", choices=("disabled", "enabled"), default="disabled")
    parser.add_argument(
        "--llm-strategy-version",
        choices=("vergex-llm-strategy-v1", "vergex-llm-strategy-v2"),
        default="vergex-llm-strategy-v1",
    )
    parser.add_argument("--execute-llm", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.execute_llm:
        raise SystemExit("real LLM calls require explicit --execute-llm")
    if args.stage1_decisions < 1 or args.stage2_additional_decisions < 1:
        raise SystemExit("stage decision counts must be positive")
    total = args.stage1_decisions + args.stage2_additional_decisions
    output_dir = Path(args.output_dir) / args.agent.lower()
    cache_dir = Path(args.cache_dir) / args.agent.lower()
    output_dir.mkdir(parents=True, exist_ok=True)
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
        "schema_version": 1,
        "agent": args.agent,
        "model": first["run"]["model"],
        "stage1": {
            "report": str(stage1_report),
            "cache": str(stage1_cache),
            "gate": stage1_gate,
        },
        "stage2": None,
        "expansion_gate": {"passed": False, "action": "stop_after_stage1"},
        "deployment_gate": {
            "passed": False,
            "action": "remain_in_research_mode",
        },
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
        decisions=total,
        new_call_budget=args.stage2_additional_decisions,
        cache=stage2_cache,
        report=stage2_report,
    )
    second = _load_report(stage2_report)
    stage2_gate = evaluate_report(second, require_open=True)
    selection = second["selection"]
    manifest["stage2"] = {
        "report": str(stage2_report),
        "cache": str(stage2_cache),
        "gate": stage2_gate,
        "total_decisions": total,
        "additional_call_budget": args.stage2_additional_decisions,
        "selection": selection,
    }
    manifest["expansion_gate"] = {
        "passed": stage2_gate["passed"],
        "action": (
            "eligible_for_larger_llm_research"
            if stage2_gate["passed"]
            else "stop_after_stage2"
        ),
    }
    manifest["deployment_gate"] = {
        "passed": bool(selection["deployment_allowed"]),
        "action": selection["action"],
    }
    _write_manifest(output_dir / "manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def evaluate_report(report: dict[str, object], *, require_open: bool) -> dict[str, object]:
    policy = report["policies"]["llm"]
    valid = int(policy.get("valid_responses", 0))
    invalid = int(policy.get("invalid_responses", 0))
    evaluated = valid + invalid
    expected = int(report["run"].get("max_decisions") or 0)
    decision_requests = int(policy.get("decision_requests", 0))
    provider_eligible = int(
        policy.get("provider_eligible_decisions", decision_requests)
    )
    validity = valid / provider_eligible if provider_eligible else 0.0
    usage = policy.get("usage", {})
    prompt_tokens = int(usage.get("prompt_tokens", 0))
    completion_tokens = int(usage.get("completion_tokens", 0))
    complete_responses = int(usage.get("complete_responses", 0))
    average_prompt_tokens = prompt_tokens / complete_responses if complete_responses else None
    maximum_estimated = int(policy.get("max_estimated_prompt_tokens", 0))
    token_limit = int(report["run"]["max_estimated_prompt_tokens"])
    actions = policy.get("actions", {})
    opens = int(actions.get("open_long", 0)) + int(actions.get("open_short", 0))
    account = report.get("accounts", {}).get("llm", {})
    metrics = account.get("metrics", {}) if isinstance(account, dict) else {}
    trade_count = int(metrics.get("trade_count", 0)) if isinstance(metrics, dict) else 0
    checks = {
        "deepseek_model": bool(report["run"]["model_identity_gate"]["passed"]),
        "completed_decisions": (
            expected > 0
            and decision_requests == expected
            and evaluated == provider_eligible
        ),
        "validity_rate": validity >= 0.98,
        "no_recorded_errors": not policy.get("errors"),
        "complete_finish_reasons": (
            int(policy.get("finish_reason_stop", 0))
            + int(policy.get("finish_reason_length", 0))
            == provider_eligible
        ),
        "no_length_truncation": int(policy.get("finish_reason_length", 0)) == 0,
        "estimated_prompt_tokens": 0 < maximum_estimated <= token_limit,
        "actual_average_prompt_tokens": (
            average_prompt_tokens is not None
            and 0 < average_prompt_tokens <= token_limit
        ),
        "positive_completion_tokens": completion_tokens > 0,
        "complete_provider_telemetry": complete_responses == provider_eligible,
        "provider_budget_respected": int(policy.get("provider_calls", 0))
        <= int(report["run"]["max_provider_calls"]),
    }
    if report["run"].get("llm_thinking_mode") == "disabled":
        checks["no_unexpected_thinking"] = int(usage.get("thinking_responses", 0)) == 0
    if require_open:
        checks["produced_open_action"] = opens > 0
        checks["executed_trade"] = trade_count > 0
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "valid_responses": valid,
        "invalid_responses": invalid,
        "decision_requests": decision_requests,
        "provider_eligible_decisions": provider_eligible,
        "warmup_skips": int(policy.get("warmup_skips", 0)),
        "expected_decisions": expected,
        "validity_rate": round(validity, 6),
        "average_actual_prompt_tokens": (
            round(average_prompt_tokens, 2) if average_prompt_tokens is not None else None
        ),
        "max_estimated_prompt_tokens": maximum_estimated,
        "open_actions": opens,
        "trade_count": trade_count,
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
    command = [
        sys.executable,
        str(BACKTEST_SCRIPT),
        "--db",
        args.db,
        "--agent",
        args.agent,
        "--walkforward-report",
        args.walkforward_report,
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
        "--llm-thinking-mode",
        args.llm_thinking_mode,
        "--llm-strategy-version",
        args.llm_strategy_version,
        "--cache",
        str(cache),
        "--max-cache-mib",
        "50",
        "--execute-llm",
        "--output",
        str(report),
    ]
    if args.external_audit:
        command.extend(["--external-audit", args.external_audit])
    if args.research_development_only:
        command.append("--research-development-only")
    return command


def _seed_stage2_cache(stage1: Path, stage2: Path) -> None:
    if not stage2.exists():
        shutil.copy2(stage1, stage2)
        return
    connection = sqlite3.connect(stage2)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_replay_cache (
                cache_key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute("ATTACH DATABASE ? AS stage1", (str(stage1.resolve()),))
        connection.execute(
            """
            INSERT OR REPLACE INTO main.llm_replay_cache(cache_key, content, usage_json, created_at)
            SELECT cache_key, content, usage_json, created_at FROM stage1.llm_replay_cache
            """
        )
        connection.commit()
        connection.execute("DETACH DATABASE stage1")
    finally:
        connection.close()


def _load_report(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(path: Path, body: dict[str, object]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
