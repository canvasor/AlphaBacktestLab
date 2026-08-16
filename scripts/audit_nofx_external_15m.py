#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx.external_market import (
    HYPERLIQUID_COIN_BY_SYMBOL,
    NOFX_CANDIDATE_SYMBOLS,
    ExternalPriceAudit,
    HyperliquidCandleClient,
    PriceAuditThresholds,
    floor_15m,
)
from alpha_backtest_lab.nofx.parser import NofxPromptError, parse_nofx_prompt
from alpha_backtest_lab.nofx.source import NofxRequestSource
from alpha_backtest_lab.nofx.timeline import RollingMarketState


DEFAULT_SYMBOLS = ",".join(NOFX_CANDIDATE_SYMBOLS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Stream NOFX prompt candles and compare them with bounded Hyperliquid 15m data."
        )
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument(
        "--window",
        choices=("full", "in-sample", "out-of-sample"),
        default="out-of-sample",
    )
    parser.add_argument("--split", type=float, default=0.7)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--symbols", default=DEFAULT_SYMBOLS)
    parser.add_argument("--timeout-seconds", type=float, default=20.0)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--max-network-calls", type=int, default=6)
    parser.add_argument("--delay-seconds", type=float, default=0.2)
    parser.add_argument("--minimum-matched-candles", type=int, default=100)
    parser.add_argument("--minimum-internal-match-ratio", type=float, default=0.98)
    parser.add_argument("--minimum-external-match-ratio", type=float, default=0.98)
    parser.add_argument("--minimum-prompt-parse-ratio", type=float, default=0.98)
    parser.add_argument("--maximum-close-p95-bps", type=float, default=50.0)
    parser.add_argument("--maximum-close-bps", type=float, default=200.0)
    parser.add_argument("--output")
    parser.add_argument(
        "--execute-network",
        action="store_true",
        help="Required acknowledgement for the bounded public market-data calls.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not 0.0 < args.split < 1.0:
        raise SystemExit("--split must be between 0 and 1")
    try:
        thresholds = PriceAuditThresholds(
            minimum_matched_candles=args.minimum_matched_candles,
            minimum_internal_match_ratio=args.minimum_internal_match_ratio,
            minimum_external_match_ratio=args.minimum_external_match_ratio,
            minimum_prompt_parse_ratio=args.minimum_prompt_parse_ratio,
            maximum_close_p95_bps=args.maximum_close_p95_bps,
            maximum_close_bps=args.maximum_close_bps,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    coverage = source.coverage()
    first_raw = coverage.get("first_created_at")
    last_raw = coverage.get("last_created_at")
    split_raw = source.timestamp_at_fraction(args.split)
    if not first_raw or not last_raw or not split_raw:
        raise SystemExit("NOFX source contains no requests")
    first = _parse_datetime(str(first_raw))
    last = _parse_datetime(str(last_raw))
    split_at = _parse_datetime(split_raw)
    if args.window == "out-of-sample":
        iterator_start, iterator_end = split_raw, None
        audit_start, audit_end = floor_15m(split_at), last
    elif args.window == "in-sample":
        iterator_start, iterator_end = None, split_raw
        audit_start, audit_end = floor_15m(first), split_at
    else:
        iterator_start, iterator_end = None, None
        audit_start, audit_end = floor_15m(first), last

    selected = sorted(
        {part.strip().upper() for part in args.symbols.split(",") if part.strip()}
    )
    supported = [symbol for symbol in selected if symbol in HYPERLIQUID_COIN_BY_SYMBOL]
    unsupported = [symbol for symbol in selected if symbol not in HYPERLIQUID_COIN_BY_SYMBOL]
    if not supported:
        raise SystemExit("no selected symbol has an exact Hyperliquid mapping")
    plan = {
        "window": args.window,
        "request_split_at": split_raw,
        "candle_start": audit_start.isoformat(),
        "candle_end": audit_end.isoformat(),
        "supported_symbols": supported,
        "unsupported_symbols": unsupported,
        "planned_provider_calls": len(supported),
        "max_network_calls": args.max_network_calls,
    }
    if not args.execute_network:
        print(json.dumps({"network_execution_required": True, "plan": plan}, indent=2))
        return 4

    client = HyperliquidCandleClient(
        timeout_seconds=args.timeout_seconds,
        max_retries=args.max_retries,
        max_network_calls=args.max_network_calls,
        delay_seconds=args.delay_seconds,
    )
    external = {
        symbol: client.fetch_15m(symbol, start=audit_start, end=audit_end)
        for symbol in supported
    }
    audit = ExternalPriceAudit(
        external,
        start=audit_start,
        end=audit_end,
        thresholds=thresholds,
    )
    market = RollingMarketState(max_bars_per_series=512)
    counters = {"requests_seen": 0, "requests_parsed": 0, "parse_errors": 0}
    for request in source.iter_requests(start=iterator_start, end=iterator_end):
        counters["requests_seen"] += 1
        try:
            snapshot = parse_nofx_prompt(request)
        except NofxPromptError:
            counters["parse_errors"] += 1
            continue
        counters["requests_parsed"] += 1
        update = market.observe(snapshot, request.created_at)
        for candle in update.completed_bars:
            audit.consume(candle)

    report = audit.report(
        unsupported_symbols=unsupported,
        requests_seen=counters["requests_seen"],
        requests_parsed=counters["requests_parsed"],
    )
    report["run"] = {
        **plan,
        "network_calls": client.network_calls,
        "database_access": "read-only keyset batches",
        "batch_size": args.batch_size,
    }
    report["prompt_stream"] = {
        **counters,
        "duplicate_candles_ignored": market.duplicate_candles,
        "conflicting_candles_ignored": market.conflicting_candles,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(rendered + "\n", encoding="utf-8")
        temporary.replace(output)
    return 0 if report["gate"]["passed"] else 2


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


if __name__ == "__main__":
    raise SystemExit(main())
