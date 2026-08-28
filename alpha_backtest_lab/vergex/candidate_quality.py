from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


FOCUS_REPORT_SCHEMA_VERSION = 1
DEFAULT_MAXIMUM_UNVERIFIABLE_EXIT_RATIO = 0.10
UNVERIFIABLE_EXIT_REASONS = frozenset({"data_gap_exit", "end_of_data"})


class CandidateQualityError(ValueError):
    pass


def build_focus_candidate_report(
    *,
    ai500_development: dict[str, Any],
    ai500_forward: dict[str, Any],
    hugeincrease_walkforward: dict[str, Any],
    source_reports: dict[str, str],
    maximum_unverifiable_exit_ratio: float = (
        DEFAULT_MAXIMUM_UNVERIFIABLE_EXIT_RATIO
    ),
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Audit the two retained Vergex candidates without replaying source data."""
    if not 0 <= maximum_unverifiable_exit_ratio <= 1:
        raise ValueError("maximum unverifiable exit ratio must be between 0 and 1")
    _validate_sources(source_reports)

    ai_run = _require_agent_report(ai500_development, agent="ai500", label="AI500")
    forward_run = _require_agent_report(
        ai500_forward, agent="ai500", label="AI500 forward"
    )
    huge_run = _require_agent_report(
        hugeincrease_walkforward,
        agent="hugeincrease",
        label="HugeIncrease walk-forward",
    )

    ai_account = _nested_dict(ai500_development, "accounts", "llm")
    ai_metrics = _nested_dict(ai_account, "metrics")
    ai_policy = _nested_dict(ai500_development, "policies", "llm")
    ai_exit_reasons = _exit_reasons_from_trades(ai_account.get("trades"))
    ai_quality = _trade_quality(
        metrics=ai_metrics,
        exit_reasons=ai_exit_reasons,
        maximum_ratio=maximum_unverifiable_exit_ratio,
    )
    ai_trade_diagnostics = _trade_diagnostics(ai_account["trades"])
    ai_robustness_checks = {
        "minimum_positive_quartiles": (
            ai_trade_diagnostics["positive_quartiles"] >= 3
        ),
        "latest_quartile_positive": ai_trade_diagnostics[
            "chronological_quartiles"
        ][-1]["positive"],
        "symbol_concentration": (
            ai_trade_diagnostics["largest_positive_symbol_share_of_net_pnl"]
            is not None
            and ai_trade_diagnostics[
                "largest_positive_symbol_share_of_net_pnl"
            ]
            <= 0.50
        ),
    }
    valid_responses = _nonnegative_int(ai_policy.get("valid_responses"), "valid responses")
    invalid_responses = _nonnegative_int(
        ai_policy.get("invalid_responses"), "invalid responses"
    )
    response_count = valid_responses + invalid_responses
    validity_rate = valid_responses / response_count if response_count else None

    forward_data = _nested_dict(ai500_forward, "data")
    forward_requests = _nonnegative_int(
        forward_data.get("requests_seen", 0), "forward requests"
    )
    forward_status = (
        "collecting_independent_forward_evidence"
        if forward_requests
        else "waiting_for_new_snapshot_data"
    )

    validation = _nested_dict(
        hugeincrease_walkforward, "aggregate_validation", "baseline"
    )
    validation_quality = _trade_quality(
        metrics=validation,
        exit_reasons=_string_int_dict(validation.get("exit_reasons"), "exit reasons"),
        maximum_ratio=maximum_unverifiable_exit_ratio,
    )
    oos_metrics = _nested_dict(hugeincrease_walkforward, "oos", "scenarios", "baseline")
    oos_exit_reasons = {"data_gap_exit": _nonnegative_int(
        oos_metrics.get("data_gap_exits", 0), "OOS data-gap exits"
    )}
    oos_quality = _trade_quality(
        metrics=oos_metrics,
        exit_reasons=oos_exit_reasons,
        maximum_ratio=maximum_unverifiable_exit_ratio,
    )
    huge_fold_quality = _hugeincrease_fold_quality(
        hugeincrease_walkforward.get("folds"),
        maximum_ratio=maximum_unverifiable_exit_ratio,
    )
    huge_continuity_passed = validation_quality["passed"] and oos_quality["passed"]

    timestamp = generated_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise ValueError("generated_at must include a timezone")
    return {
        "schema_version": FOCUS_REPORT_SCHEMA_VERSION,
        "generated_at": timestamp.astimezone(timezone.utc).isoformat(),
        "engine": "vergex_focus_candidate_quality_v1",
        "source_reports": dict(sorted(source_reports.items())),
        "thresholds": {
            "maximum_unverifiable_exit_ratio": maximum_unverifiable_exit_ratio,
            "unverifiable_exit_reasons": sorted(UNVERIFIABLE_EXIT_REASONS),
            "minimum_llm_validity": 0.98,
            "minimum_positive_chronological_quartiles": 3,
            "require_latest_quartile_positive": True,
            "maximum_largest_positive_symbol_share_of_net_pnl": 0.50,
        },
        "active_candidates": {
            "ai500": {
                "rank": 1,
                "primary_mode": "llm",
                "development": {
                    "window": ai_run.get("window"),
                    "model": ai_run.get("model"),
                    "metrics": _metric_summary(ai_metrics),
                    "llm_responses": {
                        "valid": valid_responses,
                        "invalid": invalid_responses,
                        "validity_rate": _rounded(validity_rate),
                        "passed": validity_rate is not None and validity_rate >= 0.98,
                    },
                    "trade_quality": ai_quality,
                    "trade_diagnostics": ai_trade_diagnostics,
                    "robustness_gate": {
                        "passed": all(ai_robustness_checks.values()),
                        "checks": ai_robustness_checks,
                    },
                    "independent_evidence": False,
                },
                "forward": {
                    "forward_start": forward_run.get("forward_start"),
                    "generated_at": forward_run.get("generated_at"),
                    "requests_seen": forward_requests,
                    "first_market_at": forward_data.get("first_market_at"),
                    "last_market_at": forward_data.get("last_market_at"),
                    "status": forward_status,
                    "real_order_execution": forward_run.get("real_order_execution") is True,
                },
                "status": forward_status,
                "deployment_allowed": False,
            },
            "hugeincrease": {
                "rank": 2,
                "primary_mode": "code",
                "walkforward": {
                    "database_metadata_sha256": huge_run.get(
                        "database_metadata_sha256"
                    ),
                    "metrics": _validation_summary(validation),
                    "trade_quality": validation_quality,
                    "fold_trade_quality": huge_fold_quality,
                },
                "frozen_oos": {
                    "metrics": _metric_summary(oos_metrics),
                    "trade_quality": oos_quality,
                },
                "status": (
                    "ready_for_new_snapshot_validation"
                    if huge_continuity_passed
                    else "blocked_by_unverifiable_exits"
                ),
                "llm_research": "paused",
                "deployment_allowed": False,
            },
        },
        "paused_candidates": {
            "Nexus": "lower historical risk-adjusted performance",
            "highoi": "lower historical risk-adjusted performance",
            "static": "expanded LLM research failed return and cost gates",
        },
        "selection": {
            "ordered_agents": ["ai500", "hugeincrease"],
            "deployment_allowed": False,
            "action": "collect_new_snapshot_evidence",
            "next_evidence": {
                "ai500": "append-only requests after the frozen forward start",
                "hugeincrease": (
                    "post-freeze code replay with no more than 10% "
                    "unverifiable exits"
                ),
            },
        },
    }


def _trade_quality(
    *,
    metrics: dict[str, Any],
    exit_reasons: dict[str, int],
    maximum_ratio: float,
) -> dict[str, Any]:
    trades = _nonnegative_int(metrics.get("trade_count"), "trade count")
    unverifiable = sum(exit_reasons.get(reason, 0) for reason in UNVERIFIABLE_EXIT_REASONS)
    if unverifiable > trades:
        raise CandidateQualityError("unverifiable exit count exceeds trade count")
    ratio = unverifiable / trades if trades else None
    return {
        "trade_count": trades,
        "exit_reasons": dict(sorted(exit_reasons.items())),
        "unverifiable_exit_count": unverifiable,
        "verifiable_exit_count": trades - unverifiable,
        "unverifiable_exit_ratio": _rounded(ratio),
        "maximum_unverifiable_exit_ratio": maximum_ratio,
        "passed": ratio is not None and ratio <= maximum_ratio,
    }


def _trade_diagnostics(value: Any) -> dict[str, Any]:
    if not isinstance(value, list) or not value:
        raise CandidateQualityError("development trades are missing")
    trades = sorted(value, key=lambda trade: str(trade.get("entry_at", "")))
    by_symbol: dict[str, dict[str, float | int]] = {}
    quartiles: list[dict[str, Any]] = []
    for index in range(4):
        start = len(trades) * index // 4
        end = len(trades) * (index + 1) // 4
        quartile_trades = trades[start:end]
        pnls = [_trade_pnl(trade) for trade in quartile_trades]
        quartiles.append(
            {
                "quartile": index + 1,
                "first_entry_at": quartile_trades[0].get("entry_at"),
                "last_entry_at": quartile_trades[-1].get("entry_at"),
                "trade_count": len(quartile_trades),
                "net_pnl": round(sum(pnls), 8),
                "profit_factor": _profit_factor(pnls),
                "positive": sum(pnls) > 0,
            }
        )
    for trade in trades:
        symbol = trade.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            raise CandidateQualityError("development trade symbol is invalid")
        values = by_symbol.setdefault(symbol, {"trade_count": 0, "net_pnl": 0.0})
        values["trade_count"] = int(values["trade_count"]) + 1
        values["net_pnl"] = float(values["net_pnl"]) + _trade_pnl(trade)
    ranked_symbols = sorted(
        (
            {
                "symbol": symbol,
                "trade_count": int(values["trade_count"]),
                "net_pnl": round(float(values["net_pnl"]), 8),
            }
            for symbol, values in by_symbol.items()
        ),
        key=lambda item: (-abs(float(item["net_pnl"])), str(item["symbol"])),
    )
    total_pnl = sum(_trade_pnl(trade) for trade in trades)
    top_positive_pnl = max(
        (float(item["net_pnl"]) for item in ranked_symbols), default=0.0
    )
    return {
        "chronological_quartiles": quartiles,
        "positive_quartiles": sum(item["positive"] for item in quartiles),
        "unique_symbols": len(by_symbol),
        "largest_positive_symbol_share_of_net_pnl": (
            round(top_positive_pnl / total_pnl, 8) if total_pnl > 0 else None
        ),
        "top_symbols_by_absolute_pnl": ranked_symbols[:10],
    }


def _hugeincrease_fold_quality(
    value: Any, *, maximum_ratio: float
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise CandidateQualityError("HugeIncrease walk-forward folds are missing")
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise CandidateQualityError("HugeIncrease walk-forward fold is invalid")
        window = item.get("window")
        scenarios = item.get("validation_scenarios")
        if not isinstance(window, dict) or not isinstance(scenarios, dict):
            raise CandidateQualityError("HugeIncrease walk-forward fold sections are missing")
        baseline = scenarios.get("baseline")
        if not isinstance(baseline, dict):
            raise CandidateQualityError("HugeIncrease fold baseline is missing")
        quality = _trade_quality(
            metrics=baseline,
            exit_reasons={
                "data_gap_exit": _nonnegative_int(
                    baseline.get("data_gap_exits", 0), "fold data-gap exits"
                )
            },
            maximum_ratio=maximum_ratio,
        )
        result.append(
            {
                "fold": window.get("fold"),
                "validation_start": window.get("validation_start"),
                "validation_end": window.get("validation_end"),
                "total_return_pct": baseline.get("total_return_pct"),
                "profit_factor": baseline.get("profit_factor"),
                "minimum_unverifiable_exit_ratio": quality[
                    "unverifiable_exit_ratio"
                ],
                "continuity_passed": quality["passed"],
            }
        )
    return result


def _trade_pnl(trade: Any) -> float:
    if not isinstance(trade, dict):
        raise CandidateQualityError("development trade is invalid")
    value = trade.get("net_pnl")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CandidateQualityError("development trade net PnL is invalid")
    return float(value)


def _profit_factor(pnls: list[float]) -> float | None:
    gross_wins = sum(value for value in pnls if value > 0)
    gross_losses = -sum(value for value in pnls if value < 0)
    return round(gross_wins / gross_losses, 8) if gross_losses else None


def _metric_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    names = (
        "trade_count",
        "total_return_pct",
        "profit_factor",
        "max_drawdown_pct",
        "stress_2x_cost_return_pct",
    )
    return {name: metrics.get(name) for name in names}


def _validation_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    names = (
        "fold_count",
        "trade_count",
        "compounded_return_pct",
        "profit_factor",
        "worst_fold_drawdown_pct",
        "positive_folds",
    )
    return {name: metrics.get(name) for name in names}


def _exit_reasons_from_trades(value: Any) -> dict[str, int]:
    if not isinstance(value, list):
        raise CandidateQualityError("AI500 development trades are missing")
    counts: dict[str, int] = {}
    for trade in value:
        if not isinstance(trade, dict) or not isinstance(trade.get("exit_reason"), str):
            raise CandidateQualityError("AI500 development trade exit reason is invalid")
        reason = trade["exit_reason"]
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _require_agent_report(
    report: dict[str, Any], *, agent: str, label: str
) -> dict[str, Any]:
    if report.get("schema_version") != 1:
        raise CandidateQualityError(f"unsupported {label} report")
    run = report.get("run")
    if not isinstance(run, dict) or run.get("agent") != agent:
        raise CandidateQualityError(f"{label} report agent mismatch")
    return run


def _nested_dict(value: dict[str, Any], *path: str) -> dict[str, Any]:
    current: Any = value
    for name in path:
        if not isinstance(current, dict) or not isinstance(current.get(name), dict):
            raise CandidateQualityError(f"missing report object: {'.'.join(path)}")
        current = current[name]
    return current


def _string_int_dict(value: Any, label: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise CandidateQualityError(f"{label} are missing")
    result: dict[str, int] = {}
    for key, count in value.items():
        if not isinstance(key, str):
            raise CandidateQualityError(f"{label} contain an invalid key")
        result[key] = _nonnegative_int(count, f"{label} count")
    return result


def _nonnegative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CandidateQualityError(f"{label} must be a non-negative integer")
    return value


def _validate_sources(value: dict[str, str]) -> None:
    required = {"ai500_development", "ai500_forward", "hugeincrease_walkforward"}
    if set(value) != required or any(not item for item in value.values()):
        raise CandidateQualityError("source report paths are incomplete")


def _rounded(value: float | None) -> float | None:
    return round(value, 8) if value is not None else None


__all__ = [
    "CandidateQualityError",
    "DEFAULT_MAXIMUM_UNVERIFIABLE_EXIT_RATIO",
    "build_focus_candidate_report",
]
