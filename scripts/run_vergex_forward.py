#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env", override=False)

from alpha_backtest_lab.nofx.llm import OllamaCloudProvider, ReplayCache
from alpha_backtest_lab.vergex.forward import VergexForwardSession
from alpha_backtest_lab.vergex.frozen import (
    FrozenReportError,
    load_frozen_walkforward_report,
)
from alpha_backtest_lab.vergex.llm import (
    VERGEX_LLM_PROTOCOL_VERSIONS,
    VERGEX_LLM_STRATEGY_V2,
    VergexLlmConfig,
    VergexLlmPolicy,
)
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.strategy import Ai500StrategyConfig, VergexCodePolicy
from alpha_backtest_lab.vergex.walkforward import account_config


STOP_EVENT = threading.Event()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run persistent isolated code/LLM Vergex forward shadow accounts."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--agent", choices=("ai500",), default="ai500")
    parser.add_argument("--walkforward-report", required=True)
    parser.add_argument("--candidate-report", required=True)
    parser.add_argument("--candidate-sha256", required=True)
    parser.add_argument("--forward-start", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--max-provider-calls", type=int, default=9_000)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=15_000)
    parser.add_argument("--max-output-tokens", type=int, default=2048)
    parser.add_argument(
        "--llm-thinking-mode", choices=("disabled", "enabled"), default="disabled"
    )
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    parser.add_argument("--max-cache-mib", type=float, default=50.0)
    parser.add_argument("--minimum-free-mib", type=float, default=2048.0)
    parser.add_argument("--execute-llm", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--once", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    _require_ollama_config()
    if not args.preflight and _git_dirty():
        raise SystemExit("forward shadow requires a clean committed Git baseline")
    start = _parse_aware_datetime(args.forward_start, "--forward-start")
    source = VergexRequestSource(
        args.db, agent_name=args.agent, batch_size=args.batch_size
    )
    try:
        frozen = load_frozen_walkforward_report(
            args.walkforward_report, source=source, agent=args.agent
        )
    except FrozenReportError as exc:
        raise SystemExit(str(exc)) from exc
    candidate_path = Path(args.candidate_report)
    candidate_sha = _sha256_file(candidate_path)
    if candidate_sha.lower() != args.candidate_sha256.lower():
        raise SystemExit("candidate report SHA-256 does not match --candidate-sha256")
    candidate = _load_candidate(candidate_path, agent=args.agent)
    _validate_forward_start(start, candidate)
    profile = get_agent_profile(args.agent)
    strategy = Ai500StrategyConfig(**frozen["final_config"]["parameters"])
    portfolio_config = account_config(profile, strategy)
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
    _validate_model(provider.model)
    if provider.model != candidate["run"]["model"]:
        cache.close()
        raise SystemExit("configured model does not match frozen candidate report")
    llm_config = VergexLlmConfig(
        strategy_version=VERGEX_LLM_STRATEGY_V2,
        atr_stop_multiple=strategy.atr_stop_multiple,
        reward_risk=strategy.reward_risk,
        risk_fraction=strategy.risk_fraction,
        risk_sizing_buffer=strategy.risk_sizing_buffer,
        max_notional_fraction=strategy.max_notional_fraction,
        tool_protocol_version=candidate["run"]["llm_config"][
            "tool_protocol_version"
        ],
    )
    policies = {
        "code": VergexCodePolicy(profile, ai500_config=strategy),
        "llm": VergexLlmPolicy(
            profile,
            provider,
            config=llm_config,
            max_provider_calls=args.max_provider_calls,
            max_estimated_prompt_tokens=args.max_estimated_prompt_tokens,
            halt_on_provider_budget_exhausted=True,
        ),
    }
    _validate_candidate_runtime(
        args=args,
        candidate=candidate,
        strategy=strategy,
        portfolio_config=portfolio_config,
        llm_policy=policies["llm"],
    )
    contract = _build_contract(
        args=args,
        start=start,
        candidate_sha=candidate_sha,
        frozen=frozen,
        portfolio_config=portfolio_config,
        policies=policies,
    )
    session = VergexForwardSession(
        profile=profile,
        policies=policies,
        account_config=portfolio_config,
        contract=contract,
        max_bars_per_series=args.max_bars_per_series,
    )
    state_path = Path(args.state)
    report_path = Path(args.report)
    if state_path.exists():
        session.load_state_dict(_load_json(state_path, "forward state"))
        restored = True
    else:
        restored = False

    summary = {
        "agent": args.agent,
        "forward_start": start.isoformat(),
        "candidate_report": str(candidate_path),
        "candidate_sha256": candidate_sha,
        "walkforward_report": args.walkforward_report,
        "walkforward_database_validation": frozen["_database_validation"],
        "model": provider.model,
        "strategy_version": VERGEX_LLM_STRATEGY_V2,
        "state": str(state_path),
        "report": str(report_path),
        "cache": str(cache_path),
        "restored": restored,
        "cursor": session.cursor,
        "batch_size": args.batch_size,
        "poll_seconds": args.poll_seconds,
        "max_provider_calls": args.max_provider_calls,
        "halt_on_provider_budget_exhausted": True,
        "minimum_free_mib": args.minimum_free_mib,
        "real_order_execution": False,
    }
    if args.preflight:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        cache.close()
        return 0
    if not args.execute_llm:
        cache.close()
        raise SystemExit("forward LLM calls require explicit --execute-llm")

    _install_signal_handlers()
    print(json.dumps({"forward_shadow_started": summary}, ensure_ascii=False), flush=True)
    idle_polls = 0
    checkpoint_safe = True
    try:
        while not STOP_EVENT.is_set():
            _check_disk_space(
                (state_path.parent, report_path.parent, cache_path.parent),
                minimum_free_mib=args.minimum_free_mib,
            )
            batch = list(
                source.iter_requests(
                    start=start.isoformat(),
                    after=session.cursor,
                    limit=args.batch_size,
                )
            )
            if not batch:
                _checkpoint(session, state_path=state_path, report_path=report_path)
                if args.once:
                    break
                idle_polls += 1
                if idle_polls == 1 or idle_polls % 120 == 0:
                    print(
                        f"forward shadow idle cursor={session.cursor} "
                        f"requests={session.counters['requests_seen']}",
                        flush=True,
                    )
                STOP_EVENT.wait(args.poll_seconds)
                continue
            idle_polls = 0
            checkpoint_safe = False
            session.process_batch(batch)
            checkpoint_safe = True
            _checkpoint(session, state_path=state_path, report_path=report_path)
            _enforce_cache_limit(cache_path, args.max_cache_mib)
            print(_progress_line(session), flush=True)
    finally:
        if checkpoint_safe:
            _checkpoint(session, state_path=state_path, report_path=report_path)
        else:
            print(
                "forward shadow stopped inside an incomplete batch; "
                "preserving the previous complete checkpoint",
                file=sys.stderr,
                flush=True,
            )
        cache.close()
    print("forward shadow stopped after checkpoint", flush=True)
    return 0


def _build_contract(
    *,
    args: argparse.Namespace,
    start: datetime,
    candidate_sha: str,
    frozen: dict[str, Any],
    portfolio_config: object,
    policies: dict[str, Any],
) -> dict[str, Any]:
    contract = {
        "agent": args.agent,
        "forward_start": start.isoformat(),
        "candidate_report_sha256": candidate_sha,
        "walkforward_report_sha256": _sha256_file(Path(args.walkforward_report)),
        "frozen_database_metadata_sha256": frozen["run"][
            "database_metadata_sha256"
        ],
        "frozen_versions": frozen["versions"],
        "runtime_git_commit": _git_commit(),
        "model": policies["llm"].provider.model,
        "llm_thinking_mode": args.llm_thinking_mode,
        "max_output_tokens": args.max_output_tokens,
        "max_estimated_prompt_tokens": args.max_estimated_prompt_tokens,
        "max_provider_calls": args.max_provider_calls,
        "max_bars_per_series": args.max_bars_per_series,
        "account_config": asdict(portfolio_config),
        "code_config": policies["code"].config(),
        "llm_config": policies["llm"].config(),
    }
    canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return {**contract, "contract_sha256": hashlib.sha256(canonical).hexdigest()}


def _load_candidate(path: Path, *, agent: str) -> dict[str, Any]:
    report = _load_json(path, "candidate report")
    run = report.get("run")
    selection = report.get("selection")
    gate = selection.get("gate") if isinstance(selection, dict) else None
    window = run.get("window") if isinstance(run, dict) else None
    checks = gate.get("checks") if isinstance(gate, dict) else None
    market_policy = (
        selection.get("market_data_policy") if isinstance(selection, dict) else None
    )
    model_gate = run.get("model_identity_gate") if isinstance(run, dict) else None
    llm_config = run.get("llm_config") if isinstance(run, dict) else None
    if (
        report.get("schema_version") != 1
        or not isinstance(run, dict)
        or run.get("agent") != agent
        or run.get("git_dirty") is not False
        or run.get("llm_strategy_version") != VERGEX_LLM_STRATEGY_V2
        or not isinstance(window, dict)
        or window.get("kind") != "development_research"
        or not isinstance(gate, dict)
        or not isinstance(checks, dict)
        or checks.get("frozen_oos_window") is not False
        or any(
            value is not True
            for name, value in checks.items()
            if name != "frozen_oos_window"
        )
        or gate.get("diagnostic_checks_without_window_passed") is not True
        or selection.get("deployment_allowed") is not False
        or selection.get("candidate") != "llm"
        or not isinstance(market_policy, dict)
        or market_policy.get("mode") != "captured_prompt_only"
        or market_policy.get("external_backfill") is not False
        or not isinstance(model_gate, dict)
        or model_gate.get("passed") is not True
        or run.get("provider") != "ollama-cloud"
        or not isinstance(llm_config, dict)
        or llm_config.get("tool_protocol_version")
        not in VERGEX_LLM_PROTOCOL_VERSIONS
    ):
        raise SystemExit("candidate report is not an approved frozen v2 development result")
    return report


def _validate_forward_start(start: datetime, candidate: dict[str, Any]) -> None:
    end = _parse_aware_datetime(
        str(candidate["run"]["window"]["end"]), "candidate development window end"
    )
    if start <= end:
        raise SystemExit("--forward-start must be after the candidate development window")


def _validate_candidate_runtime(
    *,
    args: argparse.Namespace,
    candidate: dict[str, Any],
    strategy: Ai500StrategyConfig,
    portfolio_config: object,
    llm_policy: VergexLlmPolicy,
) -> None:
    run = candidate["run"]
    frozen_strategy = run.get("frozen_strategy")
    checks = {
        "account config": run.get("account_config") == asdict(portfolio_config),
        "strategy config": isinstance(frozen_strategy, dict)
        and frozen_strategy.get("parameters") == asdict(strategy),
        "LLM config": run.get("llm_config") == llm_policy.config(),
        "thinking mode": run.get("llm_thinking_mode") == args.llm_thinking_mode,
        "prompt token limit": run.get("max_estimated_prompt_tokens")
        == args.max_estimated_prompt_tokens,
        "output token limit": run.get("max_output_tokens") == args.max_output_tokens,
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise SystemExit(
            "forward runtime differs from frozen candidate: " + ", ".join(failed)
        )


def _checkpoint(
    session: VergexForwardSession, *, state_path: Path, report_path: Path
) -> None:
    _atomic_json(state_path, session.state_dict(), mode=0o600, compact=True)
    _atomic_json(
        report_path,
        session.report(generated_at=datetime.now(timezone.utc)),
        mode=0o644,
        compact=False,
    )


def _atomic_json(
    path: Path, value: dict[str, Any], *, mode: int, compact: bool
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":") if compact else None,
        indent=None if compact else 2,
    ) + "\n"
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(rendered)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, mode)
    temporary.replace(path)


def _progress_line(session: VergexForwardSession) -> str:
    code = session.accounts["code"].metrics()
    llm = session.accounts["llm"].metrics()
    policy = session.policies["llm"].stats()
    return (
        f"forward checkpoint cursor={session.cursor} "
        f"requests={session.counters['requests_seen']} "
        f"decisions={session.counters['decision_requests']} "
        f"provider_calls={policy.get('provider_calls', 0)} "
        f"code_trades={code['trade_count']} llm_trades={llm['trade_count']}"
    )


def _install_signal_handlers() -> None:
    def stop(_signum: int, _frame: object) -> None:
        STOP_EVENT.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)


def _validate_args(args: argparse.Namespace) -> None:
    if not 1 <= args.batch_size <= 8:
        raise SystemExit("--batch-size must be between 1 and 8")
    if args.max_bars_per_series < 50:
        raise SystemExit("--max-bars-per-series must be at least 50")
    if args.max_provider_calls < 1:
        raise SystemExit("--max-provider-calls must be positive")
    if min(args.max_estimated_prompt_tokens, args.max_output_tokens) < 1:
        raise SystemExit("token limits must be positive")
    if args.poll_seconds <= 0 or args.max_cache_mib <= 0 or args.minimum_free_mib <= 0:
        raise SystemExit("poll, cache, and free-space limits must be positive")
    if len(args.candidate_sha256) != 64:
        raise SystemExit("--candidate-sha256 must be a 64-character SHA-256")


def _require_ollama_config() -> None:
    names = ("LLM_OLLAMA_BASE", "LLM_OLLAMA_KEY", "LLM_OLLAMA_MODEL")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise SystemExit(f"missing LLM configuration keys: {', '.join(missing)}")


def _validate_model(model: str) -> None:
    if model.strip().lower().split(":", 1)[0] != "deepseek-v4-flash":
        raise SystemExit("LLM_OLLAMA_MODEL must select deepseek-v4-flash")


def _parse_aware_datetime(value: str, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"{name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise SystemExit(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"cannot load {label}: {path}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"{label} root must be an object")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise SystemExit(f"cannot hash artifact: {path}") from exc
    return digest.hexdigest()


def _enforce_cache_limit(path: Path, maximum_mib: float) -> None:
    if path.exists() and path.stat().st_size > maximum_mib * 1024 * 1024:
        raise SystemExit(f"LLM cache exceeds configured {maximum_mib:g} MiB limit: {path}")


def _check_disk_space(paths: tuple[Path, ...], *, minimum_free_mib: float) -> None:
    checked: set[Path] = set()
    for path in paths:
        existing = path.resolve()
        while not existing.exists() and existing != existing.parent:
            existing = existing.parent
        device = Path(existing)
        if device in checked:
            continue
        checked.add(device)
        free_mib = shutil.disk_usage(device).free / 1024 / 1024
        if free_mib < minimum_free_mib:
            raise SystemExit(
                f"free space below configured reserve: {free_mib:.1f} MiB < "
                f"{minimum_free_mib:.1f} MiB at {device}"
            )


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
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
