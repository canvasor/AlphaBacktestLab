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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit captured NOFX prompts without scanning unrelated database rows.")
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--start", help="Inclusive ISO-8601 capture timestamp.")
    parser.add_argument("--end", help="Exclusive ISO-8601 capture timestamp.")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--output", help="Optional JSON report path.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    dataset = build_market_dataset(
        source.iter_requests(start=args.start, end=args.end, limit=args.max_requests)
    )
    stats = _json_ready(asdict(dataset.stats))
    report = {
        "source": {
            "db": str(Path(args.db)),
            "platform": source.platform_name,
            "agent": source.agent_name,
            "coverage": source.coverage(),
            "read_policy": "read-only, indexed metadata batches, prompt batch <= 128",
        },
        "filters": {"start": args.start, "end": args.end, "max_requests": args.max_requests},
        "dataset": {
            "stats": stats,
            "symbols": list(dataset.symbols),
            "series": {
                f"{symbol}/{timeframe}": len(candles)
                for (symbol, timeframe), candles in sorted(dataset.candles.items())
            },
        },
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    return 0 if dataset.stats.parse_errors == 0 else 2


def _json_ready(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    return value


if __name__ == "__main__":
    raise SystemExit(main())
