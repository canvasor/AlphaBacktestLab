#!/usr/bin/env python3
"""Attribute saved replay results without database reads or provider calls."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import REPORT_MAX_BYTES, write_json_artifact


def summarize(trades):
    return {
        "trade_legs": len(trades),
        "positions": len({t["position_id"] for t in trades}),
        "net_pnl": math.fsum(t["net_pnl"] for t in trades),
        "gross_pnl_after_slippage": math.fsum(t["gross_pnl"] for t in trades),
        "fees": math.fsum(t["entry_fee"] + t["exit_fee"] for t in trades),
        "slippage": math.fsum(t["slippage_cost"] for t in trades),
    }


def grouped(trades, key):
    groups = defaultdict(list)
    for trade in trades:
        groups[str(key(trade))].append(trade)
    return {name: summarize(items) for name, items in sorted(groups.items())}


def analyze(report):
    mode = report["run"]["mode"]
    account = report["accounts"][mode]
    trades = account["trades"]
    metrics = account["metrics"]
    total = summarize(trades)
    # Gross is already calculated from slipped fill prices. Never deduct slip twice.
    for actual, expected in (
        (total["net_pnl"], metrics["net_pnl"]),
        (total["gross_pnl_after_slippage"] - total["fees"], total["net_pnl"]),
        (total["fees"], metrics["fees"]),
        (total["slippage"], metrics["slippage_cost"]),
    ):
        if not math.isclose(actual, expected, abs_tol=1e-5, rel_tol=1e-9):
            raise ValueError("trade ledger does not reconcile with finalized account")
    window = report["run"]["window"]
    start, end = (datetime.fromisoformat(window[k]) for k in ("start", "end"))
    if end <= start:
        raise ValueError("non-positive replay window")
    def quarter(trade):
        at = datetime.fromisoformat(trade["exit_at"])
        # Finalization at the exclusive boundary belongs to the last diagnostic bin.
        if at < start or at > end:
            raise ValueError("trade exit outside replay window")
        return f"Q{min(3, int((at - start) / (end - start) * 4)) + 1}"
    time_bins = grouped(trades, quarter)
    for index in range(4):
        bucket = time_bins.setdefault(f"Q{index + 1}", summarize([]))
        bucket["start"] = (start + (end - start) * index / 4).isoformat()
        bucket["end"] = (start + (end - start) * (index + 1) / 4).isoformat()
    policy = report["policies"][mode]
    data = report["data"]
    errors = policy.get("errors", [])
    parse_errors = data.get("errors", [])
    by_symbol = grouped(trades, lambda t: t["symbol"])
    unreliable = [t for t in trades if t["exit_reason"] in {"data_gap_exit", "end_of_data"}]
    ordinary = [t for t in trades if t["exit_reason"] not in {"data_gap_exit", "end_of_data"}]
    return {
        "window": window,
        "metrics": metrics,
        "ledger": {
            **total,
            "pre_fee_pre_slippage_pnl_proxy": total["net_pnl"] + total["fees"] + total["slippage"],
            "cost_2x_pnl_proxy": total["net_pnl"] - total["fees"] - total["slippage"],
            "reconciled": True,
            "note": "Cost proxies hold recorded fills/decisions fixed; not reruns. Gross already includes slippage.",
        },
        "by_symbol": by_symbol,
        "symbols_by_net_pnl": sorted(by_symbol, key=lambda symbol: by_symbol[symbol]["net_pnl"]),
        "by_side": grouped(trades, lambda t: t["side"]),
        "by_exit_reason": grouped(trades, lambda t: t["exit_reason"]),
        "by_exit_date": grouped(trades, lambda t: t["exit_at"][:10]),
        "by_exit_time_quarter": dict(sorted(time_bins.items())),
        "unverifiable_exit_legs": summarize(unreliable),
        "other_exit_legs": summarize(ordinary),
        "subset_note": "Descriptive ledger partition, not a backtest with those trades removed; other exits are not independently price-verified.",
        "policy": {k: v for k, v in policy.items() if k not in {"errors", "decision_samples"}},
        "policy_error_samples": {
            "reported_invalid_responses": policy.get("invalid_responses", 0),
            "saved_samples": len(errors),
            "sample_limit": 20,
            "counts_in_saved_samples_only": dict(Counter(e["error"].split(":", 1)[0] for e in errors)),
            "examples": errors,
        },
        "parse_error_samples": {
            "reported_total": data.get("parse_errors", 0),
            "saved_samples": len(parse_errors),
            "sample_limit": 50,
            "counts_in_saved_samples_only": dict(Counter(e["code"] for e in parse_errors)),
            "examples": parse_errors,
        },
        "data": {k: v for k, v in data.items() if k != "errors"},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", default="reports/vergex/post-freeze-20260914")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if Path(args.output).exists():
        raise SystemExit("refusing to overwrite existing attribution")
    result = {"schema_version": 1, "research_only": True, "provider_calls": 0,
              "source_kind": "saved_reports_only", "reports": {}}
    for name in ("hugeincrease-code", "ai500-code", "ai500-llm"):
        path = Path(args.report_dir) / f"{name}.json"
        if path.stat().st_size > REPORT_MAX_BYTES:
            raise SystemExit(f"report exceeds size limit: {path}")
        raw = path.read_bytes()
        result["reports"][name] = {
            "source": str(path), "source_sha256": hashlib.sha256(raw).hexdigest(),
            **analyze(json.loads(raw)),
        }
    write_json_artifact(args.output, result, refuse_overwrite=True)
    print(json.dumps({"output": args.output, "ledgers_reconciled": True, "provider_calls": 0}))


if __name__ == "__main__":
    main()
