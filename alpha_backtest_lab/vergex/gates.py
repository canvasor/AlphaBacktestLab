from __future__ import annotations

from typing import Any

from .external_market import verified_external_symbols


MARKET_DATA_POLICY = {
    "mode": "captured_prompt_only",
    "external_backfill": False,
    "external_audit_required": False,
}


def evaluate_candidate_gate(
    *,
    candidate: str,
    account: dict[str, Any],
    policy: dict[str, Any],
    prompt_data_gate: dict[str, Any],
    external_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if candidate not in {"code", "llm"}:
        raise ValueError("candidate must be code or llm")
    metrics = account.get("metrics")
    if not isinstance(metrics, dict):
        raise ValueError(f"{candidate} account has no metrics")
    profit_factor = metrics.get("profit_factor")
    prompt_data_passed = prompt_data_gate.get("passed") is True
    checks = {
        "minimum_trades": int(metrics["trade_count"]) >= 30,
        "positive_return": float(metrics["total_return_pct"]) > 0,
        "profit_factor": (
            profit_factor is None and float(metrics["net_pnl"]) > 0
        )
        or (profit_factor is not None and float(profit_factor) >= 1.1),
        "max_drawdown": float(metrics["max_drawdown_pct"]) <= 10,
        "cost_2x_positive": float(metrics["stress_2x_cost_return_pct"]) > 0,
        "prompt_market_data": prompt_data_passed,
    }
    if candidate == "llm":
        valid = int(policy.get("valid_responses", 0))
        decisions = int(
            policy.get(
                "provider_eligible_decisions", policy.get("decision_requests", 0)
            )
        )
        checks["llm_validity"] = valid / decisions >= 0.98 if decisions else False

    trades = account.get("trades")
    traded_symbols = (
        sorted(
            {
                str(trade.get("symbol")).upper()
                for trade in trades
                if isinstance(trade, dict) and trade.get("symbol")
            }
        )
        if isinstance(trades, list)
        else []
    )
    verified_symbols = verified_external_symbols(external_audit)
    external_report_usable = bool(
        external_audit
        and external_audit.get("gate", {}).get(
            "integrity_passed", external_audit.get("gate", {}).get("passed")
        )
    )
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "market_data": {
            "passed": prompt_data_passed,
            **MARKET_DATA_POLICY,
            "missing_data_policy": "leave_missing_and_skip_unavailable_signals",
            "data_gate": prompt_data_gate,
        },
        "external_market_diagnostic": {
            "required_for_gate": False,
            "provided": external_audit is not None,
            "report_usable": external_report_usable,
            "report_all_symbols_passed": bool(
                external_audit and external_audit.get("gate", {}).get("passed")
            ),
            "traded_symbols": traded_symbols,
            "verified_symbols": sorted(verified_symbols),
            "missing_symbols": sorted(set(traded_symbols) - verified_symbols),
        },
    }


def single_candidate_selection(candidate: str, gate: dict[str, Any]) -> dict[str, Any]:
    passed = gate.get("passed") is True
    return {
        "candidate": candidate,
        "gate": gate,
        "deployment_allowed": passed,
        "market_data_policy": dict(MARKET_DATA_POLICY),
        "action": "eligible_for_paper_trading" if passed else "remain_in_research_mode",
    }


__all__ = [
    "MARKET_DATA_POLICY",
    "evaluate_candidate_gate",
    "single_candidate_selection",
]
