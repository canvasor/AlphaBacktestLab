from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Iterable

from .account import PortfolioAccount, PortfolioConfig, PortfolioTrade
from .models import AgentProfile
from .strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
    VergexCodePolicy,
)

StrategyConfig = (
    Ai500StrategyConfig
    | NexusStrategyConfig
    | HugeIncreaseStrategyConfig
    | HighOiStrategyConfig
    | StaticRangeStrategyConfig
)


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
class WalkForwardSplit:
    windows: tuple[WalkForwardWindow, ...]
    development_start: datetime
    development_end: datetime
    oos_start: datetime
    oos_end: datetime
    embargo_hours: int

    def to_dict(self) -> dict[str, object]:
        return {
            "development_start": self.development_start.isoformat(),
            "development_end": self.development_end.isoformat(),
            "oos_start": self.oos_start.isoformat(),
            "oos_end": self.oos_end.isoformat(),
            "embargo_hours": self.embargo_hours,
            "windows": [window.to_dict() for window in self.windows],
        }


@dataclass(frozen=True)
class ExecutionScenario:
    fee_bps: float
    slippage_bps: float
    execution_delay_bars: int

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


def build_walkforward_split(
    first_at: datetime,
    last_at: datetime,
    *,
    train_days: int = 21,
    validation_days: int = 8,
    folds: int = 4,
    oos_days: int = 8,
    embargo_hours: int,
) -> WalkForwardSplit:
    if min(train_days, validation_days, folds, oos_days, embargo_hours) < 1:
        raise ValueError("walk-forward durations and folds must be positive")
    end = last_at + timedelta(microseconds=1)
    embargo = timedelta(hours=embargo_hours)
    oos_start = end - timedelta(days=oos_days)
    development_end = oos_start - embargo
    first_validation = development_end - timedelta(days=validation_days * folds)
    windows = []
    for index in range(folds):
        validation_start = first_validation + timedelta(days=index * validation_days)
        validation_end = validation_start + timedelta(days=validation_days)
        train_end = validation_start - embargo
        train_start = train_end - timedelta(days=train_days)
        if train_start < first_at:
            raise ValueError("data coverage is too short for requested windows, embargo, and OOS")
        windows.append(
            WalkForwardWindow(
                fold=index + 1,
                train_start=train_start,
                train_end=train_end,
                validation_start=validation_start,
                validation_end=validation_end,
            )
        )
    return WalkForwardSplit(
        windows=tuple(windows),
        development_start=first_at,
        development_end=development_end,
        oos_start=oos_start,
        oos_end=end,
        embargo_hours=embargo_hours,
    )


def strategy_candidates(agent_name: str) -> dict[str, StrategyConfig]:
    if agent_name == "ai500":
        return {
            "balanced": Ai500StrategyConfig(),
            "strict": Ai500StrategyConfig(
                rsi_overbought=75,
                rsi_oversold=25,
                volume_ratio=1.75,
                wick_body_ratio=2.5,
                atr_stop_multiple=1.0,
            ),
            "sensitive": Ai500StrategyConfig(
                rsi_overbought=68,
                rsi_oversold=32,
                volume_ratio=1.3,
                wick_body_ratio=1.5,
            ),
        }
    if agent_name == "Nexus":
        return {
            "atr_0_8": NexusStrategyConfig(atr_stop_multiple=0.8),
            "atr_1_0": NexusStrategyConfig(atr_stop_multiple=1.0),
            "atr_1_2": NexusStrategyConfig(atr_stop_multiple=1.2),
        }
    if agent_name == "hugeincrease":
        return {
            "balanced": HugeIncreaseStrategyConfig(),
            "selective": HugeIncreaseStrategyConfig(
                trend_gap_min_pct=0.4,
                pullback_atr_multiple=0.5,
                range_rsi_low=30,
                range_rsi_high=70,
                range_edge_fraction=0.2,
                volume_ratio=1.2,
                atr_stop_multiple=1.2,
            ),
            "sensitive": HugeIncreaseStrategyConfig(
                trend_gap_min_pct=0.15,
                pullback_atr_multiple=1.0,
                range_rsi_low=40,
                range_rsi_high=60,
                range_edge_fraction=0.3,
                volume_ratio=0.8,
                require_volume=False,
            ),
        }
    if agent_name == "highoi":
        return {
            "balanced": HighOiStrategyConfig(),
            "selective": HighOiStrategyConfig(
                trend_gap_min_pct=0.35,
                pullback_atr_multiple=0.5,
                minimum_signal_flow_usd=5_000_000.0,
                volume_ratio=1.1,
                require_volume=True,
            ),
            "sensitive": HighOiStrategyConfig(
                trend_gap_min_pct=0.1,
                pullback_atr_multiple=1.0,
                minimum_signal_flow_usd=250_000.0,
            ),
        }
    if agent_name == "static":
        return {
            "balanced": StaticRangeStrategyConfig(),
            "selective": StaticRangeStrategyConfig(
                range_lookback=36,
                range_edge_fraction=0.2,
                maximum_ema_gap_pct=0.5,
                maximum_ema_slope_pct=0.12,
                rsi_low=30.0,
                rsi_high=70.0,
                wick_body_ratio=2.5,
                stop_atr_buffer=0.35,
            ),
            "sensitive": StaticRangeStrategyConfig(
                range_lookback=18,
                range_edge_fraction=0.3,
                maximum_ema_gap_pct=1.0,
                maximum_ema_slope_pct=0.35,
                rsi_low=40.0,
                rsi_high=60.0,
                wick_body_ratio=1.5,
                stop_atr_buffer=0.2,
                require_atr_contraction=False,
            ),
        }
    raise ValueError(f"unsupported Vergex agent: {agent_name}")


def ablation_configs(config: StrategyConfig) -> dict[str, StrategyConfig]:
    if isinstance(config, Ai500StrategyConfig):
        return {
            "without_rsi": replace(config, use_rsi=False),
            "without_volume_wick": replace(config, use_volume_wick=False),
            "without_bollinger": replace(config, use_bollinger=False),
            "without_positioning": replace(config, use_positioning=False),
        }
    if isinstance(config, HugeIncreaseStrategyConfig):
        return {
            "without_trend": replace(config, use_trend=False),
            "without_range": replace(config, use_range=False),
            "without_volume": replace(config, require_volume=False),
        }
    if isinstance(config, HighOiStrategyConfig):
        return {
            "without_signal_flow": replace(config, use_signal_flow=False),
            "require_oi_confirmation": replace(config, require_oi_confirmation=True),
            "require_volume_confirmation": replace(config, require_volume=True),
        }
    if isinstance(config, StaticRangeStrategyConfig):
        return {
            "without_range_regime": replace(config, require_range_regime=False),
            "without_atr_contraction": replace(config, require_atr_contraction=False),
            "without_positioning": replace(config, use_positioning=False),
        }
    return {
        "without_bullish_candle": replace(config, require_bullish_candle=False),
        "without_price_above_ema": replace(config, require_price_above_ema=False),
        "without_ema_slope": replace(config, require_ema_rising=False),
    }


def execution_scenarios() -> dict[str, ExecutionScenario]:
    return {
        "baseline": ExecutionScenario(5.5, 2.0, 0),
        "cost_2x": ExecutionScenario(11.0, 4.0, 0),
        "delay_1": ExecutionScenario(5.5, 2.0, 1),
        "cost_2x_delay_2": ExecutionScenario(11.0, 4.0, 2),
    }


def make_policy(profile: AgentProfile, config: StrategyConfig) -> VergexCodePolicy:
    if isinstance(config, Ai500StrategyConfig):
        return VergexCodePolicy(profile, ai500_config=config)
    if isinstance(config, NexusStrategyConfig):
        return VergexCodePolicy(profile, nexus_config=config)
    if isinstance(config, HugeIncreaseStrategyConfig):
        return VergexCodePolicy(profile, hugeincrease_config=config)
    if isinstance(config, HighOiStrategyConfig):
        return VergexCodePolicy(profile, highoi_config=config)
    if isinstance(config, StaticRangeStrategyConfig):
        return VergexCodePolicy(profile, static_config=config)
    raise TypeError(f"unsupported Vergex strategy config: {type(config).__name__}")


def account_config(
    profile: AgentProfile,
    strategy: StrategyConfig,
    scenario: ExecutionScenario | None = None,
    *,
    initial_equity: float = 10_000,
) -> PortfolioConfig:
    scenario = scenario or execution_scenarios()["baseline"]
    return PortfolioConfig(
        initial_equity=initial_equity,
        fee_bps=scenario.fee_bps,
        slippage_bps=scenario.slippage_bps,
        risk_fraction=strategy.risk_fraction,
        max_account_leverage=profile.max_account_leverage,
        max_position_leverage=profile.max_position_leverage,
        execution_timeframe=profile.decision_timeframe,
        execution_delay_bars=scenario.execution_delay_bars,
        max_position_data_gap_minutes=(
            60 if profile.decision_timeframe == "15m" else 30
        ),
    )


def select_training_candidate(
    accounts: dict[str, PortfolioAccount],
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
        objective = float(values["total_return_pct"]) - 0.5 * float(
            values["max_drawdown_pct"]
        )
        profit_factor = values["profit_factor"]
        pf_score = float(profit_factor) if profit_factor is not None else (
            1_000_000.0 if float(values["net_pnl"]) > 0 else 0.0
        )
        return (
            objective,
            pf_score,
            -float(values["turnover_multiple"]),
            int(values["trade_count"]),
            name,
        )

    selected = max(pool, key=rank)
    return selected, {
        "selected": selected,
        "selection_gate_passed": selected in eligible_names,
        "minimum_training_trades": minimum_trades,
        "eligible_candidates": sorted(eligible_names),
        "objective": "total_return_pct - 0.5 * max_drawdown_pct; PF/turnover tie-break",
        "metrics": metrics,
    }


def aggregate_validation(
    accounts: Iterable[PortfolioAccount],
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
    grouped_pnl: Counter[tuple[int, str]] = Counter()
    trades: list[PortfolioTrade] = []
    for index, account in enumerate(account_list):
        for trade in account.trades:
            grouped_pnl[(index, trade.position_id)] += trade.net_pnl
            trades.append(trade)
    position_pnl = list(grouped_pnl.values())
    gross_wins = sum(value for value in position_pnl if value > 0)
    gross_losses = -sum(value for value in position_pnl if value < 0)
    net_pnl = sum(position_pnl)
    profit_factor = gross_wins / gross_losses if gross_losses else None
    compounded = 1.0
    for metrics in fold_metrics:
        compounded *= 1.0 + float(metrics["total_return_pct"]) / 100.0
    positive_folds = sum(float(metrics["total_return_pct"]) > 0 for metrics in fold_metrics)
    worst_drawdown = max(float(metrics["max_drawdown_pct"]) for metrics in fold_metrics)
    checks = {
        "trade_count": len(position_pnl) >= minimum_trades,
        "positive_return": compounded > 1.0,
        "profit_factor": _profit_factor_pass(profit_factor, net_pnl, minimum_profit_factor),
        "max_drawdown": worst_drawdown <= maximum_drawdown_pct,
        "positive_folds": positive_folds >= minimum_positive_folds,
    }
    return {
        "fold_count": len(account_list),
        "trade_count": len(position_pnl),
        "compounded_return_pct": round((compounded - 1.0) * 100, 8),
        "net_pnl_sum": round(net_pnl, 8),
        "profit_factor": round(profit_factor, 8) if profit_factor is not None else None,
        "worst_fold_drawdown_pct": round(worst_drawdown, 8),
        "positive_folds": positive_folds,
        "win_rate_pct": round(
            sum(value > 0 for value in position_pnl) / len(position_pnl) * 100, 8
        )
        if position_pnl
        else None,
        "expectancy": round(net_pnl / len(position_pnl), 8) if position_pnl else None,
        "turnover_multiple_sum": round(
            sum(float(metrics["turnover_multiple"]) for metrics in fold_metrics), 8
        ),
        "fees": round(sum(float(metrics["fees"]) for metrics in fold_metrics), 8),
        "slippage_cost": round(
            sum(float(metrics["slippage_cost"]) for metrics in fold_metrics), 8
        ),
        "order_rejections": sum(int(metrics["order_rejections"]) for metrics in fold_metrics),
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


def config_dict(config: StrategyConfig) -> dict[str, object]:
    return asdict(config)


def _profit_factor_pass(value: object, net_pnl: float, threshold: float) -> bool:
    return (value is None and net_pnl > 0) or (
        value is not None and float(value) >= threshold
    )
