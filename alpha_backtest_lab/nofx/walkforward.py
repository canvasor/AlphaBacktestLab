from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Iterable

from .account import AccountConfig, SimulatedAccount, SimulatedTrade
from .strategy import StrategyConfig


@dataclass(frozen=True)
class WalkForwardWindow:
    fold: int
    train_start: datetime
    train_end: datetime
    validation_start: datetime
    validation_end: datetime

    def to_dict(self) -> dict[str, int | str]:
        return {
            "fold": self.fold,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "validation_start": self.validation_start.isoformat(),
            "validation_end": self.validation_end.isoformat(),
        }


@dataclass(frozen=True)
class ExecutionScenario:
    fee_bps: float
    slippage_bps: float
    execution_delay_minutes: int

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


def build_walkforward_windows(
    first_at: datetime,
    last_at: datetime,
    *,
    train_days: int = 21,
    validation_days: int = 8,
    folds: int = 4,
) -> tuple[WalkForwardWindow, ...]:
    if train_days < 1 or validation_days < 1 or folds < 2:
        raise ValueError("train_days and validation_days must be positive; folds must be at least 2")
    end = last_at + timedelta(microseconds=1)
    first_validation = end - timedelta(days=validation_days * folds)
    if first_validation - timedelta(days=train_days) < first_at:
        raise ValueError("data coverage is too short for the requested walk-forward windows")
    windows = []
    for index in range(folds):
        validation_start = first_validation + timedelta(days=index * validation_days)
        validation_end = validation_start + timedelta(days=validation_days)
        windows.append(
            WalkForwardWindow(
                fold=index + 1,
                train_start=validation_start - timedelta(days=train_days),
                train_end=validation_start,
                validation_start=validation_start,
                validation_end=validation_end,
            )
        )
    return tuple(windows)


def strategy_candidates() -> dict[str, StrategyConfig]:
    common = {
        "reward_risk": 3.2,
        "risk_fraction": 0.005,
        "max_notional_fraction": 0.5,
        "max_trades_per_day": 1,
    }
    return {
        "strict": StrategyConfig(
            volume_ratio=1.5,
            atr_stop_multiple=0.8,
            minimum_supporting_signals=3,
            **common,
        ),
        "balanced": StrategyConfig(
            volume_ratio=1.25,
            atr_stop_multiple=1.0,
            minimum_supporting_signals=3,
            **common,
        ),
        "confirmation_2": StrategyConfig(
            volume_ratio=1.5,
            atr_stop_multiple=1.0,
            minimum_supporting_signals=2,
            **common,
        ),
    }


def execution_scenarios() -> dict[str, ExecutionScenario]:
    return {
        "baseline": ExecutionScenario(5.5, 2.0, 0),
        "cost_2x": ExecutionScenario(11.0, 4.0, 0),
        "delay_15m": ExecutionScenario(5.5, 2.0, 15),
        "cost_2x_delay_15m": ExecutionScenario(11.0, 4.0, 15),
    }


def account_config(
    strategy: StrategyConfig,
    scenario: ExecutionScenario | None = None,
    *,
    initial_equity: float = 10_000.0,
) -> AccountConfig:
    scenario = scenario or execution_scenarios()["baseline"]
    return AccountConfig(
        initial_equity=initial_equity,
        fee_bps=scenario.fee_bps,
        slippage_bps=scenario.slippage_bps,
        risk_fraction=strategy.risk_fraction,
        max_notional_fraction=strategy.max_notional_fraction,
        max_trades_per_day=strategy.max_trades_per_day,
        max_holding_bars=strategy.max_holding_bars,
        max_entry_delay_minutes=strategy.max_entry_delay_minutes,
        execution_delay_minutes=scenario.execution_delay_minutes,
        max_position_data_gap_minutes=strategy.max_position_data_gap_minutes,
        atr_stop_multiple=strategy.atr_stop_multiple,
        default_reward_risk=strategy.reward_risk,
    )


def select_training_candidate(
    accounts: dict[str, SimulatedAccount],
    *,
    minimum_trades: int = 10,
) -> tuple[str, dict[str, object]]:
    if not accounts:
        raise ValueError("at least one training account is required")
    metrics = {name: account.metrics() for name, account in accounts.items()}

    def eligible(values: dict[str, object]) -> bool:
        return (
            int(values["trade_count"]) >= minimum_trades
            and float(values["total_return_pct"]) > 0
            and _profit_factor_pass(values["profit_factor"], float(values["net_pnl"]), 1.0)
        )

    eligible_names = [name for name, values in metrics.items() if eligible(values)]
    pool = eligible_names or list(metrics)

    def rank(name: str) -> tuple[float, float, float, int, str]:
        values = metrics[name]
        profit_factor = values["profit_factor"]
        pf_score = float(profit_factor) if profit_factor is not None else (
            1_000_000.0 if float(values["net_pnl"]) > 0 else 0.0
        )
        objective = float(values["total_return_pct"]) - 0.5 * float(values["max_drawdown_pct"])
        return (
            objective,
            pf_score,
            float(values["total_return_pct"]),
            int(values["trade_count"]),
            name,
        )

    selected = max(pool, key=rank)
    return selected, {
        "selected": selected,
        "selection_gate_passed": selected in eligible_names,
        "minimum_training_trades": minimum_trades,
        "eligible_candidates": sorted(eligible_names),
        "objective": "total_return_pct - 0.5 * max_drawdown_pct",
        "metrics": metrics,
    }


def aggregate_validation(
    accounts: Iterable[SimulatedAccount],
    *,
    minimum_trades: int = 30,
    minimum_profit_factor: float = 1.1,
    maximum_drawdown_pct: float = 10.0,
    minimum_positive_folds: int = 3,
) -> dict[str, object]:
    account_list = list(accounts)
    if not account_list:
        raise ValueError("at least one validation account is required")
    fold_metrics = [account.metrics() for account in account_list]
    trades = [trade for account in account_list for trade in account.trades]
    compounded = 1.0
    for metrics in fold_metrics:
        compounded *= 1.0 + float(metrics["total_return_pct"]) / 100.0
    wins = sum((trade.net_pnl for trade in trades if trade.net_pnl > 0), 0.0)
    losses = -sum((trade.net_pnl for trade in trades if trade.net_pnl < 0), 0.0)
    profit_factor = wins / losses if losses else None
    net_pnl = sum(trade.net_pnl for trade in trades)
    positive_folds = sum(float(metrics["total_return_pct"]) > 0 for metrics in fold_metrics)
    worst_drawdown = max(float(metrics["max_drawdown_pct"]) for metrics in fold_metrics)
    checks = {
        "trade_count": len(trades) >= minimum_trades,
        "positive_return": compounded > 1.0,
        "profit_factor": _profit_factor_pass(profit_factor, net_pnl, minimum_profit_factor),
        "max_drawdown": worst_drawdown <= maximum_drawdown_pct,
        "positive_folds": positive_folds >= minimum_positive_folds,
    }
    return {
        "fold_count": len(account_list),
        "trade_count": len(trades),
        "compounded_return_pct": round((compounded - 1.0) * 100.0, 6),
        "net_pnl_sum": round(net_pnl, 6),
        "profit_factor": round(profit_factor, 6) if profit_factor is not None else None,
        "worst_fold_drawdown_pct": round(worst_drawdown, 6),
        "positive_folds": positive_folds,
        "exit_reasons": dict(sorted(Counter(trade.exit_reason for trade in trades).items())),
        "gate": {
            "passed": all(checks.values()),
            "checks": checks,
            "thresholds": {
                "minimum_trades": minimum_trades,
                "minimum_profit_factor": minimum_profit_factor,
                "maximum_drawdown_pct": maximum_drawdown_pct,
                "minimum_positive_folds": minimum_positive_folds,
            },
        },
    }


def trade_summary(trades: Iterable[SimulatedTrade]) -> dict[str, object]:
    items = list(trades)
    return {
        "count": len(items),
        "symbols": dict(sorted(Counter(trade.symbol for trade in items).items())),
        "sides": dict(sorted(Counter(trade.side for trade in items).items())),
        "exit_reasons": dict(sorted(Counter(trade.exit_reason for trade in items).items())),
    }


def _profit_factor_pass(value: object, net_pnl: float, threshold: float) -> bool:
    return (value is None and net_pnl > 0) or (value is not None and float(value) >= threshold)
