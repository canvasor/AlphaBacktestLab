#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx import NofxRequestSource, build_market_dataset
from alpha_backtest_lab.nofx.backtest import ExecutionConfig, run_backtest
from alpha_backtest_lab.nofx.llm import (
    CapturedResponseProvider,
    OpenAICompatibleProvider,
    ReplayCache,
    replay_requests,
)
from alpha_backtest_lab.nofx.strategy import StrategyConfig


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Replay and backtest validated NOFX-style LLM decisions.")
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--provider", choices=("captured", "openai"), default="captured")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--max-requests", type=int, default=200, help="0 means all for captured provider only.")
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--api-base", default=os.getenv("LLM_API_BASE", ""))
    parser.add_argument("--api-key", default=os.getenv("LLM_API_KEY", ""))
    parser.add_argument("--model", default=os.getenv("LLM_MODEL", ""))
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--strategy-suffix-file")
    parser.add_argument("--cache", default="nofx_llm_replay_cache.sqlite")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--fee-bps", type=float, default=5.5)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.max_requests < 0:
        raise SystemExit("--max-requests cannot be negative")
    if args.provider == "openai" and not 1 <= args.max_requests <= 200:
        raise SystemExit("OpenAI replay requires --max-requests between 1 and 200")
    limit = args.max_requests or None
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    cache = None
    if args.provider == "captured":
        provider = CapturedResponseProvider()
    else:
        suffix = Path(args.strategy_suffix_file).read_text(encoding="utf-8") if args.strategy_suffix_file else ""
        cache = ReplayCache(args.cache)
        provider = OpenAICompatibleProvider(
            api_base=args.api_base,
            api_key=args.api_key,
            model=args.model,
            timeout_seconds=args.timeout,
            strategy_suffix=suffix,
            cache=cache,
            delay_seconds=args.delay,
        )
    try:
        replay = replay_requests(
            source.iter_requests(
                start=args.start,
                end=args.end,
                limit=limit,
                include_system_prompt=args.provider == "openai",
                include_response=args.provider == "captured",
            ),
            provider,
        )
    finally:
        if cache:
            cache.close()

    dataset = build_market_dataset(source.iter_requests(start=args.start, end=args.end, limit=limit))
    execution = ExecutionConfig(
        initial_equity=args.initial_equity,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
    )
    strategy = StrategyConfig()
    backtest = run_backtest(
        dataset,
        replay.entry_signals,
        strategy_config=strategy,
        execution_config=execution,
        start=dataset.stats.first_request_at,
    )
    report = {
        "run": {
            "engine": "nofx_llm_signal_replay_v1",
            "provider": provider.name,
            "db": str(Path(args.db)),
            "filters": {"start": args.start, "end": args.end, "max_requests": args.max_requests},
            "execution_config": asdict(execution),
            "safety": "real provider capped at 200 requests; response cache enabled; source DB read-only",
            "scope": "stateless signal replay; entries use validated model output; exits use stop/target/time limit",
        },
        "data": {
            "coverage": source.coverage(),
            "requests_parsed": dataset.stats.requests_parsed,
            "parse_errors": dataset.stats.parse_errors,
            "unique_candles": dataset.stats.unique_candles,
        },
        "llm": replay.stats,
        "validation_errors": list(replay.errors),
        "backtest": backtest.to_dict(),
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    return 0 if not replay.errors and dataset.stats.parse_errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
