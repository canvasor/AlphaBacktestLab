from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from .dataset import MarketDataset
from .models import Candle
from .strategy import EntrySignal, StrategyConfig


@dataclass(frozen=True)
class ExecutionConfig:
    initial_equity: float = 10_000.0
    fee_bps: float = 5.5
    slippage_bps: float = 2.0


@dataclass
class Position:
    symbol: str
    side: str
    entry_at: datetime
    entry_price: float
    quantity: float
    stop_loss: float
    take_profit: float
    entry_fee: float
    bars_held: int = 0


@dataclass(frozen=True)
class Trade:
    symbol: str
    side: str
    entry_at: datetime
    exit_at: datetime
    entry_price: float
    exit_price: float
    quantity: float
    gross_pnl: float
    fees: float
    net_pnl: float
    return_pct: float
    bars_held: int
    exit_reason: str


@dataclass(frozen=True)
class BacktestResult:
    metrics: dict[str, float | int | str | None]
    trades: tuple[Trade, ...]
    equity_curve: tuple[tuple[datetime, float], ...]

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, object]:
        result: dict[str, object] = {
            "metrics": self.metrics,
            "trades": [_serialize_trade(trade) for trade in self.trades],
        }
        if include_equity_curve:
            result["equity_curve"] = [
                {"timestamp": timestamp.isoformat(), "equity": equity}
                for timestamp, equity in self.equity_curve
            ]
        return result


def run_backtest(
    dataset: MarketDataset,
    signals: tuple[EntrySignal, ...],
    *,
    strategy_config: StrategyConfig | None = None,
    execution_config: ExecutionConfig | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> BacktestResult:
    strategy_config = strategy_config or StrategyConfig()
    execution_config = execution_config or ExecutionConfig()
    bars_by_time: dict[datetime, dict[str, Candle]] = defaultdict(dict)
    for symbol in dataset.symbols:
        for candle in dataset.series(symbol, "15m"):
            if start and candle.timestamp < start:
                continue
            if end and candle.timestamp >= end:
                continue
            bars_by_time[candle.timestamp][symbol] = candle
    timestamps = sorted(bars_by_time)
    eligible_signals = [
        signal for signal in signals
        if (start is None or signal.signal_at >= start) and (end is None or signal.signal_at < end)
    ]
    signal_index = 0

    cash = execution_config.initial_equity
    position: Position | None = None
    pending: EntrySignal | None = None
    trades: list[Trade] = []
    equity_curve: list[tuple[datetime, float]] = []
    trades_per_day: dict[str, int] = defaultdict(int)
    consecutive_losses = 0
    last_price: dict[str, float] = {}
    last_bar_time: dict[str, datetime] = {}
    previous_day: str | None = None

    for timestamp in timestamps:
        current_day = timestamp.date().isoformat()
        if previous_day is not None and current_day != previous_day:
            consecutive_losses = 0
        previous_day = current_day
        bars = bars_by_time[timestamp]
        for symbol, candle in bars.items():
            last_bar_time[symbol] = timestamp
            last_price[symbol] = candle.close

        available: list[EntrySignal] = []

        if pending and timestamp - pending.signal_at > timedelta(minutes=strategy_config.max_entry_delay_minutes):
            pending = None
        while signal_index < len(eligible_signals) and eligible_signals[signal_index].signal_at <= timestamp:
            available.append(eligible_signals[signal_index])
            signal_index += 1
        if position is None and pending is None and available:
            pending = max(available, key=lambda signal: signal.score)

        if pending and position is None and pending.symbol in bars and timestamp >= pending.signal_at:
            day = timestamp.date().isoformat()
            if trades_per_day[day] < strategy_config.max_trades_per_day and consecutive_losses < 2:
                position, entry_cost = _open_position(
                    pending,
                    bars[pending.symbol],
                    cash,
                    strategy_config,
                    execution_config,
                )
                cash -= entry_cost
                trades_per_day[day] += 1
            pending = None

        if position and position.symbol not in bars:
            last_seen = last_bar_time.get(position.symbol)
            if last_seen and timestamp - last_seen > timedelta(minutes=strategy_config.max_position_data_gap_minutes):
                trade, cash_change = _close_position(
                    position,
                    timestamp,
                    last_price[position.symbol],
                    "data_gap_exit",
                    execution_config,
                )
                cash += cash_change
                trades.append(trade)
                consecutive_losses = consecutive_losses + 1 if trade.net_pnl < 0 else 0
                position = None

        if position and position.symbol in bars:
            candle = bars[position.symbol]
            position.bars_held += 1
            exit_price, reason = _bar_exit(position, candle, strategy_config.max_holding_bars)
            if exit_price is not None:
                trade, cash_change = _close_position(
                    position,
                    candle.timestamp,
                    exit_price,
                    reason,
                    execution_config,
                )
                cash += cash_change
                trades.append(trade)
                consecutive_losses = consecutive_losses + 1 if trade.net_pnl < 0 else 0
                position = None

        mark = cash
        if position:
            price = last_price.get(position.symbol, position.entry_price)
            direction = 1.0 if position.side == "long" else -1.0
            mark += (price - position.entry_price) * position.quantity * direction
        equity_curve.append((timestamp, mark))

    if position and timestamps:
        exit_at = timestamps[-1]
        exit_price = last_price.get(position.symbol, position.entry_price)
        trade, cash_change = _close_position(position, exit_at, exit_price, "end_of_data", execution_config)
        cash += cash_change
        trades.append(trade)
        equity_curve.append((exit_at, cash))

    return BacktestResult(
        metrics=_metrics(execution_config.initial_equity, cash, trades, equity_curve),
        trades=tuple(trades),
        equity_curve=tuple(equity_curve),
    )


def _open_position(
    signal: EntrySignal,
    candle: Candle,
    equity: float,
    strategy: StrategyConfig,
    execution: ExecutionConfig,
) -> tuple[Position, float]:
    slippage = execution.slippage_bps / 10_000.0
    entry_price = candle.open * (1.0 + slippage if signal.side == "long" else 1.0 - slippage)
    stop_distance = (
        entry_price * signal.stop_distance_fraction
        if signal.stop_distance_fraction is not None
        else max(signal.atr * strategy.atr_stop_multiple, entry_price * 0.003)
    )
    risk_budget = equity * strategy.risk_fraction
    reward_risk = signal.reward_risk if signal.reward_risk is not None else strategy.reward_risk
    notional_fraction = (
        min(strategy.max_notional_fraction, signal.notional_fraction)
        if signal.notional_fraction is not None
        else strategy.max_notional_fraction
    )
    quantity = min(risk_budget / stop_distance, equity * notional_fraction / entry_price)
    if signal.side == "long":
        stop_loss = entry_price - stop_distance
        take_profit = entry_price + stop_distance * reward_risk
    else:
        stop_loss = entry_price + stop_distance
        take_profit = entry_price - stop_distance * reward_risk
    entry_fee = entry_price * quantity * execution.fee_bps / 10_000.0
    return (
        Position(
            symbol=signal.symbol,
            side=signal.side,
            entry_at=candle.timestamp,
            entry_price=entry_price,
            quantity=quantity,
            stop_loss=stop_loss,
            take_profit=take_profit,
            entry_fee=entry_fee,
        ),
        entry_fee,
    )


def _bar_exit(position: Position, candle: Candle, max_holding_bars: int) -> tuple[float | None, str]:
    if position.side == "long":
        stop_hit = candle.low <= position.stop_loss
        target_hit = candle.high >= position.take_profit
    else:
        stop_hit = candle.high >= position.stop_loss
        target_hit = candle.low <= position.take_profit
    if stop_hit:
        return position.stop_loss, "stop_loss"
    if target_hit:
        return position.take_profit, "take_profit"
    if position.bars_held >= max_holding_bars:
        return candle.close, "time_exit"
    return None, ""


def _close_position(
    position: Position,
    exit_at: datetime,
    raw_exit_price: float,
    reason: str,
    execution: ExecutionConfig,
) -> tuple[Trade, float]:
    slippage = execution.slippage_bps / 10_000.0
    exit_price = raw_exit_price * (1.0 - slippage if position.side == "long" else 1.0 + slippage)
    direction = 1.0 if position.side == "long" else -1.0
    gross = (exit_price - position.entry_price) * position.quantity * direction
    exit_fee = exit_price * position.quantity * execution.fee_bps / 10_000.0
    fees = position.entry_fee + exit_fee
    net = gross - fees
    notional = position.entry_price * position.quantity
    trade = Trade(
        symbol=position.symbol,
        side=position.side,
        entry_at=position.entry_at,
        exit_at=exit_at,
        entry_price=position.entry_price,
        exit_price=exit_price,
        quantity=position.quantity,
        gross_pnl=gross,
        fees=fees,
        net_pnl=net,
        return_pct=(net / notional * 100.0) if notional else 0.0,
        bars_held=position.bars_held,
        exit_reason=reason,
    )
    return trade, gross - exit_fee


def _metrics(
    initial_equity: float,
    final_equity: float,
    trades: list[Trade],
    equity_curve: list[tuple[datetime, float]],
) -> dict[str, float | int | str | None]:
    wins = [trade for trade in trades if trade.net_pnl > 0]
    losses = [trade for trade in trades if trade.net_pnl < 0]
    gross_profit = sum(trade.net_pnl for trade in wins)
    gross_loss = -sum(trade.net_pnl for trade in losses)
    peak = initial_equity
    max_drawdown = 0.0
    returns: list[float] = []
    previous = initial_equity
    for _timestamp, equity in equity_curve:
        peak = max(peak, equity)
        if peak:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
        if previous > 0:
            returns.append(equity / previous - 1.0)
        previous = equity
    sharpe = None
    if returns:
        mean = sum(returns) / len(returns)
        variance = sum((value - mean) ** 2 for value in returns) / len(returns)
        if variance > 0:
            sharpe = mean / math.sqrt(variance) * math.sqrt(365 * 96)
    return {
        "initial_equity": round(initial_equity, 6),
        "final_equity": round(final_equity, 6),
        "total_return_pct": round((final_equity / initial_equity - 1.0) * 100.0, 6),
        "max_drawdown_pct": round(max_drawdown * 100.0, 6),
        "sharpe_15m_annualized": round(sharpe, 6) if sharpe is not None else None,
        "trade_count": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 6) if trades else 0.0,
        "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else None,
        "net_pnl": round(final_equity - initial_equity, 6),
        "fees": round(sum(trade.fees for trade in trades), 6),
        "first_bar": equity_curve[0][0].isoformat() if equity_curve else None,
        "last_bar": equity_curve[-1][0].isoformat() if equity_curve else None,
    }


def _serialize_trade(trade: Trade) -> dict[str, object]:
    result = asdict(trade)
    result["entry_at"] = trade.entry_at.isoformat()
    result["exit_at"] = trade.exit_at.isoformat()
    return result
