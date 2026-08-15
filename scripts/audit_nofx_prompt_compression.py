#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx.account import AccountConfig, SimulatedAccount
from alpha_backtest_lab.nofx.compact_prompt import CompactPromptBuilder, CompactPromptConfig
from alpha_backtest_lab.nofx.counterfactual import (
    COMPACT_COUNTERFACTUAL_SUFFIX,
    COMPACT_SYSTEM_PROMPT,
    DEFAULT_COUNTERFACTUAL_SUFFIX,
)
from alpha_backtest_lab.nofx.parser import NofxPromptError, parse_nofx_prompt
from alpha_backtest_lab.nofx.prompt import inject_account_state
from alpha_backtest_lab.nofx.source import NofxRequestSource
from alpha_backtest_lab.nofx.timeline import RollingMarketState


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit NOFX compact prompts without making provider calls."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--window", choices=("full", "in-sample", "out-of-sample"), default="out-of-sample")
    parser.add_argument("--split", type=float, default=0.7)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-requests", type=int, default=500)
    parser.add_argument("--max-decision-prompts", type=int, default=100)
    parser.add_argument("--recent-15m-bars", type=int, default=6)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.max_requests < 1 or args.max_decision_prompts < 1:
        raise SystemExit("request and decision limits must be positive")
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    split_at = source.timestamp_at_fraction(args.split)
    start = split_at if args.window == "out-of-sample" else None
    end = split_at if args.window == "in-sample" else None
    market = RollingMarketState(max_bars_per_series=512)
    account = SimulatedAccount(AccountConfig())
    builder = CompactPromptBuilder(CompactPromptConfig(recent_15m_bars=args.recent_15m_bars))
    compact_suffix = COMPACT_COUNTERFACTUAL_SUFFIX
    full_chars: list[int] = []
    compact_chars: list[int] = []
    full_tokens: list[int] = []
    compact_tokens: list[int] = []
    counters = {
        "requests_seen": 0,
        "parse_errors": 0,
        "decision_prompts": 0,
        "candidate_parity_errors": 0,
        "current_price_parity_errors": 0,
        "future_feature_errors": 0,
    }

    for request in source.iter_requests(
        start=start,
        end=end,
        limit=args.max_requests,
        include_system_prompt=True,
    ):
        counters["requests_seen"] += 1
        try:
            snapshot = parse_nofx_prompt(request)
        except NofxPromptError:
            counters["parse_errors"] += 1
            continue
        update = market.observe(snapshot, request.created_at)
        account_snapshot = account.advance(
            completed_bars=update.completed_bars,
            current_bars=update.current_bars,
            mark_prices=update.mark_prices,
            as_of=request.created_at,
        )
        if not update.decision_due:
            continue
        full = inject_account_state(request.user_prompt, account_snapshot)
        compact = builder.render(snapshot, account_snapshot, market)
        payload = builder.payload(snapshot, account_snapshot, market)
        counters["decision_prompts"] += 1
        full_chars.append(len(request.system_prompt) + len(full) + len(DEFAULT_COUNTERFACTUAL_SUFFIX))
        compact_chars.append(len(COMPACT_SYSTEM_PROMPT) + len(compact) + len(compact_suffix))
        full_tokens.append(
            builder.estimate_tokens(request.system_prompt, full, DEFAULT_COUNTERFACTUAL_SUFFIX)
        )
        compact_tokens.append(builder.estimate_tokens(COMPACT_SYSTEM_PROMPT, compact, compact_suffix))

        payload_symbols = payload["symbols"]
        if set(payload_symbols) != set(snapshot.symbols):
            counters["candidate_parity_errors"] += 1
        for symbol, symbol_snapshot in snapshot.symbols.items():
            if payload_symbols[symbol]["px"] != _rounded(symbol_snapshot.current_price):
                counters["current_price_parity_errors"] += 1
            for frame in payload_symbols[symbol]["tf"].values():
                if datetime.fromisoformat(frame["t"]) > request.created_at:
                    counters["future_feature_errors"] += 1
        if counters["decision_prompts"] >= args.max_decision_prompts:
            break

    report = {
        "run": {
            "window": args.window,
            "split_at": split_at,
            "recent_15m_bars": args.recent_15m_bars,
            "token_estimate_chars_per_token": builder.config.chars_per_token_estimate,
            "max_estimated_prompt_tokens": args.max_estimated_prompt_tokens,
            "provider_calls": 0,
        },
        "counters": counters,
        "full": _summary(full_chars, full_tokens),
        "compact": _summary(compact_chars, compact_tokens),
        "compression_ratio": round(sum(compact_chars) / sum(full_chars), 6) if full_chars else None,
        "compact_builder": builder.stats(),
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        output = Path(args.output)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(rendered + "\n", encoding="utf-8")
        temporary.replace(output)
    parity_errors = sum(value for key, value in counters.items() if key.endswith("_errors"))
    if parity_errors:
        return 2
    if compact_tokens and max(compact_tokens) > args.max_estimated_prompt_tokens:
        return 3
    return 0


def _summary(chars: list[int], tokens: list[int]) -> dict[str, float | int | None]:
    if not chars:
        return {"count": 0, "chars_mean": None, "chars_max": None, "tokens_mean": None, "tokens_max": None}
    return {
        "count": len(chars),
        "chars_mean": round(statistics.mean(chars), 2),
        "chars_median": round(statistics.median(chars), 2),
        "chars_max": max(chars),
        "tokens_mean": round(statistics.mean(tokens), 2),
        "tokens_median": round(statistics.median(tokens), 2),
        "tokens_max": max(tokens),
    }


def _rounded(value: float | None) -> float | None:
    return float(f"{value:.8g}") if value is not None else None


if __name__ == "__main__":
    raise SystemExit(main())
