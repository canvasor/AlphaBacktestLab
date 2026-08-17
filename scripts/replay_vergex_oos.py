#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.external_market import build_trade_market_requirements
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.strategy import Ai500StrategyConfig, NexusStrategyConfig
from alpha_backtest_lab.vergex.walkforward import account_config, make_policy


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Replay a frozen Vergex walk-forward OOS baseline and export trades."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--walkforward-report", required=True)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = _load_json(Path(args.walkforward_report))
    agent = str(report["run"]["agent"])
    profile = get_agent_profile(agent)
    source = VergexRequestSource(args.db, agent_name=agent, batch_size=args.batch_size)
    if report["run"]["database_metadata_sha256"] != source.database_identity()[
        "metadata_sha256"
    ]:
        raise SystemExit("walk-forward report database identity does not match --db")
    parameters = report["final_config"]["parameters"]
    if agent == "ai500":
        strategy_config = Ai500StrategyConfig(**parameters)
    elif agent == "Nexus":
        strategy_config = NexusStrategyConfig(**parameters)
    else:
        raise SystemExit(f"unsupported Vergex agent in walk-forward report: {agent}")
    start = str(report["split"]["oos_start"])
    end = str(report["split"]["oos_end"])
    result = run_vergex_counterfactual(
        source.iter_requests(start=start, end=end),
        profile=profile,
        policies={"baseline": make_policy(profile, strategy_config)},
        account_config=account_config(profile, strategy_config),
        allowed_system_prompt_sha256=tuple(report["versions"]),
        max_bars_per_series=args.max_bars_per_series,
    )
    account = result.accounts["baseline"]
    actual_metrics = account.metrics()
    expected_metrics = report["oos"]["scenarios"]["baseline"]
    metrics_match = actual_metrics == expected_metrics
    if not metrics_match:
        differences = {
            key: {"expected": expected_metrics.get(key), "actual": actual_metrics.get(key)}
            for key in sorted(set(expected_metrics) | set(actual_metrics))
            if expected_metrics.get(key) != actual_metrics.get(key)
        }
        raise SystemExit(
            "OOS replay metrics do not match frozen walk-forward report:\n"
            + json.dumps(differences, ensure_ascii=False, indent=2)
        )
    payload = {
        "schema_version": 1,
        "git_commit": _git_commit(),
        "walkforward_report": args.walkforward_report,
        "agent": agent,
        "versions": list(report["versions"]),
        "split": {"start": start, "end": end},
        "config": report["final_config"],
        "metrics_match": metrics_match,
        "result": result.to_dict(include_equity_curve=False),
        "external_market": build_trade_market_requirements(
            account.trades,
            timeframe=profile.decision_timeframe,
            start=_parse_time(start),
            end=_parse_time(end),
        ),
    }
    write_json_artifact(args.output, payload)
    print(
        json.dumps(
            {
                "output": args.output,
                "agent": agent,
                "metrics_match": metrics_match,
                "metrics": actual_metrics,
                "external_market": payload["external_market"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SystemExit("walk-forward JSON root must be an object")
    return value


def _parse_time(value: str):
    from datetime import datetime

    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


if __name__ == "__main__":
    raise SystemExit(main())
