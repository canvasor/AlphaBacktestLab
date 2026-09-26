from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Iterable

from alpha_backtest_lab.market import TIMEFRAME_MINUTES, Candle

from .actions import VergexAction


@dataclass(frozen=True)
class PortfolioConfig:
    initial_equity: float = 10_000.0
    fee_bps: float = 5.5
    slippage_bps: float = 2.0
    risk_fraction: float = 0.005
    max_account_leverage: float = 2.0
    max_position_leverage: float = 5.0
    max_positions: int = 3
    max_new_positions_per_decision: int = 1
    execution_timeframe: str = "15m"
    execution_delay_bars: int = 0
    max_pending_bars: int = 3
    require_stop_loss: bool = True
    max_position_data_gap_minutes: int = 60


@dataclass
class PortfolioPosition:
    position_id: str
    symbol: str
    side: str
    opened_at: datetime
    entry_price: float
    quantity: float
    leverage: float
    stop_loss: float | None
    take_profit: float | None
    take_profit_fraction: float
    entry_fees: float
    entry_slippage_cost: float
    bars_held: int = 0

    @property
    def notional(self) -> float:
        return self.entry_price * self.quantity

    @property
    def margin_used(self) -> float:
        return self.notional / self.leverage


@dataclass
class PortfolioOrder:
    order_id: str
    decision_id: str
    sequence: int
    submitted_at: datetime
    action: VergexAction
    min_order_notional: float
    min_order_quantity: float
    eligible_after_bars: int
    bars_seen: int = 0


@dataclass(frozen=True)
class PortfolioTrade:
    position_id: str
    symbol: str
    side: str
    entry_at: datetime
    exit_at: datetime
    entry_price: float
    exit_price: float
    quantity: float
    leverage: float
    gross_pnl: float
    entry_fee: float
    exit_fee: float
    slippage_cost: float
    net_pnl: float
    exit_reason: str


@dataclass(frozen=True)
class PortfolioSnapshot:
    as_of: datetime
    balance: float
    equity: float
    available_balance: float
    margin_used: float
    unrealized_pnl: float
    realized_pnl: float
    positions: tuple[PortfolioPosition, ...]
    pending_orders: tuple[PortfolioOrder, ...]


class PortfolioAccount:
    """Deterministic multi-position derivatives account for Vergex replay."""

    def __init__(self, config: PortfolioConfig | None = None) -> None:
        self.config = config or PortfolioConfig()
        if self.config.initial_equity <= 0 or self.config.risk_fraction <= 0:
            raise ValueError("initial_equity and risk_fraction must be positive")
        if self.config.max_positions < 1 or self.config.max_new_positions_per_decision < 1:
            raise ValueError("position limits must be positive")
        if self.config.execution_delay_bars < 0 or self.config.max_pending_bars < 1:
            raise ValueError("invalid execution timing")
        if self.config.max_position_data_gap_minutes <= 0:
            raise ValueError("max_position_data_gap_minutes must be positive")
        self.balance = self.config.initial_equity
        self.positions: dict[str, PortfolioPosition] = {}
        self.pending_orders: dict[str, PortfolioOrder] = {}
        self.trades: list[PortfolioTrade] = []
        self.events: list[dict[str, object]] = []
        self.equity_curve: list[tuple[datetime, float]] = []
        self._last_prices: dict[str, float] = {}
        self._last_market_at: dict[str, datetime] = {}
        self._new_positions_by_decision: Counter[str] = Counter()
        self._closed_position_ids: set[str] = set()

    def position_identities(self) -> dict[str, tuple[str, str]]:
        return {
            position_id: (position.symbol, position.side)
            for position_id, position in self.positions.items()
        }

    def submit(
        self,
        action: VergexAction,
        *,
        decision_at: datetime,
        decision_id: str,
        sequence: int,
        min_order_notional: float = 0.0,
        min_order_quantity: float = 0.0,
    ) -> bool:
        if action.name in {"hold", "watch"}:
            self._event(decision_at, "no_op", action=action.name, symbol=action.symbol)
            return True
        if action.name == "cancel_order":
            if action.order_id not in self.pending_orders:
                return self._reject(decision_at, action, "unknown_order")
            del self.pending_orders[action.order_id]
            self._event(decision_at, "order_cancelled", order_id=action.order_id)
            return True
        if action.name.startswith("open_"):
            if self._new_positions_by_decision[decision_id] >= self.config.max_new_positions_per_decision:
                return self._reject(decision_at, action, "new_position_decision_limit")
            active_open_orders = sum(
                order.action.name.startswith("open_") for order in self.pending_orders.values()
            )
            if len(self.positions) + active_open_orders >= self.config.max_positions:
                return self._reject(decision_at, action, "max_positions")
            if any(position.symbol == action.symbol for position in self.positions.values()):
                return self._reject(decision_at, action, "symbol_position_exists")
            self._new_positions_by_decision[decision_id] += 1
        if action.name == "add_position" and self._find_position(action) is None:
            return self._reject(decision_at, action, "position_not_unique")
        if action.position_id:
            position = self.positions.get(action.position_id)
            if position is None:
                return self._reject(decision_at, action, "unknown_position")
            if (position.symbol, position.side) != (action.symbol, action.side):
                return self._reject(decision_at, action, "position_mismatch")
        if action.name == "update_stop_loss" and not self._valid_stop_update(action):
            return self._reject(decision_at, action, "invalid_stop_update")
        if action.name == "update_take_profit" and not self._valid_target_update(action):
            return self._reject(decision_at, action, "invalid_target_update")

        order_id = _stable_id("ord", decision_id, sequence, action.call_id)
        if order_id in self.pending_orders:
            return self._reject(decision_at, action, "duplicate_order")
        self.pending_orders[order_id] = PortfolioOrder(
            order_id=order_id,
            decision_id=decision_id,
            sequence=sequence,
            submitted_at=decision_at,
            action=action,
            min_order_notional=max(0.0, min_order_notional),
            min_order_quantity=max(0.0, min_order_quantity),
            eligible_after_bars=self.config.execution_delay_bars,
        )
        self._event(
            decision_at,
            "order_accepted",
            order_id=order_id,
            action=action.name,
            symbol=action.symbol,
        )
        return True

    def advance(
        self,
        *,
        completed_bars: Iterable[Candle],
        mark_prices: dict[str, float],
        as_of: datetime,
        preserve_price_chronology: bool = False,
    ) -> PortfolioSnapshot:
        bars = sorted(
            (bar for bar in completed_bars if bar.timeframe == self.config.execution_timeframe),
            key=lambda bar: (bar.timestamp, bar.symbol),
        )
        for bar in bars:
            self._process_orders(bar)
            position = self._position_for_symbol(bar.symbol)
            if position is not None and bar.timestamp >= position.opened_at:
                position.bars_held += 1
                self._process_protection(position, bar)
            if not preserve_price_chronology or bar.close_time >= self._last_market_at.get(bar.symbol, bar.close_time):
                self._last_prices[bar.symbol] = bar.close
                self._last_market_at[bar.symbol] = bar.close_time
        for symbol, price in mark_prices.items():
            if math.isfinite(price) and price > 0:
                self._last_prices[symbol] = price
                self._last_market_at[symbol] = as_of
        self._expire_stale_orders(as_of)
        self._close_data_gaps(as_of)
        snapshot = self.snapshot(as_of)
        self.equity_curve.append((as_of, snapshot.equity))
        return snapshot

    def snapshot(self, as_of: datetime) -> PortfolioSnapshot:
        unrealized = 0.0
        margin = 0.0
        for position in self.positions.values():
            mark = self._last_prices.get(position.symbol, position.entry_price)
            direction = 1.0 if position.side == "long" else -1.0
            unrealized += (mark - position.entry_price) * position.quantity * direction
            margin += position.margin_used
        equity = self.balance + unrealized
        return PortfolioSnapshot(
            as_of=as_of,
            balance=self.balance,
            equity=equity,
            available_balance=max(0.0, equity - margin),
            margin_used=margin,
            unrealized_pnl=unrealized,
            realized_pnl=self.balance - self.config.initial_equity,
            positions=tuple(
                sorted(
                    self.positions.values(),
                    key=lambda position: (
                        position.symbol,
                        position.opened_at,
                        position.position_id,
                    ),
                )
            ),
            pending_orders=tuple(
                sorted(
                    self.pending_orders.values(),
                    key=lambda order: (
                        str(order.action.symbol or ""),
                        order.submitted_at,
                        order.sequence,
                        order.order_id,
                    ),
                )
            ),
        )

    def finalize(self, as_of: datetime) -> None:
        self.pending_orders.clear()
        for position_id in list(self.positions):
            position = self.positions.get(position_id)
            if position is None:
                continue
            self._close_quantity(
                position,
                position.quantity,
                self._last_prices.get(position.symbol, position.entry_price),
                as_of,
                "end_of_data",
            )
        snapshot = self.snapshot(as_of)
        if not self.equity_curve or self.equity_curve[-1] != (as_of, snapshot.equity):
            self.equity_curve.append((as_of, snapshot.equity))

    def metrics(self) -> dict[str, float | int | None]:
        final_equity = self.equity_curve[-1][1] if self.equity_curve else self.balance
        pnl_by_position: Counter[str] = Counter()
        for trade in self.trades:
            pnl_by_position[trade.position_id] += trade.net_pnl
        closed_pnl = [pnl_by_position[position_id] for position_id in self._closed_position_ids]
        wins = [pnl for pnl in closed_pnl if pnl > 0]
        losses = [-pnl for pnl in closed_pnl if pnl < 0]
        net_pnl = sum(closed_pnl)
        peak = self.config.initial_equity
        max_drawdown = 0.0
        for _at, equity in self.equity_curve:
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak)
        fees = sum(trade.entry_fee + trade.exit_fee for trade in self.trades)
        slippage = sum(trade.slippage_cost for trade in self.trades)
        turnover = sum(
            (trade.entry_price + trade.exit_price) * trade.quantity for trade in self.trades
        )
        rejections = sum(event.get("event") == "order_rejected" for event in self.events)
        return {
            "initial_equity": self.config.initial_equity,
            "final_equity": round(final_equity, 8),
            "total_return_pct": round((final_equity / self.config.initial_equity - 1) * 100, 8),
            "stress_2x_cost_return_pct": round(
                ((final_equity - fees - slippage) / self.config.initial_equity - 1) * 100, 8
            ),
            "max_drawdown_pct": round(max_drawdown * 100, 8),
            "trade_count": len(self._closed_position_ids),
            "trade_leg_count": len(self.trades),
            "net_pnl": round(net_pnl, 8),
            "profit_factor": round(sum(wins) / sum(losses), 8) if losses else None,
            "win_rate_pct": round(len(wins) / len(closed_pnl) * 100, 8) if closed_pnl else None,
            "expectancy": round(net_pnl / len(closed_pnl), 8) if closed_pnl else None,
            "turnover_multiple": round(turnover / self.config.initial_equity, 8),
            "fees": round(fees, 8),
            "slippage_cost": round(slippage, 8),
            "order_rejections": rejections,
            "data_gap_exits": sum(
                trade.exit_reason == "data_gap_exit" for trade in self.trades
            ),
        }

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, object]:
        result: dict[str, object] = {
            "metrics": self.metrics(),
            "positions": [self._serialize_position(position) for position in self.positions.values()],
            "trades": [self._serialize_trade(trade) for trade in self.trades],
            "events": self.events,
        }
        if include_equity_curve:
            result["equity_curve"] = [
                {"timestamp": at.isoformat(), "equity": round(equity, 8)}
                for at, equity in self.equity_curve
            ]
        return result

    def state_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "config": asdict(self.config),
            "balance": self.balance,
            "positions": [
                self._serialize_position(position)
                for position in sorted(self.positions.values(), key=lambda item: item.position_id)
            ],
            "pending_orders": [
                {
                    "order_id": order.order_id,
                    "decision_id": order.decision_id,
                    "sequence": order.sequence,
                    "submitted_at": order.submitted_at.isoformat(),
                    "action": asdict(order.action),
                    "min_order_notional": order.min_order_notional,
                    "min_order_quantity": order.min_order_quantity,
                    "eligible_after_bars": order.eligible_after_bars,
                    "bars_seen": order.bars_seen,
                }
                for order in sorted(
                    self.pending_orders.values(), key=lambda item: item.order_id
                )
            ],
            "trades": [self._serialize_trade(trade) for trade in self.trades],
            "events": [dict(event) for event in self.events],
            "equity_curve": [
                {"at": at.isoformat(), "equity": equity}
                for at, equity in self.equity_curve
            ],
            "last_prices": dict(sorted(self._last_prices.items())),
            "last_market_at": {
                symbol: at.isoformat()
                for symbol, at in sorted(self._last_market_at.items())
            },
            "new_positions_by_decision": dict(self._new_positions_by_decision),
            "closed_position_ids": sorted(self._closed_position_ids),
        }

    @classmethod
    def from_state_dict(
        cls,
        value: dict[str, Any],
        *,
        expected_config: PortfolioConfig | None = None,
    ) -> "PortfolioAccount":
        if value.get("schema_version") != 1 or not isinstance(value.get("config"), dict):
            raise ValueError("unsupported portfolio account state")
        config = PortfolioConfig(**value["config"])
        if expected_config is not None and config != expected_config:
            raise ValueError("portfolio account state config does not match runtime config")
        account = cls(config)
        account.balance = float(value["balance"])
        account.positions = {
            position.position_id: position
            for raw in _state_list(value, "positions")
            for position in (_position_from_state(raw),)
        }
        account.pending_orders = {
            order.order_id: order
            for raw in _state_list(value, "pending_orders")
            for order in (_order_from_state(raw),)
        }
        account.trades = [
            _trade_from_state(raw) for raw in _state_list(value, "trades")
        ]
        events = _state_list(value, "events")
        if any(not isinstance(event, dict) for event in events):
            raise ValueError("portfolio account events must be objects")
        account.events = [dict(event) for event in events]
        account.equity_curve = [
            (datetime.fromisoformat(str(raw["at"])), float(raw["equity"]))
            for raw in _state_list(value, "equity_curve")
        ]
        account._last_prices = {
            str(symbol): float(price)
            for symbol, price in _state_mapping(value, "last_prices").items()
        }
        account._last_market_at = {
            str(symbol): datetime.fromisoformat(str(at))
            for symbol, at in _state_mapping(value, "last_market_at").items()
        }
        account._new_positions_by_decision = Counter(
            {
                str(decision_id): int(count)
                for decision_id, count in _state_mapping(
                    value, "new_positions_by_decision"
                ).items()
            }
        )
        account._closed_position_ids = {
            str(position_id) for position_id in _state_list(value, "closed_position_ids")
        }
        return account

    def _process_orders(self, bar: Candle) -> None:
        orders = sorted(
            (
                order
                for order in self.pending_orders.values()
                if self._order_matches_symbol(order, bar.symbol)
            ),
            key=lambda order: (order.action.priority, order.sequence, order.order_id),
        )
        for order in orders:
            if order.order_id not in self.pending_orders:
                continue
            if bar.timestamp <= order.submitted_at:
                continue
            order.bars_seen += 1
            if order.bars_seen <= order.eligible_after_bars:
                continue
            if order.bars_seen > self.config.max_pending_bars:
                self._reject_order(order, bar.timestamp, "order_expired")
                continue
            if order.action.price is not None and not _limit_touched(order.action, bar):
                continue
            self._execute_order(order, bar)
            self.pending_orders.pop(order.order_id, None)

    def _order_matches_symbol(self, order: PortfolioOrder, symbol: str) -> bool:
        if order.action.symbol is not None:
            return order.action.symbol == symbol
        position = self.positions.get(str(order.action.position_id))
        return position is not None and position.symbol == symbol

    def _execute_order(self, order: PortfolioOrder, bar: Candle) -> None:
        action = order.action
        if action.name in {"open_long", "open_short"}:
            self._open(order, bar)
        elif action.name == "add_position":
            self._add(order, bar)
        elif action.name == "close_position":
            position = self.positions.get(str(action.position_id))
            if position:
                self._close_quantity(position, position.quantity, bar.open, bar.timestamp, "model_close")
        elif action.name == "reduce_position":
            position = self.positions.get(str(action.position_id))
            if position:
                quantity = self._reduction_quantity(action, position, bar.open)
                if quantity > 0:
                    self._close_quantity(position, quantity, bar.open, bar.timestamp, "model_reduce")
        elif action.name == "update_stop_loss":
            position = self.positions.get(str(action.position_id))
            if position and self._valid_stop_update(action):
                position.stop_loss = action.stop_loss
                self._event(bar.timestamp, "stop_updated", position_id=position.position_id)
        elif action.name == "update_take_profit":
            position = self.positions.get(str(action.position_id))
            if position and self._valid_target_update(action):
                position.take_profit = action.take_profit
                self._event(bar.timestamp, "target_updated", position_id=position.position_id)

    def _open(self, order: PortfolioOrder, bar: Candle) -> None:
        action = order.action
        if len(self.positions) >= self.config.max_positions:
            self._reject_order(order, bar.timestamp, "max_positions")
            return
        if self._position_for_symbol(str(action.symbol)) is not None:
            self._reject_order(order, bar.timestamp, "symbol_position_exists")
            return
        side = "long" if action.name == "open_long" else "short"
        raw_price = action.price or bar.open
        fill_price = _slipped_price(raw_price, side, opening=True, bps=self.config.slippage_bps)
        leverage = float(action.leverage or 1.0)
        quantity = self._coin_quantity(action, fill_price, leverage, bar.timestamp)
        if not self._validate_fill(
            action,
            fill_price,
            quantity,
            leverage,
            order.min_order_notional,
            order.min_order_quantity,
            bar.timestamp,
        ):
            return
        fee = fill_price * quantity * self.config.fee_bps / 10_000
        position_id = _stable_id("pos", order.decision_id, order.sequence, action.call_id)
        self.balance -= fee
        self.positions[position_id] = PortfolioPosition(
            position_id=position_id,
            symbol=str(action.symbol),
            side=side,
            opened_at=bar.timestamp,
            entry_price=fill_price,
            quantity=quantity,
            leverage=leverage,
            stop_loss=action.stop_loss,
            take_profit=action.take_profit,
            take_profit_fraction=action.take_profit_fraction,
            entry_fees=fee,
            entry_slippage_cost=abs(fill_price - raw_price) * quantity,
        )
        self._last_prices[str(action.symbol)] = fill_price
        self._event(
            bar.timestamp,
            "position_opened",
            position_id=position_id,
            symbol=action.symbol,
            side=side,
            quantity=quantity,
            price=fill_price,
        )

    def _add(self, order: PortfolioOrder, bar: Candle) -> None:
        action = order.action
        position = self._find_position(action)
        if position is None:
            self._reject_order(order, bar.timestamp, "position_not_unique")
            return
        raw_price = action.price or bar.open
        fill_price = _slipped_price(raw_price, position.side, opening=True, bps=self.config.slippage_bps)
        leverage = float(action.leverage or position.leverage)
        added = self._coin_quantity(action, fill_price, leverage, bar.timestamp)
        if not self._validate_fill(
            action,
            fill_price,
            added,
            leverage,
            order.min_order_notional,
            order.min_order_quantity,
            bar.timestamp,
            position,
        ):
            return
        old_quantity = position.quantity
        total = old_quantity + added
        fee = fill_price * added * self.config.fee_bps / 10_000
        position.entry_price = (position.entry_price * old_quantity + fill_price * added) / total
        position.quantity = total
        position.leverage = min(position.leverage, leverage)
        position.entry_fees += fee
        position.entry_slippage_cost += abs(fill_price - raw_price) * added
        if action.stop_loss is not None:
            position.stop_loss = action.stop_loss
        if action.take_profit is not None:
            position.take_profit = action.take_profit
        self.balance -= fee
        self._event(bar.timestamp, "position_added", position_id=position.position_id, quantity=added)

    def _validate_fill(
        self,
        action: VergexAction,
        price: float,
        quantity: float,
        leverage: float,
        minimum: float,
        minimum_quantity: float,
        at: datetime,
        existing: PortfolioPosition | None = None,
    ) -> bool:
        if quantity <= 0 or leverage < 1:
            return self._reject(at, action, "invalid_fill_size")
        if leverage > self.config.max_position_leverage:
            return self._reject(at, action, "position_leverage_exceeded")
        notional = price * quantity
        if notional < minimum:
            return self._reject(at, action, "below_min_order_notional")
        if quantity < minimum_quantity:
            return self._reject(at, action, "below_min_order_quantity")
        snapshot = self.snapshot(at)
        gross = sum(position.notional for position in self.positions.values()) + notional
        if snapshot.equity <= 0 or gross > snapshot.equity * self.config.max_account_leverage:
            return self._reject(at, action, "account_leverage_exceeded")
        margin = notional / leverage
        if margin > snapshot.available_balance:
            return self._reject(at, action, "insufficient_margin")
        if self.config.require_stop_loss and action.stop_loss is None and existing is None:
            return self._reject(at, action, "stop_loss_required")
        stop = action.stop_loss if action.stop_loss is not None else existing.stop_loss if existing else None
        side = existing.side if existing else ("long" if action.name == "open_long" else "short")
        if stop is not None:
            risk_distance = price - stop if side == "long" else stop - price
            if risk_distance <= 0:
                return self._reject(at, action, "invalid_stop_side")
            existing_risk = 0.0
            if existing and existing.stop_loss is not None:
                existing_distance = (
                    existing.entry_price - existing.stop_loss
                    if existing.side == "long"
                    else existing.stop_loss - existing.entry_price
                )
                existing_risk = max(0.0, existing_distance) * existing.quantity
            if existing_risk + risk_distance * quantity > snapshot.equity * self.config.risk_fraction * 1.000001:
                return self._reject(at, action, "risk_budget_exceeded")
        target = action.take_profit
        if target is not None:
            if (side == "long" and target <= price) or (side == "short" and target >= price):
                return self._reject(at, action, "invalid_target_side")
        return True

    def _coin_quantity(
        self, action: VergexAction, price: float, leverage: float, at: datetime
    ) -> float:
        raw = float(action.quantity or 0.0)
        if action.quantity_type == "COINS":
            return raw
        available = self.snapshot(at).available_balance
        margin = available * raw / 100.0 if action.quantity_type == "PERCENT" else raw
        return margin * leverage / price

    def _reduction_quantity(
        self, action: VergexAction, position: PortfolioPosition, price: float
    ) -> float:
        raw = float(action.quantity or 0.0)
        if action.quantity_type == "PERCENT":
            quantity = position.quantity * raw / 100.0
        elif action.quantity_type == "USDT":
            quantity = raw * position.leverage / price
        else:
            quantity = raw
        return min(position.quantity, max(0.0, quantity))

    def _process_protection(self, position: PortfolioPosition, bar: Candle) -> None:
        if position.position_id not in self.positions:
            return
        if position.side == "long":
            stop_hit = position.stop_loss is not None and bar.low <= position.stop_loss
            target_hit = position.take_profit is not None and bar.high >= position.take_profit
        else:
            stop_hit = position.stop_loss is not None and bar.high >= position.stop_loss
            target_hit = position.take_profit is not None and bar.low <= position.take_profit
        if stop_hit:
            self._close_quantity(
                position, position.quantity, float(position.stop_loss), bar.close_time, "stop_loss"
            )
            return
        if target_hit:
            fraction = min(1.0, max(0.0, position.take_profit_fraction))
            quantity = position.quantity * fraction
            self._close_quantity(
                position, quantity, float(position.take_profit), bar.close_time, "take_profit"
            )
            if position.position_id in self.positions and fraction < 1.0:
                position.stop_loss = position.entry_price
                position.take_profit = None
                self._event(bar.close_time, "stop_moved_to_breakeven", position_id=position.position_id)

    def _close_quantity(
        self,
        position: PortfolioPosition,
        quantity: float,
        raw_price: float,
        exit_at: datetime,
        reason: str,
    ) -> None:
        quantity = min(position.quantity, quantity)
        if quantity <= 0:
            return
        exit_price = _slipped_price(raw_price, position.side, opening=False, bps=self.config.slippage_bps)
        direction = 1.0 if position.side == "long" else -1.0
        gross = (exit_price - position.entry_price) * quantity * direction
        exit_fee = exit_price * quantity * self.config.fee_bps / 10_000
        fraction = quantity / position.quantity
        entry_fee = position.entry_fees * fraction
        entry_slippage = position.entry_slippage_cost * fraction
        exit_slippage = abs(exit_price - raw_price) * quantity
        self.balance += gross - exit_fee
        self.trades.append(
            PortfolioTrade(
                position_id=position.position_id,
                symbol=position.symbol,
                side=position.side,
                entry_at=position.opened_at,
                exit_at=exit_at,
                entry_price=position.entry_price,
                exit_price=exit_price,
                quantity=quantity,
                leverage=position.leverage,
                gross_pnl=gross,
                entry_fee=entry_fee,
                exit_fee=exit_fee,
                slippage_cost=entry_slippage + exit_slippage,
                net_pnl=gross - entry_fee - exit_fee,
                exit_reason=reason,
            )
        )
        position.quantity -= quantity
        position.entry_fees -= entry_fee
        position.entry_slippage_cost -= entry_slippage
        if position.quantity <= 1e-12:
            self.positions.pop(position.position_id, None)
            self._closed_position_ids.add(position.position_id)
        self._event(
            exit_at,
            "position_reduced" if position.position_id in self.positions else "position_closed",
            position_id=position.position_id,
            quantity=quantity,
            reason=reason,
        )

    def _valid_stop_update(self, action: VergexAction) -> bool:
        position = self.positions.get(str(action.position_id))
        if position is None or action.stop_loss is None:
            return False
        mark = self._last_prices.get(position.symbol, position.entry_price)
        return action.stop_loss < mark if position.side == "long" else action.stop_loss > mark

    def _valid_target_update(self, action: VergexAction) -> bool:
        position = self.positions.get(str(action.position_id))
        if position is None or action.take_profit is None:
            return False
        mark = self._last_prices.get(position.symbol, position.entry_price)
        return action.take_profit > mark if position.side == "long" else action.take_profit < mark

    def _find_position(self, action: VergexAction) -> PortfolioPosition | None:
        matches = [
            position
            for position in self.positions.values()
            if position.symbol == action.symbol and position.side == action.side
        ]
        return matches[0] if len(matches) == 1 else None

    def _position_for_symbol(self, symbol: str) -> PortfolioPosition | None:
        matches = [position for position in self.positions.values() if position.symbol == symbol]
        return matches[0] if len(matches) == 1 else None

    def _reject_order(self, order: PortfolioOrder, at: datetime, reason: str) -> None:
        self.pending_orders.pop(order.order_id, None)
        self._reject(at, order.action, reason)

    def _expire_stale_orders(self, as_of: datetime) -> None:
        timeframe_minutes = TIMEFRAME_MINUTES[self.config.execution_timeframe]
        maximum_age = timedelta(
            minutes=timeframe_minutes
            * (self.config.max_pending_bars + self.config.execution_delay_bars + 1)
        )
        for order in list(self.pending_orders.values()):
            if as_of - order.submitted_at > maximum_age:
                self._reject_order(order, as_of, "order_expired_without_market")

    def _close_data_gaps(self, as_of: datetime) -> None:
        maximum_gap = timedelta(minutes=self.config.max_position_data_gap_minutes)
        for position in list(self.positions.values()):
            last_seen = self._last_market_at.get(position.symbol, position.opened_at)
            if as_of - last_seen > maximum_gap:
                self._close_quantity(
                    position,
                    position.quantity,
                    self._last_prices.get(position.symbol, position.entry_price),
                    as_of,
                    "data_gap_exit",
                )

    def _reject(self, at: datetime, action: VergexAction, reason: str) -> bool:
        self._event(at, "order_rejected", action=action.name, symbol=action.symbol, reason=reason)
        return False

    def _event(self, at: datetime, event: str, **values: object) -> None:
        self.events.append({"at": at.isoformat(), "event": event, **values})

    @staticmethod
    def _serialize_trade(trade: PortfolioTrade) -> dict[str, object]:
        result = asdict(trade)
        result["entry_at"] = trade.entry_at.isoformat()
        result["exit_at"] = trade.exit_at.isoformat()
        return result

    @staticmethod
    def _serialize_position(position: PortfolioPosition) -> dict[str, object]:
        result = asdict(position)
        result["opened_at"] = position.opened_at.isoformat()
        return result


def _limit_touched(action: VergexAction, bar: Candle) -> bool:
    assert action.price is not None
    if action.name in {"open_long", "add_position"} and action.side != "short":
        return bar.low <= action.price
    if action.name == "open_short" or action.side == "short":
        return bar.high >= action.price
    return True


def _slipped_price(raw: float, side: str, *, opening: bool, bps: float) -> float:
    rate = bps / 10_000
    buying = (side == "long" and opening) or (side == "short" and not opening)
    return raw * (1 + rate if buying else 1 - rate)


def _stable_id(prefix: str, decision_id: str, sequence: int, call_id: str) -> str:
    digest = hashlib.sha256(f"{decision_id}\0{sequence}\0{call_id}".encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:20]}"


def _state_list(value: dict[str, Any], key: str) -> list[Any]:
    item = value.get(key)
    if not isinstance(item, list):
        raise ValueError(f"portfolio account state {key} must be a list")
    return item


def _state_mapping(value: dict[str, Any], key: str) -> dict[str, Any]:
    item = value.get(key)
    if not isinstance(item, dict):
        raise ValueError(f"portfolio account state {key} must be an object")
    return item


def _position_from_state(raw: Any) -> PortfolioPosition:
    if not isinstance(raw, dict):
        raise ValueError("portfolio position state must be an object")
    values = dict(raw)
    values["opened_at"] = datetime.fromisoformat(str(values["opened_at"]))
    return PortfolioPosition(**values)


def _order_from_state(raw: Any) -> PortfolioOrder:
    if not isinstance(raw, dict) or not isinstance(raw.get("action"), dict):
        raise ValueError("portfolio order state must be an object")
    values = dict(raw)
    values["submitted_at"] = datetime.fromisoformat(str(values["submitted_at"]))
    values["action"] = VergexAction(**values["action"])
    return PortfolioOrder(**values)


def _trade_from_state(raw: Any) -> PortfolioTrade:
    if not isinstance(raw, dict):
        raise ValueError("portfolio trade state must be an object")
    values = dict(raw)
    values["entry_at"] = datetime.fromisoformat(str(values["entry_at"]))
    values["exit_at"] = datetime.fromisoformat(str(values["exit_at"]))
    return PortfolioTrade(**values)
