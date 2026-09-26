#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Iterable, Iterator, TypeVar


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.frozen import (
    FrozenReportError,
    load_frozen_walkforward_report,
)
from alpha_backtest_lab.vergex.gates import (
    MARKET_DATA_POLICY,
    evaluate_candidate_gate,
    single_candidate_selection,
)
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.price_quality import LEGACY, PRICE_QUALITY_V1
from alpha_backtest_lab.vergex.postfreeze import (
    add_postfreeze_arguments, resolve_postfreeze, validate_llm_candidate, postfreeze_data_gate,
)
from alpha_backtest_lab.vergex.strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
)
from alpha_backtest_lab.vergex.walkforward import account_config, make_policy


T = TypeVar("T")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a Vergex code-only backtest on a frozen walk-forward OOS window."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument(
        "--agent",
        required=True,
        choices=("ai500", "Nexus", "hugeincrease", "highoi", "static"),
    )
    parser.add_argument("--walkforward-report", required=True)
    add_postfreeze_arguments(parser)
    parser.add_argument(
        "--research-development-only",
        action="store_true",
        help="Replay only development_start through development_end and remain research-only.",
    )
    parser.add_argument("--price-quality-policy", choices=(LEGACY, PRICE_QUALITY_V1), default=LEGACY)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-decisions", type=int)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--include-equity-curve", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    source = VergexRequestSource(args.db, agent_name=args.agent, batch_size=args.batch_size)
    try:
        frozen = load_frozen_walkforward_report(
            args.walkforward_report, source=source, agent=args.agent
        )
    except FrozenReportError as exc:
        raise SystemExit(str(exc)) from exc
    profile = get_agent_profile(args.agent)
    strategy = _strategy_config(args.agent, frozen["final_config"]["parameters"])
    portfolio = account_config(profile, strategy)
    window = resolve_postfreeze(args, frozen) or _resolve_window(
        frozen, research_development_only=args.research_development_only
    )
    if args.price_quality_policy != LEGACY and (window["kind"] != "post_freeze_research" or args.agent not in {"ai500", "hugeincrease"}):
        raise SystemExit("price-quality-v1 requires focused post-freeze research")
    replay_versions = window.get("versions", frozen["versions"])
    expected_requests = (
        int(source.range_coverage(start=window["start"], end=window["end"])["request_count"])
        if window["kind"] == "post_freeze_research" else None
    )
    if args.preflight:
        print(
            json.dumps(
                {
                    "mode": "code",
                    "price_quality_policy": args.price_quality_policy,
                    "agent": args.agent,
                    "walkforward_report": args.walkforward_report,
                    "window": window,
                    "oos_start": frozen["split"]["oos_start"],
                    "oos_end": frozen["split"]["oos_end"],
                    "versions": frozen["versions"],
                    "max_decisions": args.max_decisions,
                    "prompt_data_gate": frozen["data_gate"],
                    "database_validation": frozen["_database_validation"],
                    "market_data_policy": dict(MARKET_DATA_POLICY),
                    "source_db_mode": "read-only/query-only; keyset body batches <= 8",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    policy = make_policy(profile, strategy)
    requests = _with_progress(
        source.iter_requests(
            start=window["start"],
            end=window["end"],
        ),
        every=args.progress_every,
    )
    result = run_vergex_counterfactual(
        requests,
        profile=profile,
        policies={"code": policy},
        account_config=portfolio,
        allowed_system_prompt_sha256=tuple(replay_versions),
        max_bars_per_series=args.max_bars_per_series,
        max_decisions=args.max_decisions,
        price_quality_policy=args.price_quality_policy,
    )
    body = result.to_dict(args.include_equity_curve)
    prompt_data_gate = _prompt_data_gate_for_window(
        body["data"],
        frozen_versions=tuple(replay_versions),
        frozen_gate=frozen["data_gate"],
        deployment_eligible=bool(window["deployment_eligible"]),
    )
    if expected_requests is not None:
        prompt_data_gate = postfreeze_data_gate(
            prompt_data_gate, body["data"], versions=replay_versions,
            expected_requests=expected_requests, policies=body["policies"],
        )
    gate = evaluate_candidate_gate(
        candidate="code",
        account=body["accounts"]["code"],
        policy=body["policies"]["code"],
        prompt_data_gate=prompt_data_gate,
    )
    if not window["deployment_eligible"]:
        gate = _force_research_only_gate(gate)
    report = {
        "schema_version": 1,
        "run": {
            "engine": "vergex_code_counterfactual_v1",
            "price_quality_policy": args.price_quality_policy,
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "agent": args.agent,
            "mode": "code",
            "window": window,
            "max_decisions": args.max_decisions,
            "source_db_mode": "read-only/query-only; keyset body batches <= 8",
            "walkforward_report": args.walkforward_report,
            "database_metadata_sha256": frozen["run"]["database_metadata_sha256"],
            "observed_database_metadata_sha256": frozen["_database_validation"][
                "observed_database_metadata_sha256"
            ],
            "database_validation": frozen["_database_validation"],
            "oos_start": frozen["split"]["oos_start"],
            "oos_end": frozen["split"]["oos_end"],
            "versions": frozen["versions"],
            "frozen_strategy": frozen["final_config"],
            "account_config": asdict(portfolio),
        },
        **body,
        "selection": single_candidate_selection("code", gate),
    }
    write_json_artifact(args.output, report)
    print(
        json.dumps(
            {
                "output": args.output,
                "agent": args.agent,
                "mode": "code",
                "max_decisions": args.max_decisions,
                "metrics": body["accounts"]["code"]["metrics"],
                "gate": gate,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _strategy_config(agent: str, parameters: dict[str, object]):
    if agent == "ai500":
        return Ai500StrategyConfig(**parameters)
    if agent == "Nexus":
        return NexusStrategyConfig(**parameters)
    if agent == "hugeincrease":
        return HugeIncreaseStrategyConfig(**parameters)
    if agent == "highoi":
        return HighOiStrategyConfig(**parameters)
    if agent == "static":
        return StaticRangeStrategyConfig(**parameters)
    raise ValueError(f"unsupported Vergex agent: {agent}")


def _resolve_window(
    frozen: dict[str, object], *, research_development_only: bool
) -> dict[str, object]:
    split = frozen["split"]
    if research_development_only:
        start = split.get("development_start")
        end = split.get("development_end")
        if not isinstance(start, str) or not start:
            raise SystemExit("walk-forward report has no development_start for research")
        if not isinstance(end, str) or not end:
            raise SystemExit(
                "walk-forward report has no development_end for isolated research"
            )
        return {
            "kind": "development_research",
            "start": start,
            "end": end,
            "deployment_eligible": False,
        }
    return {
        "kind": "frozen_oos",
        "start": str(split["oos_start"]),
        "end": str(split["oos_end"]),
        "deployment_eligible": True,
    }


def _prompt_data_gate_for_window(
    data: dict[str, object],
    *,
    frozen_versions: tuple[str, ...],
    frozen_gate: dict[str, object],
    deployment_eligible: bool,
) -> dict[str, object]:
    if deployment_eligible:
        return frozen_gate
    records = data.get("versions", {})
    seen = sum(
        int(records.get(version, {}).get("requests_seen", 0))
        for version in frozen_versions
    )
    accepted = sum(
        int(records.get(version, {}).get("requests_accepted", 0))
        for version in frozen_versions
    )
    ratio = accepted / seen if seen else 0.0
    checks = {"requests_present": seen > 0, "parse_ratio": ratio >= 0.98}
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "accepted_requests": accepted,
        "selected_version_requests": seen,
        "parse_ratio": ratio,
        "minimum_parse_ratio": 0.98,
    }


def _force_research_only_gate(gate: dict[str, object]) -> dict[str, object]:
    checks = {**gate["checks"], "frozen_oos_window": False}
    return {
        **gate,
        "passed": False,
        "checks": checks,
        "research_only": True,
        "diagnostic_checks_without_window_passed": all(gate["checks"].values()),
    }


def _validate_args(args: argparse.Namespace) -> None:
    if not 1 <= args.batch_size <= 8:
        raise SystemExit("--batch-size must be between 1 and 8")
    if args.max_decisions is not None and args.max_decisions < 1:
        raise SystemExit("--max-decisions must be positive")
    if args.max_bars_per_series < 1:
        raise SystemExit("--max-bars-per-series must be positive")
    if args.progress_every < 0:
        raise SystemExit("--progress-every cannot be negative")
    if not args.preflight and not args.output:
        raise SystemExit("--output is required unless --preflight is used")


def _with_progress(items: Iterable[T], *, every: int) -> Iterator[T]:
    for index, item in enumerate(items, 1):
        if every > 0 and index % every == 0:
            print(f"processed {index} bounded request bodies", file=sys.stderr, flush=True)
        yield item


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


def _git_dirty() -> bool:
    result = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    return bool(result.stdout.strip())


if __name__ == "__main__":
    raise SystemExit(main())
