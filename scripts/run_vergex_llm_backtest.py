#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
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
from alpha_backtest_lab.vergex.frozen import (
    FrozenReportError,
    load_frozen_walkforward_report,
)
from alpha_backtest_lab.vergex.gates import (
    MARKET_DATA_POLICY,
    evaluate_candidate_gate,
    single_candidate_selection,
)
from alpha_backtest_lab.vergex.llm import (
    VERGEX_LLM_STRATEGY_V1,
    VERGEX_LLM_STRATEGY_V3,
    VERGEX_LLM_STRATEGY_VERSIONS,
    VergexLlmConfig,
    VergexLlmPolicy,
)
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.sampling import (
    STATIC_CANDIDATE_SELECTION_EXPANSION,
    STATIC_CANDIDATE_SELECTION_STRATIFIED,
    STATIC_CANDIDATE_PROBE_V1_VERSION,
    STATIC_CANDIDATE_PROBE_V2_VERSION,
    StaticCandidateDecisionSelector,
)
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.postfreeze import (
    add_postfreeze_arguments, resolve_postfreeze, validate_llm_candidate, postfreeze_data_gate, frozen_llm_run,
)
from alpha_backtest_lab.vergex.strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
)
from alpha_backtest_lab.vergex.walkforward import account_config


T = TypeVar("T")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a Vergex LLM-only counterfactual on a frozen walk-forward OOS window."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument(
        "--agent",
        required=True,
        choices=("ai500", "Nexus", "hugeincrease", "highoi", "static"),
    )
    parser.add_argument("--walkforward-report", required=True)
    add_postfreeze_arguments(parser)
    parser.add_argument("--external-audit")
    research = parser.add_mutually_exclusive_group()
    research.add_argument(
        "--research-full-history",
        action="store_true",
        help=(
            "Replay the frozen version allowlist from development_start through "
            "oos_end. Results are always research-only and cannot pass deployment gate."
        ),
    )
    research.add_argument(
        "--research-development-only",
        action="store_true",
        help=(
            "Replay development_start through oos_start without reading frozen OOS. "
            "Results are always research-only and cannot pass deployment gate."
        ),
    )
    sampling = parser.add_mutually_exclusive_group()
    sampling.add_argument(
        "--research-stratified",
        action="store_true",
        help=(
            "Within development-only research, update all sequential market/account state but "
            "call the LLM only at max-decisions evenly spaced time anchors."
        ),
    )
    sampling.add_argument(
        "--research-static-candidates",
        action="store_true",
        help=(
            "Within development-only Static research, make a bounded first pass that keeps "
            "one range-edge candidate per time stratum, then call the LLM at those times."
        ),
    )
    sampling.add_argument(
        "--research-static-candidates-v2",
        action="store_true",
        help=(
            "Within development-only Static research, select prompt-aligned 12/24/48h "
            "range candidates with EMA regime and reversal confirmations."
        ),
    )
    sampling.add_argument(
        "--research-static-candidates-v2-expansion",
        action="store_true",
        help=(
            "Within development-only Static v3 research, select up to 50 evenly spaced "
            "quantiles from the complete prompt-aligned candidate sequence."
        ),
    )
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-decisions", type=int, default=10)
    parser.add_argument("--max-provider-calls", type=int, default=10)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--recent-decision-bars", type=int, default=6)
    parser.add_argument("--max-estimated-prompt-tokens", type=int, default=10_000)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--llm-thinking-mode", choices=("disabled", "enabled"), default="disabled")
    parser.add_argument(
        "--llm-strategy-version",
        choices=VERGEX_LLM_STRATEGY_VERSIONS,
        default=VERGEX_LLM_STRATEGY_V1,
    )
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--cache", default="/tmp/vergex_llm_counterfactual_cache.sqlite")
    parser.add_argument("--max-cache-mib", type=float, default=50.0)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--execute-llm", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--include-equity-curve", action="store_true")
    parser.add_argument("--output")
    parser.add_argument("--comparison-code-report")
    parser.add_argument("--comparison-output")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    _require_ollama_config()
    source = VergexRequestSource(args.db, agent_name=args.agent, batch_size=args.batch_size)
    try:
        frozen = load_frozen_walkforward_report(
            args.walkforward_report, source=source, agent=args.agent
        )
    except FrozenReportError as exc:
        raise SystemExit(str(exc)) from exc
    profile = get_agent_profile(args.agent)
    window = resolve_postfreeze(args, frozen) or _resolve_window(
        frozen,
        research_full_history=args.research_full_history,
        research_development_only=args.research_development_only,
    )
    replay_versions = window.get("versions", frozen["versions"])
    expected_requests = (
        int(source.range_coverage(start=window["start"], end=window["end"])["request_count"])
        if window["kind"] == "post_freeze_research" else None
    )
    if window["kind"] == "post_freeze_research" and args.agent != "ai500":
        raise SystemExit("HugeIncrease LLM is paused; post-freeze LLM supports AI500 only")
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
    if (
        args.research_static_candidates
        or args.research_static_candidates_v2
        or args.research_static_candidates_v2_expansion
    ):
        if not isinstance(strategy, StaticRangeStrategyConfig):
            raise SystemExit("Static candidate sampling requires the static strategy")
        probe_version = (
            STATIC_CANDIDATE_PROBE_V2_VERSION
            if args.research_static_candidates_v2
            or args.research_static_candidates_v2_expansion
            else STATIC_CANDIDATE_PROBE_V1_VERSION
        )
        decision_selector = StaticCandidateDecisionSelector.from_requests(
            _with_progress(
                source.iter_requests(start=window["start"], end=window["end"]),
                every=args.progress_every,
                label="candidate scan",
            ),
            start=str(window["start"]),
            end=str(window["end"]),
            sample_count=args.max_decisions,
            allowed_system_prompt_sha256=tuple(replay_versions),
            profile=profile,
            strategy_config=strategy,
            max_bars_per_series=args.max_bars_per_series,
            probe_version=probe_version,
            selection_mode=(
                STATIC_CANDIDATE_SELECTION_EXPANSION
                if args.research_static_candidates_v2_expansion
                else STATIC_CANDIDATE_SELECTION_STRATIFIED
            ),
        )
    elif args.research_stratified:
        decision_selector = TimeStratifiedDecisionSelector.from_window(
            str(window["start"]), str(window["end"]), args.max_decisions
        )
    else:
        decision_selector = None
    llm_config = VergexLlmConfig(
        strategy_version=args.llm_strategy_version,
        atr_stop_multiple=float(
            getattr(
                strategy,
                "atr_stop_multiple",
                getattr(strategy, "stop_atr_buffer", 1.0),
            )
        ),
        reward_risk=float(
            getattr(
                strategy,
                "reward_risk",
                getattr(strategy, "minimum_reward_risk", 2.0),
            )
        ),
        risk_fraction=strategy.risk_fraction,
        risk_sizing_buffer=strategy.risk_sizing_buffer,
        max_notional_fraction=strategy.max_notional_fraction,
        range_lookback=(
            strategy.range_lookback
            if isinstance(strategy, StaticRangeStrategyConfig)
            else None
        ),
    )
    if window["kind"] == "post_freeze_research":
        llm_config = replace(llm_config, tool_protocol_version=frozen_llm_run(window)["llm_config"]["tool_protocol_version"])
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
    if window["kind"] == "post_freeze_research":
        candidate_policy = VergexLlmPolicy(profile, provider, config=llm_config, max_provider_calls=args.max_provider_calls)
        validate_llm_candidate(args, window, account=account, strategy=strategy,
                               policy=candidate_policy, model=provider.model)
    if args.preflight:
        summary = {
            "provider": provider.config_summary(),
            "model_identity_gate": model_gate,
            "agent": args.agent,
            "walkforward_report": args.walkforward_report,
            "window": window,
            "decision_sampling": _decision_sampling_report(
                decision_selector, args.max_decisions
            ),
            "llm_strategy_version": args.llm_strategy_version,
            "oos_start": frozen["split"]["oos_start"],
            "oos_end": frozen["split"]["oos_end"],
            "versions": frozen["versions"],
            "prompt_data_gate": frozen["data_gate"],
            "database_validation": frozen["_database_validation"],
            "market_data_policy": dict(MARKET_DATA_POLICY),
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
        if args.output:
            write_json_artifact(Path(args.output), summary)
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
        focus_resolver=(
            decision_selector.focus_at
            if args.llm_strategy_version == VERGEX_LLM_STRATEGY_V3
            and isinstance(decision_selector, StaticCandidateDecisionSelector)
            else None
        ),
    )
    policies = {"llm": llm_policy}
    requests = _with_progress(
        source.iter_requests(
            start=window["start"],
            end=window["end"],
        ),
        every=args.progress_every,
        label="replay scan",
    )
    try:
        result = run_vergex_counterfactual(
            requests,
            profile=profile,
            policies=policies,
            account_config=account,
            allowed_system_prompt_sha256=tuple(replay_versions),
            max_bars_per_series=args.max_bars_per_series,
            max_decisions=args.max_decisions,
            decision_selector=decision_selector,
            drain_after_decision_limit=decision_selector is not None,
        )
    finally:
        cache.close()
    _enforce_cache_limit(cache_path, args.max_cache_mib)
    body = result.to_dict(args.include_equity_curve)
    prompt_data_gate = _prompt_data_gate_for_window(
        body["data"],
        frozen_versions=tuple(replay_versions),
        frozen_gate=frozen["data_gate"],
        deployment_eligible=bool(window["deployment_eligible"]),
    )
    if expected_requests is not None:
        prompt_data_gate = postfreeze_data_gate(
            prompt_data_gate, body["data"], versions=replay_versions,
            expected_requests=expected_requests, policies=body["policies"],
        )
    gate = evaluate_candidate_gate(
        candidate="llm",
        account=body["accounts"]["llm"],
        policy=body["policies"]["llm"],
        prompt_data_gate=prompt_data_gate,
        external_audit=external_audit,
    )
    if not window["deployment_eligible"]:
        gate = _force_research_only_gate(gate)
    selection = single_candidate_selection("llm", gate)
    report = {
        "schema_version": 1,
        "run": {
            "engine": (
                "vergex_llm_research_counterfactual_v1"
                if not window["deployment_eligible"]
                else "vergex_llm_counterfactual_v1"
            ),
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "agent": args.agent,
            "mode": "llm",
            "window": window,
            "decision_sampling": _decision_sampling_report(
                decision_selector, args.max_decisions
            ),
            "provider": provider.name,
            "model": provider.model,
            "model_identity_gate": model_gate,
            "llm_thinking_mode": args.llm_thinking_mode,
            "llm_strategy_version": args.llm_strategy_version,
            "max_output_tokens": args.max_output_tokens,
            "max_estimated_prompt_tokens": args.max_estimated_prompt_tokens,
            "max_decisions": args.max_decisions,
            "max_provider_calls": args.max_provider_calls,
            "drain_after_decision_limit": decision_selector is not None,
            "source_db_mode": "read-only/query-only; keyset body batches <= 8",
            "walkforward_report": args.walkforward_report,
            "external_audit": args.external_audit,
            "database_metadata_sha256": frozen["run"]["database_metadata_sha256"],
            "observed_database_metadata_sha256": frozen["_database_validation"][
                "observed_database_metadata_sha256"
            ],
            "database_validation": frozen["_database_validation"],
            "prompt_data_gate_source": (
                "frozen_oos" if window["deployment_eligible"] else "observed_run_window"
            ),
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
    if args.comparison_code_report:
        from scripts.compare_vergex_reports import compare_reports
        code = json.loads(Path(args.comparison_code_report).read_text())
        comparison = compare_reports(code, report, code_report=args.comparison_code_report, llm_report=args.output)
        write_json_artifact(args.comparison_output, comparison)
        print(f"comparison output: {args.comparison_output}", flush=True)
    return 0


def _strategy_config(agent: str, parameters: dict[str, Any]):
    if agent == "ai500":
        return Ai500StrategyConfig(**parameters)
    if agent == "Nexus":
        return NexusStrategyConfig(**parameters)
    if agent == "hugeincrease":
        return HugeIncreaseStrategyConfig(**parameters)
    if agent == "highoi":
        return HighOiStrategyConfig(**parameters)
    if agent == "static":
        return StaticRangeStrategyConfig(**parameters)
    raise ValueError(f"unsupported Vergex LLM agent: {agent}")


@dataclass
class TimeStratifiedDecisionSelector:
    anchors: tuple[datetime, ...]
    _next_index: int = field(default=0, init=False)
    _missed_anchors: int = field(default=0, init=False)
    _selected_at: list[datetime] = field(default_factory=list, init=False)

    @classmethod
    def from_window(
        cls, start: str, end: str, sample_count: int
    ) -> "TimeStratifiedDecisionSelector":
        start_at = datetime.fromisoformat(start)
        end_at = datetime.fromisoformat(end)
        if sample_count < 1 or end_at <= start_at:
            raise ValueError("stratified sampling requires a positive window and sample count")
        step = (end_at - start_at) / sample_count
        return cls(
            tuple(start_at + step / 2 + step * index for index in range(sample_count))
        )

    def __call__(self, market_time: datetime) -> bool:
        if self._next_index >= len(self.anchors):
            return False
        while (
            self._next_index + 1 < len(self.anchors)
            and market_time >= self.anchors[self._next_index + 1]
        ):
            self._next_index += 1
            self._missed_anchors += 1
        if market_time < self.anchors[self._next_index]:
            return False
        self._selected_at.append(market_time)
        self._next_index += 1
        return True

    def report(self) -> dict[str, object]:
        return {
            "mode": "time_stratified_development",
            "anchor_alignment": "stratum_midpoint_first_decision_at_or_after",
            "requested_decisions": len(self.anchors),
            "anchors": [value.isoformat() for value in self.anchors],
            "selected_at": [value.isoformat() for value in self._selected_at],
            "selected_decisions": len(self._selected_at),
            "missed_anchors": self._missed_anchors,
        }


def _decision_sampling_report(
    selector: TimeStratifiedDecisionSelector | StaticCandidateDecisionSelector | None,
    requested_decisions: int,
) -> dict[str, object]:
    if selector is not None:
        return selector.report()
    return {
        "mode": "sequential_first_decisions",
        "requested_decisions": requested_decisions,
    }


def _resolve_window(
    frozen: dict[str, Any],
    *,
    research_full_history: bool,
    research_development_only: bool = False,
) -> dict[str, Any]:
    split = frozen["split"]
    if research_full_history:
        start = split.get("development_start")
        if not isinstance(start, str) or not start:
            raise SystemExit(
                "walk-forward report has no development_start for research"
            )
        return {
            "kind": "full_history_research",
            "start": start,
            "end": str(split["oos_end"]),
            "deployment_eligible": False,
        }
    if research_development_only:
        start = split.get("development_start")
        end = split.get("development_end")
        if not isinstance(start, str) or not start:
            raise SystemExit(
                "walk-forward report has no development_start for research"
            )
        if not isinstance(end, str) or not end:
            raise SystemExit(
                "walk-forward report has no development_end for isolated research"
            )
        return {
            "kind": "development_research",
            "start": start,
            "end": end,
            "deployment_eligible": False,
        }
    return {
        "kind": "frozen_oos",
        "start": str(split["oos_start"]),
        "end": str(split["oos_end"]),
        "deployment_eligible": True,
    }


def _force_research_only_gate(gate: dict[str, Any]) -> dict[str, Any]:
    checks = {**gate["checks"], "frozen_oos_window": False}
    return {
        **gate,
        "passed": False,
        "checks": checks,
        "research_only": True,
        "diagnostic_checks_without_window_passed": all(gate["checks"].values()),
    }


def _prompt_data_gate_for_window(
    data: dict[str, Any],
    *,
    frozen_versions: tuple[str, ...],
    frozen_gate: dict[str, Any],
    deployment_eligible: bool,
) -> dict[str, Any]:
    if deployment_eligible:
        return frozen_gate
    records = data.get("versions", {})
    seen = sum(
        int(records.get(version, {}).get("requests_seen", 0))
        for version in frozen_versions
    )
    accepted = sum(
        int(records.get(version, {}).get("requests_accepted", 0))
        for version in frozen_versions
    )
    ratio = accepted / seen if seen else 0.0
    checks = {"requests_present": seen > 0, "parse_ratio": ratio >= 0.98}
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "accepted_requests": accepted,
        "selected_version_requests": seen,
        "parse_ratio": ratio,
        "minimum_parse_ratio": 0.98,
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
            database_metadata_sha256=frozen["run"]["database_metadata_sha256"],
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
    if bool(getattr(args, "comparison_code_report", None)) != bool(getattr(args, "comparison_output", None)):
        raise SystemExit("comparison requires both code report and output")
    if getattr(args, "comparison_output", None) and (Path(args.comparison_output).exists() or Path(args.comparison_output).resolve() in {Path(p).resolve() for p in (args.output, args.comparison_code_report, args.db, args.cache) if p}):
        raise SystemExit("comparison output must be a new independent path")
    if args.max_decisions < 1 or args.max_provider_calls < 0:
        raise SystemExit("decision count must be positive and provider budget cannot be negative")
    if args.max_estimated_prompt_tokens < 1 or args.max_output_tokens < 1:
        raise SystemExit("token limits must be positive")
    if not 1 <= args.recent_decision_bars <= 12:
        raise SystemExit("--recent-decision-bars must be between 1 and 12")
    if args.max_cache_mib <= 0:
        raise SystemExit("--max-cache-mib must be positive")
    candidate_sampling = (
        args.research_static_candidates
        or args.research_static_candidates_v2
        or args.research_static_candidates_v2_expansion
    )
    if (args.research_stratified or candidate_sampling) and not args.research_development_only:
        raise SystemExit(
            "research sampling requires --research-development-only"
        )
    if candidate_sampling and args.agent != "static":
        raise SystemExit("Static candidate sampling requires --agent static")
    if args.research_static_candidates_v2_expansion and not (
        args.llm_strategy_version == VERGEX_LLM_STRATEGY_V3
        and 30 <= args.max_decisions <= 50
    ):
        raise SystemExit(
            "Static candidate expansion requires LLM strategy v3 and 30-50 decisions"
        )
    if args.llm_strategy_version == VERGEX_LLM_STRATEGY_V3 and not (
        args.agent == "static"
        and args.research_development_only
        and (
            args.research_static_candidates_v2
            or args.research_static_candidates_v2_expansion
        )
    ):
        raise SystemExit(
            f"{VERGEX_LLM_STRATEGY_V3} requires development-only Static candidate v2 sampling"
        )


def _enforce_cache_limit(path: Path, maximum_mib: float) -> None:
    if path.exists() and path.stat().st_size > maximum_mib * 1024 * 1024:
        raise SystemExit(f"LLM cache exceeds configured {maximum_mib:g} MiB limit: {path}")


def _with_progress(
    items: Iterable[T], *, every: int, label: str = "request scan"
) -> Iterator[T]:
    for index, item in enumerate(items, 1):
        if every > 0 and index % every == 0:
            print(
                f"{label}: processed {index} bounded request bodies",
                file=sys.stderr,
                flush=True,
            )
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
