from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Iterable

from .models import Candle


@dataclass(frozen=True)
class AccountConfig:
    initial_equity: float = 10_000.0
    fee_bps: float = 5.5
    slippage_bps: float = 2.0
    risk_fraction: float = 0.005
    max_notional_fraction: float = 0.5
    max_leverage: float = 2.0
    max_trades_per_day: int = 1
    max_holding_bars: int = 48
    max_entry_delay_minutes: int = 20
    execution_delay_minutes: int = 0
    max_position_data_gap_minutes: int = 60
    consecutive_loss_limit: int = 2
    minimum_reward_risk: float = 3.0
    atr_stop_multiple: float = 0.8
    default_reward_risk: float = 3.2


@dataclass(frozen=True)
class OrderIntent:
    decision_at: datetime
    symbol: str
    action: str
    score: float = 0.0
    reason: str = ""
    leverage: float = 1.0
    position_size_usd: float | None = None
    risk_usd: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    atr: float | None = None
    stop_distance_fraction: float | None = None
    reward_risk: float | None = None
    notional_fraction: float | None = None


@dataclass
class SimulatedPosition:
    symbol: str
    side: str
    entry_at: datetime
    entry_price: float
    quantity: float
    leverage: float
    stop_loss: float
    take_profit: float
    entry_fee: float
    entry_slippage_cost: float
    bars_held: int = 0

    @property
    def notional(self) -> float:
        return self.entry_price * self.quantity

    @property
    def margin_used(self) -> float:
        return self.notional / self.leverage


@dataclass(frozen=True)
class SimulatedTrade:
    symbol: str
    side: str
    entry_at: datetime
    exit_at: datetime
    entry_price: float
    exit_price: float
    quantity: float
    leverage: float
    gross_pnl: float
    fees: float
    slippage_cost: float
    net_pnl: float
    return_pct: float
    bars_held: int
    exit_reason: str


@dataclass(frozen=True)
class AccountSnapshot:
    as_of: datetime
    balance: float
    equity: float
    available_balance: float
    margin_used: float
    unrealized_pnl: float
    realized_pnl: float
    position: SimulatedPosition | None
    mark_price: float | None
    pending_order: OrderIntent | None

    @property
    def has_position(self) -> bool:
        return self.position is not None


class SimulatedAccount:
    """Single-position account driven only by chronologically observed market bars."""

    def __init__(self, config: AccountConfig | None = None) -> None:
        self.config = config or AccountConfig()
        if self.config.initial_equity <= 0:
            raise ValueError("initial_equity must be positive")
        if self.config.execution_delay_minutes < 0:
            raise ValueError("execution_delay_minutes cannot be negative")
        self.balance = self.config.initial_equity
        self.position: SimulatedPosition | None = None
        self.pending_order: OrderIntent | None = None
        self.trades: list[SimulatedTrade] = []
        self.equity_curve: list[tuple[datetime, float]] = []
        self.events: list[dict[str, object]] = []
        self.trades_per_day: dict[str, int] = defaultdict(int)
        self.consecutive_losses = 0
        self._loss_day: str | None = None
        self._last_prices: dict[str, float] = {}
        self._last_market_at: dict[str, datetime] = {}

    def submit(self, intent: OrderIntent) -> bool:
        if intent.action in {"wait", "hold"}:
            return True
        if intent.action not in {"open_long", "open_short", "close_long", "close_short"}:
            return self._reject(intent, "unsupported_action")
        if self.pending_order is not None:
            return self._reject(intent, "pending_order_exists")
        if intent.action.startswith("open_") and self.position is not None:
            return self._reject(intent, "position_exists")
        if intent.action.startswith("close_"):
            expected_side = "long" if intent.action == "close_long" else "short"
            if self.position is None:
                return self._reject(intent, "no_position")
            if self.position.symbol != intent.symbol or self.position.side != expected_side:
                return self._reject(intent, "position_mismatch")
        self.pending_order = intent
        self._event(intent.decision_at, "order_accepted", symbol=intent.symbol, action=intent.action)
        return True

    def advance(
        self,
        *,
        completed_bars: Iterable[Candle],
        current_bars: dict[str, Candle],
        mark_prices: dict[str, float],
        as_of: datetime,
    ) -> AccountSnapshot:
        for candle in sorted(completed_bars, key=lambda item: (item.close_time, item.symbol)):
            if candle.timeframe != "15m":
                continue
            self._maybe_fill(candle)
            if self.position and self.position.symbol == candle.symbol and candle.timestamp >= self.position.entry_at:
                self.position.bars_held += 1
                exit_price, reason = self._bar_exit(self.position, candle)
                if exit_price is not None:
                    self._close(candle.close_time, exit_price, reason)
            self._last_prices[candle.symbol] = candle.close
            self._last_market_at[candle.symbol] = candle.close_time

        for symbol, candle in sorted(current_bars.items()):
            if candle.timeframe != "15m":
                continue
            self._maybe_fill(candle)
            self._last_prices[symbol] = mark_prices.get(symbol, candle.close)
            self._last_market_at[symbol] = as_of

        self._expire_pending(as_of)
        self._close_on_data_gap(as_of)
        for symbol, price in mark_prices.items():
            self._last_prices[symbol] = price
            self._last_market_at[symbol] = as_of
        snapshot = self.snapshot(as_of)
        self.equity_curve.append((as_of, snapshot.equity))
        return snapshot

    def snapshot(self, as_of: datetime) -> AccountSnapshot:
        mark_price = None
        unrealized = 0.0
        margin = 0.0
        if self.position:
            mark_price = self._last_prices.get(self.position.symbol, self.position.entry_price)
            direction = 1.0 if self.position.side == "long" else -1.0
            unrealized = (mark_price - self.position.entry_price) * self.position.quantity * direction
            margin = self.position.margin_used
        equity = self.balance + unrealized
        return AccountSnapshot(
            as_of=as_of,
            balance=self.balance,
            equity=equity,
            available_balance=max(0.0, equity - margin),
            margin_used=margin,
            unrealized_pnl=unrealized,
            realized_pnl=self.balance - self.config.initial_equity,
            position=self.position,
            mark_price=mark_price,
            pending_order=self.pending_order,
        )

    def finalize(self, as_of: datetime) -> None:
        self.pending_order = None
        if self.position:
            price = self._last_prices.get(self.position.symbol, self.position.entry_price)
            self._close(as_of, price, "end_of_data")
        snapshot = self.snapshot(as_of)
        if not self.equity_curve or self.equity_curve[-1] != (as_of, snapshot.equity):
            self.equity_curve.append((as_of, snapshot.equity))

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, object]:
        result: dict[str, object] = {
            "metrics": self.metrics(),
            "trades": [self._serialize_trade(trade) for trade in self.trades],
            "events": self.events,
        }
        if include_equity_curve:
            result["equity_curve"] = [
                {"timestamp": timestamp.isoformat(), "equity": round(equity, 8)}
                for timestamp, equity in self.equity_curve
            ]
        return result

    def metrics(self) -> dict[str, float | int | str | None]:
        final_equity = self.equity_curve[-1][1] if self.equity_curve else self.balance
        wins = [trade for trade in self.trades if trade.net_pnl > 0]
        losses = [trade for trade in self.trades if trade.net_pnl < 0]
        gross_profit = sum(trade.net_pnl for trade in wins)
        gross_loss = -sum(trade.net_pnl for trade in losses)
        peak = self.config.initial_equity
        max_drawdown = 0.0
        returns: list[float] = []
        previous = self.config.initial_equity
        for _timestamp, equity in self.equity_curve:
            peak = max(peak, equity)
            if peak > 0:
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
        fees = sum(trade.fees for trade in self.trades)
        slippage = sum(trade.slippage_cost for trade in self.trades)
        stressed_equity = final_equity - fees - slippage
        return {
            "initial_equity": round(self.config.initial_equity, 6),
            "final_equity": round(final_equity, 6),
            "total_return_pct": round((final_equity / self.config.initial_equity - 1.0) * 100.0, 6),
            "stress_2x_cost_return_pct": round(
                (stressed_equity / self.config.initial_equity - 1.0) * 100.0, 6
            ),
            "max_drawdown_pct": round(max_drawdown * 100.0, 6),
            "sharpe_15m_annualized": round(sharpe, 6) if sharpe is not None else None,
            "trade_count": len(self.trades),
            "win_rate_pct": round(len(wins) / len(self.trades) * 100.0, 6) if self.trades else 0.0,
            "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else None,
            "net_pnl": round(final_equity - self.config.initial_equity, 6),
            "fees": round(fees, 6),
            "slippage_cost": round(slippage, 6),
            "first_event": self.equity_curve[0][0].isoformat() if self.equity_curve else None,
            "last_event": self.equity_curve[-1][0].isoformat() if self.equity_curve else None,
        }

    def _maybe_fill(self, candle: Candle) -> None:
        intent = self.pending_order
        if intent is None or intent.symbol != candle.symbol or candle.timestamp <= intent.decision_at:
            return
        if candle.timestamp < intent.decision_at + timedelta(minutes=self.config.execution_delay_minutes):
            return
        allowed_delay = self.config.max_entry_delay_minutes + self.config.execution_delay_minutes
        if candle.timestamp - intent.decision_at > timedelta(minutes=allowed_delay):
            self._reject_pending(candle.timestamp, "entry_delay_exceeded")
            return
        if intent.action.startswith("close_"):
            self._close(candle.timestamp, candle.open, "model_close")
            self.pending_order = None
            return
        day = candle.timestamp.date().isoformat()
        if self._loss_day != day:
            self.consecutive_losses = 0
            self._loss_day = day
        if self.trades_per_day[day] >= self.config.max_trades_per_day:
            self._reject_pending(candle.timestamp, "daily_trade_limit")
            return
        if self.consecutive_losses >= self.config.consecutive_loss_limit:
            self._reject_pending(candle.timestamp, "consecutive_loss_limit")
            return
        if self._open(intent, candle):
            self.trades_per_day[day] += 1
        self.pending_order = None

    def _open(self, intent: OrderIntent, candle: Candle) -> bool:
        side = "long" if intent.action == "open_long" else "short"
        leverage = min(max(intent.leverage, 1.0), self.config.max_leverage)
        slippage_rate = self.config.slippage_bps / 10_000.0
        entry_price = candle.open * (1.0 + slippage_rate if side == "long" else 1.0 - slippage_rate)
        if intent.stop_loss is not None and intent.take_profit is not None:
            stop_loss = intent.stop_loss
            take_profit = intent.take_profit
            risk_distance = entry_price - stop_loss if side == "long" else stop_loss - entry_price
            reward_distance = take_profit - entry_price if side == "long" else entry_price - take_profit
            if risk_distance <= 0 or reward_distance / risk_distance < self.config.minimum_reward_risk:
                return self._reject(intent, "invalid_stop_or_reward_at_fill")
        else:
            fraction_distance = entry_price * intent.stop_distance_fraction if intent.stop_distance_fraction else 0.0
            atr_distance = (intent.atr or 0.0) * self.config.atr_stop_multiple
            risk_distance = max(fraction_distance, atr_distance, entry_price * 0.003)
            reward_risk = max(intent.reward_risk or self.config.default_reward_risk, self.config.minimum_reward_risk)
            if side == "long":
                stop_loss = entry_price - risk_distance
                take_profit = entry_price + risk_distance * reward_risk
            else:
                stop_loss = entry_price + risk_distance
                take_profit = entry_price - risk_distance * reward_risk
        equity = self.snapshot(candle.timestamp).equity
        risk_budget = equity * self.config.risk_fraction
        if intent.risk_usd is not None:
            risk_budget = min(risk_budget, intent.risk_usd)
        if risk_budget <= 0:
            return self._reject(intent, "non_positive_risk_budget")
        if intent.position_size_usd is not None:
            desired_notional = intent.position_size_usd
        else:
            fraction = min(
                self.config.max_notional_fraction,
                intent.notional_fraction if intent.notional_fraction is not None else self.config.max_notional_fraction,
            )
            desired_notional = equity * fraction
        desired_notional = min(desired_notional, equity * self.config.max_notional_fraction)
        quantity = min(risk_budget / risk_distance, desired_notional / entry_price)
        if quantity <= 0:
            return self._reject(intent, "non_positive_quantity")
        entry_fee = entry_price * quantity * self.config.fee_bps / 10_000.0
        raw_notional = candle.open * quantity
        entry_slippage = abs(entry_price * quantity - raw_notional)
        self.balance -= entry_fee
        self.position = SimulatedPosition(
            symbol=intent.symbol,
            side=side,
            entry_at=candle.timestamp,
            entry_price=entry_price,
            quantity=quantity,
            leverage=leverage,
            stop_loss=stop_loss,
            take_profit=take_profit,
            entry_fee=entry_fee,
            entry_slippage_cost=entry_slippage,
        )
        self._last_prices[intent.symbol] = entry_price
        self._event(
            candle.timestamp,
            "position_opened",
            symbol=intent.symbol,
            side=side,
            price=entry_price,
            quantity=quantity,
        )
        return True

    def _bar_exit(self, position: SimulatedPosition, candle: Candle) -> tuple[float | None, str]:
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
        if position.bars_held >= self.config.max_holding_bars:
            return candle.close, "time_exit"
        return None, ""

    def _close(self, exit_at: datetime, raw_exit_price: float, reason: str) -> None:
        position = self.position
        if position is None:
            return
        slippage_rate = self.config.slippage_bps / 10_000.0
        exit_price = raw_exit_price * (1.0 - slippage_rate if position.side == "long" else 1.0 + slippage_rate)
        direction = 1.0 if position.side == "long" else -1.0
        gross = (exit_price - position.entry_price) * position.quantity * direction
        exit_fee = exit_price * position.quantity * self.config.fee_bps / 10_000.0
        exit_slippage = abs(exit_price - raw_exit_price) * position.quantity
        fees = position.entry_fee + exit_fee
        net = gross - fees
        self.balance += gross - exit_fee
        trade = SimulatedTrade(
            symbol=position.symbol,
            side=position.side,
            entry_at=position.entry_at,
            exit_at=exit_at,
            entry_price=position.entry_price,
            exit_price=exit_price,
            quantity=position.quantity,
            leverage=position.leverage,
            gross_pnl=gross,
            fees=fees,
            slippage_cost=position.entry_slippage_cost + exit_slippage,
            net_pnl=net,
            return_pct=net / position.notional * 100.0 if position.notional else 0.0,
            bars_held=position.bars_held,
            exit_reason=reason,
        )
        self.trades.append(trade)
        day = exit_at.date().isoformat()
        if self._loss_day != day:
            self.consecutive_losses = 0
            self._loss_day = day
        self.consecutive_losses = self.consecutive_losses + 1 if trade.net_pnl < 0 else 0
        self._event(exit_at, "position_closed", symbol=position.symbol, reason=reason, net_pnl=net)
        self.position = None

    def _expire_pending(self, as_of: datetime) -> None:
        allowed_delay = self.config.max_entry_delay_minutes + self.config.execution_delay_minutes
        if self.pending_order and as_of - self.pending_order.decision_at > timedelta(
            minutes=allowed_delay
        ):
            self._reject_pending(as_of, "entry_delay_exceeded")

    def _close_on_data_gap(self, as_of: datetime) -> None:
        if not self.position:
            return
        last_seen = self._last_market_at.get(self.position.symbol)
        if last_seen and as_of - last_seen > timedelta(minutes=self.config.max_position_data_gap_minutes):
            price = self._last_prices.get(self.position.symbol, self.position.entry_price)
            self._close(as_of, price, "data_gap_exit")

    def _reject_pending(self, at: datetime, reason: str) -> None:
        assert self.pending_order is not None
        self._event(
            at,
            "order_rejected",
            symbol=self.pending_order.symbol,
            action=self.pending_order.action,
            reason=reason,
        )
        self.pending_order = None

    def _reject(self, intent: OrderIntent, reason: str) -> bool:
        self._event(
            intent.decision_at,
            "order_rejected",
            symbol=intent.symbol,
            action=intent.action,
            reason=reason,
        )
        return False

    def _event(self, at: datetime, event: str, **values: object) -> None:
        self.events.append({"timestamp": at.isoformat(), "event": event, **values})

    @staticmethod
    def _serialize_trade(trade: SimulatedTrade) -> dict[str, object]:
        result = asdict(trade)
        result["entry_at"] = trade.entry_at.isoformat()
        result["exit_at"] = trade.exit_at.isoformat()
        return result
