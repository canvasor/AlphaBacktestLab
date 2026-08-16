#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Iterable, Iterator, TypeVar

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.strategy import VergexCodePolicy

T = TypeVar("T")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a version-frozen Vergex counterfactual backtest.")
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--agent", required=True, choices=["ai500", "Nexus"])
    parser.add_argument("--mode", default="code", choices=["code"])
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--max-decisions", type=int)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--system-prompt-sha256")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--fee-bps", type=float, default=5.5)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--risk-fraction", type=float, default=0.005)
    parser.add_argument("--max-account-leverage", type=float, default=2.0)
    parser.add_argument("--execution-delay-bars", type=int, default=0)
    parser.add_argument("--include-equity-curve", action="store_true")
    parser.add_argument("--output", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    profile = get_agent_profile(args.agent)
    version = args.system_prompt_sha256 or str(profile.metadata["primary_system_prompt_sha256"])
    account_config = PortfolioConfig(
        initial_equity=args.initial_equity,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        risk_fraction=args.risk_fraction,
        max_account_leverage=args.max_account_leverage,
        max_position_leverage=profile.max_position_leverage,
        execution_timeframe=profile.decision_timeframe,
        execution_delay_bars=args.execution_delay_bars,
        max_position_data_gap_minutes=60 if args.agent == "ai500" else 30,
    )
    source = VergexRequestSource(args.db, agent_name=args.agent, batch_size=args.batch_size)
    policy = VergexCodePolicy(profile)
    requests = _with_progress(
        source.iter_requests(start=args.start, end=args.end, limit=args.max_requests),
        every=args.progress_every,
    )
    result = run_vergex_counterfactual(
        requests,
        profile=profile,
        policies={"code": policy},
        account_config=account_config,
        system_prompt_sha256=version,
        max_bars_per_series=args.max_bars_per_series,
        max_decisions=args.max_decisions,
    )
    payload = {
        "schema_version": 1,
        "git_commit": _git_commit(),
        "source": {
            "db": args.db,
            "coverage": source.coverage(),
            "start": args.start,
            "end": args.end,
            "max_requests": args.max_requests,
            "batch_size": args.batch_size,
        },
        "profile": asdict(profile),
        "account_config": asdict(account_config),
        "strategy_config": policy.config(),
        "config_sha256": _config_hash(
            profile.agent_name, version, account_config, policy.config()
        ),
        "result": result.to_dict(args.include_equity_curve),
    }
    write_json_artifact(args.output, payload)
    print(
        json.dumps(
            {
                "output": args.output,
                "agent": args.agent,
                "version": version,
                "data": result.data_stats,
                "metrics": result.accounts["code"].metrics(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _config_hash(
    agent: str,
    version: str,
    account: PortfolioConfig,
    strategy_config: dict[str, object],
) -> str:
    canonical = json.dumps(
        {
            "agent": agent,
            "version": version,
            "account": asdict(account),
            "strategy": strategy_config,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _with_progress(requests: Iterable[T], *, every: int) -> Iterator[T]:
    if every < 0:
        raise ValueError("progress-every must not be negative")
    for count, request in enumerate(requests, start=1):
        if every and count % every == 0:
            print(f"processed {count} captured requests", file=sys.stderr, flush=True)
        yield request


def _git_commit() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
