#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx import NofxRequestSource, build_market_dataset
from alpha_backtest_lab.nofx.backtest import ExecutionConfig, run_backtest
from alpha_backtest_lab.nofx.strategy import NofxTrendStrategy, StrategyConfig


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the mechanical NOFX multi-timeframe strategy backtest.")
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--start", help="Inclusive ISO-8601 capture timestamp.")
    parser.add_argument("--end", help="Exclusive ISO-8601 capture timestamp.")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--fee-bps", type=float, default=5.5)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--volume-ratio", type=float, default=1.05)
    parser.add_argument("--atr-stop-multiple", type=float, default=1.2)
    parser.add_argument("--reward-risk", type=float, default=3.2)
    parser.add_argument("--minimum-supporting-signals", type=int, choices=(2, 3), default=2)
    parser.add_argument("--max-trades-per-day", type=int, choices=(1, 2), default=2)
    parser.add_argument("--split", type=float, default=0.7, help="Chronological in/out-of-sample split.")
    parser.add_argument("--output", help="Optional JSON report path.")
    parser.add_argument("--include-equity-curve", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not 0.5 <= args.split <= 0.9:
        raise SystemExit("--split must be between 0.5 and 0.9")
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    dataset = build_market_dataset(
        source.iter_requests(start=args.start, end=args.end, limit=args.max_requests)
    )
    strategy_config = StrategyConfig(
        volume_ratio=args.volume_ratio,
        atr_stop_multiple=args.atr_stop_multiple,
        reward_risk=args.reward_risk,
        minimum_supporting_signals=args.minimum_supporting_signals,
        max_trades_per_day=args.max_trades_per_day,
    )
    execution_config = ExecutionConfig(
        initial_equity=args.initial_equity,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
    )
    strategy = NofxTrendStrategy(strategy_config)
    signals = strategy.generate_signals(dataset)
    analysis_start = dataset.stats.first_request_at
    timestamps = sorted(
        {
            candle.timestamp
            for symbol in dataset.symbols
            for candle in dataset.series(symbol)
            if analysis_start is None or candle.timestamp >= analysis_start
        }
    )
    split_at = timestamps[min(len(timestamps) - 1, int(len(timestamps) * args.split))] if timestamps else None
    full = run_backtest(
        dataset,
        signals,
        strategy_config=strategy_config,
        execution_config=execution_config,
        start=analysis_start,
    )
    in_sample = run_backtest(
        dataset,
        signals,
        strategy_config=strategy_config,
        execution_config=execution_config,
        start=analysis_start,
        end=split_at,
    )
    out_of_sample = run_backtest(
        dataset,
        signals,
        strategy_config=strategy_config,
        execution_config=execution_config,
        start=split_at,
    )
    report = {
        "run": {
            "engine": "nofx_code_v1",
            "db": str(Path(args.db)),
            "filters": {"start": args.start, "end": args.end, "max_requests": args.max_requests},
            "split_ratio": args.split,
            "split_at": split_at.isoformat() if split_at else None,
            "strategy_config": strategy_config.to_dict(),
            "execution_config": asdict(execution_config),
            "lookahead_policy": "completed candles only; decision at first capture; execution at next open",
        },
        "data": {
            "coverage": source.coverage(),
            "requests_seen": dataset.stats.requests_seen,
            "requests_parsed": dataset.stats.requests_parsed,
            "parse_errors": dataset.stats.parse_errors,
            "unique_candles": dataset.stats.unique_candles,
            "conflicting_candles": dataset.stats.conflicting_candles,
            "symbols": list(dataset.symbols),
            "signal_count": len(signals),
        },
        "in_sample": in_sample.to_dict(args.include_equity_curve),
        "out_of_sample": out_of_sample.to_dict(args.include_equity_curve),
        "full": full.to_dict(args.include_equity_curve),
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    return 0 if dataset.stats.parse_errors == 0 and timestamps else 2


if __name__ == "__main__":
    raise SystemExit(main())
