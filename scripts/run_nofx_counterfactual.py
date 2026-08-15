#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env", override=False)

from alpha_backtest_lab.nofx.account import AccountConfig
from alpha_backtest_lab.nofx.compact_prompt import CompactPromptConfig
from alpha_backtest_lab.nofx.comparison import compare_accounts
from alpha_backtest_lab.nofx.counterfactual import (
    COMPACT_COUNTERFACTUAL_SUFFIX,
    DEFAULT_COUNTERFACTUAL_SUFFIX,
    CodePolicy,
    LlmPolicy,
    run_counterfactual,
)
from alpha_backtest_lab.nofx.llm import (
    CapturedResponseProvider,
    OllamaCloudProvider,
    OpenAICompatibleProvider,
    ReplayCache,
)
from alpha_backtest_lab.nofx.source import NofxRequestSource
from alpha_backtest_lab.nofx.strategy import StrategyConfig


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run stateful NOFX code/LLM counterfactual backtests on one shared market timeline."
    )
    parser.add_argument("--mode", choices=("code", "llm", "compare"), default="compare")
    parser.add_argument("--provider", choices=("captured", "openai", "ollama"), default="openai")
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--window", choices=("full", "in-sample", "out-of-sample"), default="out-of-sample")
    parser.add_argument("--split", type=float, default=0.7)
    parser.add_argument("--start", help="Optional inclusive ISO-8601 override.")
    parser.add_argument("--end", help="Optional exclusive ISO-8601 override.")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument(
        "--max-decisions",
        type=int,
        help="Stop normally after this many policy decisions; provider budget remains a safety cap.",
    )
    parser.add_argument(
        "--decision-cadence",
        choices=("new-15m", "utc-daily"),
        default="new-15m",
        help="Evaluate every eligible 15m update or only the first eligible update per UTC day.",
    )
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--fee-bps", type=float, default=5.5)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--risk-fraction", type=float, default=0.005)
    parser.add_argument("--max-notional-fraction", type=float, default=0.5)
    parser.add_argument("--max-trades-per-day", type=int, default=1)
    parser.add_argument("--execution-delay-minutes", type=int, default=0)
    parser.add_argument("--volume-ratio", type=float, default=1.5)
    parser.add_argument("--atr-stop-multiple", type=float, default=0.8)
    parser.add_argument("--reward-risk", type=float, default=3.2)
    parser.add_argument("--minimum-supporting-signals", type=int, choices=(2, 3), default=3)
    parser.add_argument("--max-provider-calls", type=int, default=200)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument(
        "--llm-thinking-mode",
        choices=("disabled", "enabled"),
        default="disabled",
        help="DeepSeek V4 thinking is disabled by default to keep structured decisions bounded.",
    )
    parser.add_argument("--llm-prompt-mode", choices=("compact", "full"), default="compact")
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--recent-15m-bars", type=int, default=6)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--cache", default="/tmp/nofx_llm_counterfactual_cache.sqlite")
    parser.add_argument("--max-cache-mib", type=float, default=500.0)
    parser.add_argument("--strategy-suffix-file")
    parser.add_argument("--execute-llm", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--include-equity-curve", action="store_true")
    parser.add_argument("--output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    split_at = source.timestamp_at_fraction(args.split)
    start, end = _window_bounds(args, split_at)
    strategy = StrategyConfig(
        volume_ratio=args.volume_ratio,
        atr_stop_multiple=args.atr_stop_multiple,
        reward_risk=args.reward_risk,
        minimum_supporting_signals=args.minimum_supporting_signals,
        risk_fraction=args.risk_fraction,
        max_notional_fraction=args.max_notional_fraction,
        max_trades_per_day=args.max_trades_per_day,
    )
    account = AccountConfig(
        initial_equity=args.initial_equity,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        risk_fraction=args.risk_fraction,
        max_notional_fraction=args.max_notional_fraction,
        max_trades_per_day=args.max_trades_per_day,
        max_holding_bars=strategy.max_holding_bars,
        max_entry_delay_minutes=strategy.max_entry_delay_minutes,
        execution_delay_minutes=args.execution_delay_minutes,
        max_position_data_gap_minutes=strategy.max_position_data_gap_minutes,
        atr_stop_multiple=args.atr_stop_multiple,
        default_reward_risk=args.reward_risk,
    )

    cache = None
    provider = None
    policies = {}
    if args.mode in {"llm", "compare"}:
        if args.provider == "captured":
            provider = CapturedResponseProvider()
        else:
            _require_llm_config(args.provider)
            _enforce_cache_limit(Path(args.cache), args.max_cache_mib)
            cache = ReplayCache(args.cache)
            suffix = (
                Path(args.strategy_suffix_file).read_text(encoding="utf-8")
                if args.strategy_suffix_file
                else (
                    COMPACT_COUNTERFACTUAL_SUFFIX
                    if args.llm_prompt_mode == "compact"
                    else DEFAULT_COUNTERFACTUAL_SUFFIX
                )
            )
            if args.llm_prompt_mode == "compact" and args.strategy_suffix_file:
                suffix = f"{suffix}\n\n{COMPACT_COUNTERFACTUAL_SUFFIX}"
            provider_class = (
                OllamaCloudProvider if args.provider == "ollama" else OpenAICompatibleProvider
            )
            env_prefix = "LLM_OLLAMA" if args.provider == "ollama" else "LLM_API"
            model_env = "LLM_OLLAMA_MODEL" if args.provider == "ollama" else "LLM_MODEL"
            provider = provider_class(
                api_base=os.environ[f"{env_prefix}_BASE"],
                api_key=os.environ[f"{env_prefix}_KEY"],
                model=os.environ[model_env],
                timeout_seconds=args.timeout,
                strategy_suffix=suffix,
                cache=cache,
                delay_seconds=args.delay,
                max_output_tokens=args.max_output_tokens,
                max_network_calls=args.max_provider_calls,
                thinking_mode=args.llm_thinking_mode,
            )
            if args.preflight:
                print(json.dumps(provider.config_summary(), ensure_ascii=False, indent=2))
                cache.close()
                return 0
            if not args.execute_llm:
                cache.close()
                raise SystemExit("real LLM calls require explicit --execute-llm")
        policies["llm"] = LlmPolicy(
            provider,
            max_provider_calls=args.max_provider_calls,
            prompt_mode=args.llm_prompt_mode,
            max_estimated_prompt_tokens=args.max_estimated_prompt_tokens,
            compact_prompt_config=CompactPromptConfig(recent_15m_bars=args.recent_15m_bars),
        )
    if args.mode in {"code", "compare"}:
        policies["code"] = CodePolicy(strategy)

    include_system = args.mode in {"llm", "compare"} and args.provider in {"openai", "ollama"}
    include_response = args.mode in {"llm", "compare"} and args.provider == "captured"
    try:
        result = run_counterfactual(
            source.iter_requests(
                start=start,
                end=end,
                limit=args.max_requests,
                include_system_prompt=include_system,
                include_response=include_response,
            ),
            policies,
            account_config=account,
            max_bars_per_series=args.max_bars_per_series,
            max_decision_requests=args.max_decisions,
            decision_cadence=args.decision_cadence,
        )
    finally:
        if cache:
            cache.close()
    if args.provider in {"openai", "ollama"} and args.mode in {"llm", "compare"}:
        _enforce_cache_limit(Path(args.cache), args.max_cache_mib)

    body = result.to_dict(args.include_equity_curve)
    account_reports = body["accounts"]
    comparison = compare_accounts(account_reports, result.policy_stats)
    if result.stopped_reason:
        comparison["winner"] = None
        comparison["reason"] = "run stopped before the requested window completed"
    report = {
        "run": {
            "engine": "nofx_counterfactual_v1",
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "mode": args.mode,
            "provider": provider.name if provider else None,
            "model": (
                os.getenv("LLM_OLLAMA_MODEL")
                if provider and args.provider == "ollama"
                else os.getenv("LLM_MODEL") if provider and args.provider == "openai" else None
            ),
            "window": args.window,
            "split_ratio": args.split,
            "split_at": split_at,
            "effective_start": start,
            "effective_end": end,
            "max_requests": args.max_requests,
            "max_decisions": args.max_decisions,
            "llm_prompt_mode": args.llm_prompt_mode if provider else None,
            "llm_thinking_mode": args.llm_thinking_mode if provider else None,
            "max_estimated_prompt_tokens": args.max_estimated_prompt_tokens if provider else None,
            "strategy_config": strategy.to_dict(),
            "account_config": asdict(account),
            "source_db_mode": "read-only/query-only",
            "decision_cadence": args.decision_cadence,
            "resume": (
                "rerun with identical arguments and cache; cached responses rebuild state "
                "without paid calls"
            ),
        },
        **body,
        "comparison": comparison,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        output = Path(args.output)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(rendered + "\n", encoding="utf-8")
        temporary.replace(output)
    if result.data_stats.get("parse_errors"):
        return 2
    return 3 if result.stopped_reason else 0


def _validate_args(args: argparse.Namespace) -> None:
    if not 0.5 <= args.split <= 0.9:
        raise SystemExit("--split must be between 0.5 and 0.9")
    if args.max_requests is not None and args.max_requests < 1:
        raise SystemExit("--max-requests must be positive")
    if args.max_decisions is not None and args.max_decisions < 1:
        raise SystemExit("--max-decisions must be positive")
    if args.max_provider_calls < 0:
        raise SystemExit("--max-provider-calls cannot be negative")
    if args.execution_delay_minutes < 0:
        raise SystemExit("--execution-delay-minutes cannot be negative")
    if args.max_estimated_prompt_tokens < 1:
        raise SystemExit("--max-estimated-prompt-tokens must be positive")
    if not 1 <= args.recent_15m_bars <= 12:
        raise SystemExit("--recent-15m-bars must be between 1 and 12")
    if args.max_cache_mib <= 0:
        raise SystemExit("--max-cache-mib must be positive")
    if args.preflight and (args.mode == "code" or args.provider not in {"openai", "ollama"}):
        raise SystemExit("--preflight requires LLM/compare mode with a network provider")


def _window_bounds(args: argparse.Namespace, split_at: str | None) -> tuple[str | None, str | None]:
    start = args.start
    end = args.end
    if args.window == "in-sample":
        if not split_at:
            raise SystemExit("cannot determine in-sample split")
        end = min(end, split_at) if end else split_at
    elif args.window == "out-of-sample":
        if not split_at:
            raise SystemExit("cannot determine out-of-sample split")
        start = max(start, split_at) if start else split_at
    return start, end


def _require_llm_config(provider: str) -> None:
    names = (
        ("LLM_OLLAMA_BASE", "LLM_OLLAMA_KEY", "LLM_OLLAMA_MODEL")
        if provider == "ollama"
        else ("LLM_API_BASE", "LLM_API_KEY", "LLM_MODEL")
    )
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise SystemExit(f"missing LLM configuration keys: {', '.join(missing)}")


def _enforce_cache_limit(path: Path, maximum_mib: float) -> None:
    if path.exists() and path.stat().st_size > maximum_mib * 1024 * 1024:
        raise SystemExit(f"LLM cache exceeds configured {maximum_mib:g} MiB limit: {path}")


def _git_commit() -> str | None:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip() or None


def _git_dirty() -> bool:
    completed = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return bool(completed.stdout.strip())


if __name__ == "__main__":
    raise SystemExit(main())
