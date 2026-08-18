#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable, Iterator, TypeVar

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env", override=False)

from alpha_backtest_lab.nofx.llm import OllamaCloudProvider, ReplayCache
from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.compact_prompt import CompactPromptConfig
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.external_market import (
    ExternalMarketError,
    validate_external_audit_report,
    verified_external_symbols,
)
from alpha_backtest_lab.vergex.llm import VergexLlmConfig, VergexLlmPolicy
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.strategy import Ai500StrategyConfig, NexusStrategyConfig
from alpha_backtest_lab.vergex.walkforward import account_config, make_policy


T = TypeVar("T")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run Vergex LLM or code/LLM comparison on a frozen walk-forward OOS window."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--agent", required=True, choices=("ai500", "Nexus"))
    parser.add_argument("--walkforward-report", required=True)
    parser.add_argument("--external-audit")
    parser.add_argument("--mode", choices=("llm", "compare"), default="compare")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-decisions", type=int, default=10)
    parser.add_argument("--max-provider-calls", type=int, default=10)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--recent-decision-bars", type=int, default=6)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--max-output-tokens", type=int, default=1024)
    parser.add_argument("--llm-thinking-mode", choices=("disabled", "enabled"), default="disabled")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--cache", default="/tmp/vergex_llm_counterfactual_cache.sqlite")
    parser.add_argument("--max-cache-mib", type=float, default=50.0)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--execute-llm", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--include-equity-curve", action="store_true")
    parser.add_argument("--output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    _require_ollama_config()
    source = VergexRequestSource(args.db, agent_name=args.agent, batch_size=args.batch_size)
    frozen = _load_frozen_report(Path(args.walkforward_report), source, args.agent)
    profile = get_agent_profile(args.agent)
    external_audit = (
        _load_external_audit(
            Path(args.external_audit),
            source=source,
            frozen=frozen,
            agent=args.agent,
            timeframe=profile.decision_timeframe,
        )
        if args.external_audit
        else None
    )
    strategy = _strategy_config(args.agent, frozen["final_config"]["parameters"])
    account = account_config(profile, strategy)
    llm_config = VergexLlmConfig(
        atr_stop_multiple=strategy.atr_stop_multiple,
        reward_risk=float(getattr(strategy, "reward_risk", 2.0)),
        risk_fraction=strategy.risk_fraction,
        risk_sizing_buffer=strategy.risk_sizing_buffer,
        max_notional_fraction=strategy.max_notional_fraction,
    )
    cache_path = Path(args.cache)
    _enforce_cache_limit(cache_path, args.max_cache_mib)
    cache = ReplayCache(cache_path)
    provider = OllamaCloudProvider(
        api_base=os.environ["LLM_OLLAMA_BASE"],
        api_key=os.environ["LLM_OLLAMA_KEY"],
        model=os.environ["LLM_OLLAMA_MODEL"],
        timeout_seconds=args.timeout,
        cache=cache,
        delay_seconds=args.delay,
        max_output_tokens=args.max_output_tokens,
        max_network_calls=args.max_provider_calls,
        thinking_mode=args.llm_thinking_mode,
    )
    model_gate = _model_identity_gate(provider.model)
    if not model_gate["passed"]:
        cache.close()
        raise SystemExit(str(model_gate["reason"]))
    if args.preflight:
        summary = {
            "provider": provider.config_summary(),
            "model_identity_gate": model_gate,
            "agent": args.agent,
            "walkforward_report": args.walkforward_report,
            "oos_start": frozen["split"]["oos_start"],
            "oos_end": frozen["split"]["oos_end"],
            "versions": frozen["versions"],
            "prompt_data_gate": frozen["data_gate"],
            "market_data_policy": {
                "mode": "captured_prompt_only",
                "external_backfill": False,
                "external_audit_required": False,
            },
            "external_audit": {
                "path": args.external_audit,
                "provided": external_audit is not None,
                "required_for_gate": False,
                "gate_passed": bool(external_audit and external_audit["gate"]["passed"]),
                "integrity_passed": bool(
                    external_audit
                    and external_audit["gate"].get("integrity_passed")
                ),
                "verified_symbols": sorted(verified_external_symbols(external_audit)),
            },
            "source_db_mode": "read-only/query-only; keyset body batches <= 8",
            "network_call_budget": args.max_provider_calls,
            "cache_limit_mib": args.max_cache_mib,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        cache.close()
        return 0
    if not args.execute_llm:
        cache.close()
        raise SystemExit("real LLM calls require explicit --execute-llm")

    llm_policy = VergexLlmPolicy(
        profile,
        provider,
        config=llm_config,
        max_provider_calls=args.max_provider_calls,
        max_estimated_prompt_tokens=args.max_estimated_prompt_tokens,
        compact_prompt_config=CompactPromptConfig(
            recent_decision_bars=args.recent_decision_bars
        ),
    )
    policies = {"llm": llm_policy}
    if args.mode == "compare":
        policies["code"] = make_policy(profile, strategy)
    requests = _with_progress(
        source.iter_requests(
            start=str(frozen["split"]["oos_start"]),
            end=str(frozen["split"]["oos_end"]),
        ),
        every=args.progress_every,
    )
    try:
        result = run_vergex_counterfactual(
            requests,
            profile=profile,
            policies=policies,
            account_config=account,
            allowed_system_prompt_sha256=tuple(frozen["versions"]),
            max_bars_per_series=args.max_bars_per_series,
            max_decisions=args.max_decisions,
        )
    finally:
        cache.close()
    _enforce_cache_limit(cache_path, args.max_cache_mib)
    body = result.to_dict(args.include_equity_curve)
    selection = _selection(
        body["accounts"],
        body["policies"],
        prompt_data_gate=frozen["data_gate"],
        external_audit=external_audit,
    )
    report = {
        "schema_version": 1,
        "run": {
            "engine": "vergex_llm_counterfactual_v1",
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "agent": args.agent,
            "mode": args.mode,
            "provider": provider.name,
            "model": provider.model,
            "model_identity_gate": model_gate,
            "llm_thinking_mode": args.llm_thinking_mode,
            "max_output_tokens": args.max_output_tokens,
            "max_estimated_prompt_tokens": args.max_estimated_prompt_tokens,
            "max_decisions": args.max_decisions,
            "max_provider_calls": args.max_provider_calls,
            "source_db_mode": "read-only/query-only; keyset body batches <= 8",
            "walkforward_report": args.walkforward_report,
            "external_audit": args.external_audit,
            "database_metadata_sha256": source.database_identity()["metadata_sha256"],
            "oos_start": frozen["split"]["oos_start"],
            "oos_end": frozen["split"]["oos_end"],
            "versions": frozen["versions"],
            "frozen_strategy": frozen["final_config"],
            "account_config": asdict(account),
            "llm_config": llm_policy.config(),
            "cache": str(cache_path),
            "cache_limit_mib": args.max_cache_mib,
            "resume": "rerun with identical arguments and cache; cached calls rebuild state",
        },
        **body,
        "selection": selection,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        write_json_artifact(args.output, report)
    print(rendered)
    return 0


def _load_frozen_report(
    path: Path, source: VergexRequestSource, agent: str
) -> dict[str, Any]:
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise SystemExit("unsupported walk-forward report")
    if report.get("run", {}).get("agent") != agent:
        raise SystemExit("walk-forward report agent does not match --agent")
    identity = source.database_identity()["metadata_sha256"]
    if report.get("run", {}).get("database_metadata_sha256") != identity:
        raise SystemExit("walk-forward report database identity does not match --db")
    if not report.get("versions") or not report.get("final_config"):
        raise SystemExit("walk-forward report is missing frozen versions or final config")
    data_gate = report.get("data_gate")
    if not isinstance(data_gate, dict) or not isinstance(data_gate.get("passed"), bool):
        raise SystemExit("walk-forward report is missing a valid prompt data gate")
    checks = data_gate.get("checks")
    required_checks = {"requests_present", "parse_ratio"}
    if (
        not isinstance(checks, dict)
        or not required_checks.issubset(checks)
        or data_gate["passed"] is not all(value is True for value in checks.values())
    ):
        raise SystemExit("walk-forward report prompt data gate is inconsistent")
    return report


def _strategy_config(agent: str, parameters: dict[str, Any]):
    return (
        Ai500StrategyConfig(**parameters)
        if agent == "ai500"
        else NexusStrategyConfig(**parameters)
    )


def _selection(
    accounts: dict[str, dict[str, Any]],
    policies: dict[str, dict[str, Any]],
    *,
    prompt_data_gate: dict[str, Any] | None = None,
    external_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gates: dict[str, dict[str, Any]] = {}
    prompt_data_passed = bool(
        prompt_data_gate and prompt_data_gate.get("passed") is True
    )
    verified_symbols = verified_external_symbols(external_audit)
    external_report_usable = bool(
        external_audit
        and external_audit.get("gate", {}).get(
            "integrity_passed", external_audit.get("gate", {}).get("passed")
        )
    )
    for name, account in accounts.items():
        metrics = account["metrics"]
        profit_factor = metrics.get("profit_factor")
        trades = account.get("trades")
        traded_symbols = sorted(
            {
                str(trade.get("symbol")).upper()
                for trade in trades
                if isinstance(trade, dict) and trade.get("symbol")
            }
        ) if isinstance(trades, list) else []
        missing_symbols = sorted(set(traded_symbols) - verified_symbols)
        external_diagnostic = {
            "required_for_gate": False,
            "provided": external_audit is not None,
            "report_usable": external_report_usable,
            "report_all_symbols_passed": bool(
                external_audit and external_audit.get("gate", {}).get("passed")
            ),
            "traded_symbols": traded_symbols,
            "verified_symbols": sorted(verified_symbols),
            "missing_symbols": missing_symbols,
        }
        market_gate = {
            "passed": prompt_data_passed,
            "mode": "captured_prompt_only",
            "external_backfill": False,
            "missing_data_policy": "leave_missing_and_skip_unavailable_signals",
            "data_gate": prompt_data_gate,
        }
        checks = {
            "minimum_trades": int(metrics["trade_count"]) >= 30,
            "positive_return": float(metrics["total_return_pct"]) > 0,
            "profit_factor": (
                profit_factor is None and float(metrics["net_pnl"]) > 0
            )
            or (profit_factor is not None and float(profit_factor) >= 1.1),
            "max_drawdown": float(metrics["max_drawdown_pct"]) <= 10,
            "cost_2x_positive": float(metrics["stress_2x_cost_return_pct"]) > 0,
            "prompt_market_data": market_gate["passed"],
        }
        if name == "llm":
            stats = policies[name]
            valid = int(stats.get("valid_responses", 0))
            decisions = int(stats.get("decision_requests", 0))
            checks["llm_validity"] = valid / decisions >= 0.98 if decisions else False
        gates[name] = {
            "passed": all(checks.values()),
            "checks": checks,
            "market_data": market_gate,
            "external_market_diagnostic": external_diagnostic,
        }
    eligible = [name for name, gate in gates.items() if gate["passed"]]
    winner = (
        max(eligible, key=lambda name: float(accounts[name]["metrics"]["total_return_pct"]))
        if eligible
        else None
    )
    return {
        "winner": winner,
        "gates": gates,
        "deployment_allowed": winner is not None,
        "market_data_policy": {
            "mode": "captured_prompt_only",
            "external_backfill": False,
            "external_audit_required": False,
        },
        "action": "eligible_for_paper_trading" if winner else "remain_in_research_mode",
    }


def _load_external_audit(
    path: Path,
    *,
    source: VergexRequestSource,
    frozen: dict[str, Any],
    agent: str,
    timeframe: str,
) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"cannot load external audit report: {path}") from exc
    if not isinstance(report, dict):
        raise SystemExit("external audit report root must be an object")
    try:
        validate_external_audit_report(
            report,
            agent=agent,
            database_metadata_sha256=source.database_identity()["metadata_sha256"],
            versions=frozen["versions"],
            oos_start=str(frozen["split"]["oos_start"]),
            oos_end=str(frozen["split"]["oos_end"]),
            timeframe=timeframe,
        )
    except ExternalMarketError as exc:
        raise SystemExit(str(exc)) from exc
    return report


def _model_identity_gate(model: str) -> dict[str, object]:
    base = model.strip().lower().split(":", 1)[0]
    passed = base == "deepseek-v4-flash"
    return {
        "passed": passed,
        "expected": "deepseek-v4-flash[:tag]",
        "actual": model,
        "reason": None if passed else "LLM_OLLAMA_MODEL must select deepseek-v4-flash, not another model",
    }


def _require_ollama_config() -> None:
    names = ("LLM_OLLAMA_BASE", "LLM_OLLAMA_KEY", "LLM_OLLAMA_MODEL")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise SystemExit(f"missing LLM configuration keys: {', '.join(missing)}")


def _validate_args(args: argparse.Namespace) -> None:
    if args.max_decisions < 1 or args.max_provider_calls < 0:
        raise SystemExit("decision count must be positive and provider budget cannot be negative")
    if args.max_estimated_prompt_tokens < 1 or args.max_output_tokens < 1:
        raise SystemExit("token limits must be positive")
    if not 1 <= args.recent_decision_bars <= 12:
        raise SystemExit("--recent-decision-bars must be between 1 and 12")
    if args.max_cache_mib <= 0:
        raise SystemExit("--max-cache-mib must be positive")


def _enforce_cache_limit(path: Path, maximum_mib: float) -> None:
    if path.exists() and path.stat().st_size > maximum_mib * 1024 * 1024:
        raise SystemExit(f"LLM cache exceeds configured {maximum_mib:g} MiB limit: {path}")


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
