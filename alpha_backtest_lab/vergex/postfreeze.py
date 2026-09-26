"""Finite research windows with separate prompt and frozen candidate contracts."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def add_postfreeze_arguments(parser):
    parser.add_argument("--post-freeze-start")
    parser.add_argument("--post-freeze-end", help="Exclusive end of finite replay.")
    parser.add_argument("--post-freeze-manifest")


def _utc(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise SystemExit("post-freeze timestamps require ISO format and timezone") from exc


def resolve_postfreeze(args, frozen):
    values = (args.post_freeze_start, args.post_freeze_end, args.post_freeze_manifest)
    if not any(values):
        return None
    if not all(values):
        raise SystemExit("post-freeze requires explicit start, end, and manifest")
    if any(getattr(args, flag, False) for flag in ("research_development_only", "research_full_history")):
        raise SystemExit("post-freeze cannot be combined with historical research windows")
    path = Path(args.post_freeze_manifest)
    raw = path.read_bytes()
    manifest = json.loads(raw)
    if manifest.get("schema_version") != 1 or manifest.get("research_only") is not True:
        raise SystemExit("invalid research-only post-freeze manifest")
    record = manifest.get("agents", {}).get(args.agent)
    if not isinstance(record, dict):
        raise SystemExit("agent is outside post-freeze research scope")
    report_sha = hashlib.sha256(Path(args.walkforward_report).read_bytes()).hexdigest()
    if record.get("walkforward_sha256") != report_sha:
        raise SystemExit("post-freeze frozen report digest mismatch")
    start, end = _utc(values[0]), _utc(values[1])
    if start < max(_utc(record["frozen_at"]), _utc(frozen["split"]["oos_end"])) or end <= start:
        raise SystemExit("post-freeze window must begin after freeze and have a later end")
    versions = record.get("versions")
    if not isinstance(versions, list) or not versions or any(
        not isinstance(v, str) or len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
        for v in versions
    ):
        raise SystemExit("invalid explicit post-freeze prompt allowlist")
    if not args.output or Path(args.output).exists():
        raise SystemExit("post-freeze requires a new, non-existing output path")
    protected = [args.db, args.walkforward_report, args.post_freeze_manifest]
    if record.get("candidate_report"):
        protected.append(record["candidate_report"])
    if getattr(args, "comparison_code_report", None):
        protected.append(args.comparison_code_report)
    destinations = {
        name: Path(value).resolve()
        for name in ("output", "cache", "comparison_output")
        if (value := getattr(args, name, None))
    }
    if len(set(destinations.values())) != len(destinations):
        raise SystemExit("post-freeze output, cache, and comparison must use distinct paths")
    protected_paths = {Path(value).resolve() for value in protected}
    if any(path in protected_paths for path in destinations.values()):
        raise SystemExit("post-freeze artifacts cannot overwrite an input")
    return {
        "kind": "post_freeze_research", "start": start.isoformat(), "end": end.isoformat(),
        "deployment_eligible": False, "end_exclusive": True,
        "manifest": str(path), "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "frozen_at": record["frozen_at"], "versions": versions, "contract": record,
    }


def frozen_llm_run(window):
    record = window["contract"]
    raw = Path(record["candidate_report"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["candidate_sha256"]:
        raise SystemExit("frozen LLM candidate digest mismatch")
    return json.loads(raw)["run"]


def validate_llm_candidate(args, window, *, account, strategy, policy, model):
    from dataclasses import asdict
    if args.agent != "ai500" or model != "deepseek-v4-flash:cloud":
        raise SystemExit("post-freeze LLM is restricted to AI500 / deepseek-v4-flash:cloud")
    run = frozen_llm_run(window)
    checks = (
        run["agent"] == args.agent, run["model"] == model,
        run["account_config"] == asdict(account),
        run["frozen_strategy"]["parameters"] == asdict(strategy),
        run["llm_config"] == policy.config(),
        run["max_estimated_prompt_tokens"] == args.max_estimated_prompt_tokens,
        run["max_output_tokens"] == args.max_output_tokens,
        run["llm_thinking_mode"] == args.llm_thinking_mode,
        args.recent_decision_bars == 6,
    )
    if not all(checks):
        raise SystemExit("post-freeze LLM runtime differs from frozen candidate")


def postfreeze_data_gate(gate, data, *, versions, expected_requests, policies):
    """Require full source consumption, known versions, and no provider-budget gaps."""
    unknown = {
        version: int(record.get("requests_seen", 0))
        for version, record in data.get("versions", {}).items()
        if version not in versions and int(record.get("requests_seen", 0)) > 0
    }
    seen = int(data.get("requests_seen", 0))
    exhausted = data.get("source_exhausted") is True
    checks = {
        **gate["checks"],
        "known_prompt_versions": not unknown,
        "complete_request_window": exhausted and seen == expected_requests,
        "provider_budget_not_exhausted": not any(
            stats.get("provider_budget_exhausted", 0) for stats in policies.values()
        ),
    }
    return {
        **gate, "passed": all(checks.values()), "checks": checks,
        "coverage": {
            "expected_requests": expected_requests, "requests_seen": seen,
            "source_exhausted": exhausted, "unknown_version_requests": unknown,
            "basis": "indexed captured request count before replay; not a content identity proof",
        },
    }
