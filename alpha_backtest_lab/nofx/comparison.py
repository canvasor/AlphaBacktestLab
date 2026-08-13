from __future__ import annotations

from typing import Any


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

    eligible = [name for name, evaluation in evaluations.items() if evaluation["passed"]]
    if not eligible:
        winner = None
        reason = "no mode passed every deployment gate"
    elif len(eligible) == 1:
        winner = eligible[0]
        reason = f"only {winner} passed every deployment gate"
    else:
        ranked = sorted(
            eligible,
            key=lambda name: (
                evaluations[name]["selection_score"],
                name == "code",
            ),
            reverse=True,
        )
        winner = ranked[0]
        reason = "highest return-minus-half-drawdown score; code wins an exact tie"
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
