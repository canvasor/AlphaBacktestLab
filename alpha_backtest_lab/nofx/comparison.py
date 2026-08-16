from __future__ import annotations

import hashlib
from typing import Any

from .external_market import NOFX_CANDIDATE_SYMBOLS


class ComparisonReportError(ValueError):
    pass


def compare_accounts(
    account_reports: dict[str, dict[str, Any]],
    policy_stats: dict[str, dict[str, Any]],
    *,
    minimum_trades: int = 30,
    minimum_profit_factor: float = 1.1,
    maximum_drawdown_pct: float = 10.0,
) -> dict[str, Any]:
    evaluations: dict[str, dict[str, Any]] = {}
    for name, report in account_reports.items():
        metrics = report["metrics"]
        trade_count = int(metrics["trade_count"])
        total_return = float(metrics["total_return_pct"])
        drawdown = float(metrics["max_drawdown_pct"])
        stress_return = float(metrics["stress_2x_cost_return_pct"])
        profit_factor = metrics["profit_factor"]
        profit_factor_ok = (
            float(profit_factor) >= minimum_profit_factor
            if profit_factor is not None
            else trade_count >= minimum_trades and total_return > 0
        )
        gates: dict[str, bool] = {
            "minimum_trades": trade_count >= minimum_trades,
            "positive_return": total_return > 0,
            "profit_factor": profit_factor_ok,
            "maximum_drawdown": drawdown <= maximum_drawdown_pct,
            "positive_under_2x_cost": stress_return > 0,
        }
        if name == "llm":
            stats = policy_stats.get(name, {})
            valid = int(stats.get("valid_responses", 0))
            invalid = int(stats.get("invalid_responses", 0))
            total = valid + invalid
            gates["llm_validity_rate"] = total > 0 and valid / total >= 0.98
        passed = all(gates.values())
        evaluations[name] = {
            "passed": passed,
            "gates": gates,
            "selection_score": round(total_return - 0.5 * drawdown, 6),
        }

    winner, reason = _select_winner(evaluations)
    return {
        "winner": winner,
        "reason": reason,
        "evaluations": evaluations,
        "thresholds": {
            "minimum_trades": minimum_trades,
            "minimum_profit_factor": minimum_profit_factor,
            "maximum_drawdown_pct": maximum_drawdown_pct,
            "minimum_llm_validity_rate": 0.98,
        },
    }


def compare_counterfactual_reports(
    code_report: dict[str, Any],
    llm_report: dict[str, Any],
    external_audit: dict[str, Any],
) -> dict[str, Any]:
    """Combines bounded reports only after proving their timelines are identical."""

    _require_mode(code_report, "code")
    _require_mode(llm_report, "llm")
    for name, report in (("code", code_report), ("llm", llm_report)):
        if report.get("stopped_reason"):
            raise ComparisonReportError(f"{name} report stopped before completion")
        if int(report.get("data", {}).get("parse_errors", 0)) != 0:
            raise ComparisonReportError(f"{name} report contains parse errors")

    run_keys = (
        "engine",
        "split_ratio",
        "split_at",
        "effective_start",
        "effective_end",
        "max_decisions",
        "strategy_config",
        "account_config",
    )
    mismatches = [
        key
        for key in run_keys
        if code_report["run"].get(key) != llm_report["run"].get(key)
    ]
    code_cadence = _normalize_cadence(code_report["run"].get("decision_cadence"))
    llm_cadence = _normalize_cadence(llm_report["run"].get("decision_cadence"))
    if code_cadence != llm_cadence:
        mismatches.append("decision_cadence")

    data_keys = (
        "requests_seen",
        "requests_parsed",
        "decision_requests",
        "last_decision_request_id",
    )
    mismatches.extend(
        f"data.{key}"
        for key in data_keys
        if code_report["data"].get(key) != llm_report["data"].get(key)
    )
    if mismatches:
        raise ComparisonReportError(
            f"counterfactual timelines differ: {', '.join(sorted(set(mismatches)))}"
        )

    expected = code_report["run"].get("max_decisions")
    actual = int(code_report["data"].get("decision_requests", 0))
    if actual < 1:
        raise ComparisonReportError("comparison sample contains no decisions")
    if expected is not None and (int(expected) < 1 or actual != int(expected)):
        raise ComparisonReportError(
            f"comparison sample is incomplete: {actual} of {expected} decisions"
        )
    code_timeline_hash = _decision_timeline_hash(code_report, "code", actual)
    llm_timeline_hash = _decision_timeline_hash(llm_report, "llm", actual)
    if code_timeline_hash != llm_timeline_hash:
        raise ComparisonReportError("counterfactual decision request sequences differ")
    external_gate = external_audit.get("gate", {})
    if external_gate.get("scope") != "exactly_mapped_symbols":
        raise ComparisonReportError("external audit has an invalid or missing scope")
    supported_symbols = external_audit.get("supported_symbols")
    unsupported_symbols = external_audit.get("unsupported_symbols")
    if not isinstance(supported_symbols, list) or not isinstance(unsupported_symbols, list):
        raise ComparisonReportError(
            "external audit must declare supported_symbols and unsupported_symbols"
        )
    external_split = external_audit.get("run", {}).get("request_split_at")
    if external_split != code_report["run"].get("split_at"):
        raise ComparisonReportError("external audit uses a different OOS split")
    if external_audit.get("prompt_stream", {}).get("parse_errors") != 0:
        raise ComparisonReportError("external audit contains prompt parse errors")

    account_reports = {
        "code": code_report["accounts"]["code"],
        "llm": llm_report["accounts"]["llm"],
    }
    policy_stats = {
        "code": code_report.get("policies", {}).get("code", {}),
        "llm": llm_report.get("policies", {}).get("llm", {}),
    }
    comparison = compare_accounts(account_reports, policy_stats)
    llm_evidence = _llm_evidence_gate(llm_report, actual)
    comparison["evaluations"]["llm"]["gates"]["provider_evidence"] = llm_evidence[
        "passed"
    ]
    comparison["evaluations"]["llm"]["passed"] = all(
        comparison["evaluations"]["llm"]["gates"].values()
    )
    comparison["winner"], comparison["reason"] = _select_winner(
        comparison["evaluations"]
    )
    price_consistency_passed = external_gate.get("passed") is True
    supported_set = {str(symbol).upper() for symbol in supported_symbols}
    unsupported_set = {str(symbol).upper() for symbol in unsupported_symbols}
    expected_universe = set(NOFX_CANDIDATE_SYMBOLS)
    declared_universe = supported_set | unsupported_set
    full_universe_verified = (
        not unsupported_set
        and not (supported_set & unsupported_set)
        and declared_universe == expected_universe
    )
    external_deployment_passed = price_consistency_passed and full_universe_verified
    if comparison["winner"] and not external_deployment_passed:
        comparison["winner"] = None
        comparison["reason"] = "independent market-data deployment prerequisite did not pass"

    descriptive_leader = max(
        comparison["evaluations"],
        key=lambda name: (
            comparison["evaluations"][name]["selection_score"],
            name == "code",
        ),
    )
    winner = comparison["winner"]
    return {
        "timeline": {
            "matched": True,
            "decision_cadence": code_cadence,
            "requests_seen": code_report["data"]["requests_seen"],
            "requests_parsed": code_report["data"]["requests_parsed"],
            "decision_requests": actual,
            "last_decision_request_id": code_report["data"]["last_decision_request_id"],
            "decision_request_ids_hash_algorithm": "sha256-request-id-lines-v1",
            "decision_request_ids_sha256": code_timeline_hash,
            "split_at": code_report["run"]["split_at"],
        },
        "accounts": {
            name: {"metrics": report["metrics"]}
            for name, report in account_reports.items()
        },
        "policy_stats": {
            "code": _policy_summary(policy_stats["code"]),
            "llm": _policy_summary(policy_stats["llm"]),
        },
        "llm_provider_evidence": llm_evidence,
        "independent_market_data": {
            "price_consistency_passed": price_consistency_passed,
            "full_universe_verified": full_universe_verified,
            "deployment_prerequisite_passed": external_deployment_passed,
            "scope": external_gate.get("scope"),
            "source": external_audit.get("source"),
            "supported_symbols": external_audit.get("supported_symbols", []),
            "unsupported_symbols": unsupported_symbols,
            "expected_symbols": list(NOFX_CANDIDATE_SYMBOLS),
        },
        "comparison": comparison,
        "decision": {
            "deployment_winner": winner,
            "descriptive_leader": descriptive_leader,
            "action": (
                f"eligible_for_continuous_simulation:{winner}"
                if winner
                else "remain_in_research_mode"
            ),
            "descriptive_leader_is_deployable": bool(
                comparison["evaluations"][descriptive_leader]["passed"]
                and external_deployment_passed
            ),
        },
    }


def _require_mode(report: dict[str, Any], expected: str) -> None:
    try:
        mode = report["run"]["mode"]
        report["data"]
        report["accounts"][expected]
    except (KeyError, TypeError) as exc:
        raise ComparisonReportError(f"invalid {expected} counterfactual report") from exc
    if mode != expected:
        raise ComparisonReportError(f"expected {expected} report, got mode={mode!r}")


def _select_winner(
    evaluations: dict[str, dict[str, Any]],
) -> tuple[str | None, str]:
    eligible = [name for name, evaluation in evaluations.items() if evaluation["passed"]]
    if not eligible:
        return None, "no mode passed every deployment gate"
    if len(eligible) == 1:
        return eligible[0], f"only {eligible[0]} passed every deployment gate"
    ranked = sorted(
        eligible,
        key=lambda name: (
            evaluations[name]["selection_score"],
            name == "code",
        ),
        reverse=True,
    )
    return ranked[0], "highest return-minus-half-drawdown score; code wins an exact tie"


def _decision_timeline_hash(
    report: dict[str, Any], mode: str, expected_count: int
) -> str:
    data = report.get("data", {})
    algorithm = data.get("decision_request_ids_hash_algorithm")
    recorded = data.get("decision_request_ids_sha256")
    if recorded is not None and algorithm != "sha256-request-id-lines-v1":
        raise ComparisonReportError(f"{mode} report uses an unsupported timeline hash")
    if recorded is not None and (
        not isinstance(recorded, str)
        or len(recorded) != 64
        or any(character not in "0123456789abcdef" for character in recorded)
    ):
        raise ComparisonReportError(f"{mode} report has an invalid timeline hash")

    samples = report.get("policies", {}).get(mode, {}).get("decision_samples")
    derived = None
    if isinstance(samples, list) and len(samples) == expected_count:
        request_ids: list[int] = []
        for sample in samples:
            request_id = sample.get("request_id") if isinstance(sample, dict) else None
            if isinstance(request_id, bool) or not isinstance(request_id, int) or request_id < 1:
                raise ComparisonReportError(f"{mode} report has invalid decision samples")
            request_ids.append(request_id)
        if request_ids != sorted(set(request_ids)):
            raise ComparisonReportError(f"{mode} decision request IDs are not increasing")
        derived = _hash_request_ids(request_ids)

    if recorded is not None and derived is not None and recorded != derived:
        raise ComparisonReportError(f"{mode} timeline evidence is internally inconsistent")
    result = recorded or derived
    if result is None:
        raise ComparisonReportError(f"{mode} report lacks exact decision timeline evidence")
    return result


def _hash_request_ids(request_ids: list[int]) -> str:
    digest = hashlib.sha256()
    for request_id in request_ids:
        digest.update(f"{request_id}\n".encode("ascii"))
    return digest.hexdigest()


def _normalize_cadence(value: object) -> str:
    aliases = {
        "new-15m": "new-15m",
        "first request observing a newly completed 15m candle": "new-15m",
        "utc-daily": "utc-daily",
    }
    normalized = aliases.get(value)
    if normalized is None:
        raise ComparisonReportError(f"unrecognized decision cadence: {value!r}")
    return normalized


def _llm_evidence_gate(report: dict[str, Any], expected_decisions: int) -> dict[str, Any]:
    policy = report.get("policies", {}).get("llm", {})
    usage = policy.get("usage", {})
    valid = int(policy.get("valid_responses", 0))
    invalid = int(policy.get("invalid_responses", 0))
    evaluated = valid + invalid
    validity_rate = valid / evaluated if evaluated else 0.0
    token_limit = report.get("run", {}).get("max_estimated_prompt_tokens")
    max_estimated = policy.get("max_estimated_prompt_tokens")
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    finish_stops = int(policy.get("finish_reason_stop", 0))
    finish_lengths = int(policy.get("finish_reason_length", 0))
    provider = report.get("run", {}).get("provider")
    checks = {
        "recognized_provider": provider in {"openai-compatible", "ollama-cloud"},
        "completed_decisions": (
            int(policy.get("decision_requests", 0)) == expected_decisions
            and evaluated == expected_decisions
        ),
        "validity_rate": validity_rate >= 0.98,
        "no_recorded_errors": not policy.get("errors"),
        "complete_finish_reasons": finish_stops + finish_lengths == expected_decisions,
        "no_length_truncation": finish_lengths == 0,
        "estimated_prompt_tokens": (
            isinstance(token_limit, int)
            and token_limit > 0
            and isinstance(max_estimated, int)
            and 0 < max_estimated <= token_limit
        ),
        "positive_token_telemetry": (
            isinstance(prompt_tokens, int)
            and prompt_tokens > 0
            and isinstance(completion_tokens, int)
            and completion_tokens > 0
        ),
    }
    if provider == "ollama-cloud":
        checks["complete_provider_telemetry"] = (
            int(usage.get("complete_responses", 0)) == expected_decisions
        )
    if report.get("run", {}).get("llm_thinking_mode") == "disabled":
        checks["no_unexpected_thinking"] = int(usage.get("thinking_responses", 0)) == 0
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "validity_rate": round(validity_rate, 6),
        "evaluated_responses": evaluated,
    }


def _policy_summary(stats: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "provider",
        "decision_requests",
        "valid_responses",
        "invalid_responses",
        "actions",
        "usage",
        "max_estimated_prompt_tokens",
        "provider_calls",
        "cache_hits",
        "open_long",
        "open_short",
        "wait",
        "skipped_while_busy",
    )
    return {key: stats[key] for key in keep if key in stats}
