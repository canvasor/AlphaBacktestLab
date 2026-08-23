from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime

from alpha_backtest_lab.market import Candle, MarketDataset, RollingMarketState
from alpha_backtest_lab.nofx.indicators import BarFeatures, build_features

from .account import PortfolioSnapshot
from .actions import VergexAction
from .models import AgentProfile, VergexSnapshot, VergexSymbolSnapshot


@dataclass(frozen=True)
class Ai500StrategyConfig:
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    volume_ratio: float = 1.5
    wick_body_ratio: float = 2.0
    bollinger_period: int = 20
    bollinger_stddev: float = 2.0
    oi_change_threshold: float = 0.02
    atr_stop_multiple: float = 0.8
    reward_risk: float = 2.0
    leverage: float = 2.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    minimum_confirmations: int = 2
    use_rsi: bool = True
    use_volume_wick: bool = True
    use_bollinger: bool = True
    use_positioning: bool = True


@dataclass(frozen=True)
class NexusStrategyConfig:
    atr_stop_multiple: float = 1.0
    leverage: float = 2.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    require_bullish_candle: bool = True
    require_price_above_ema: bool = True
    require_ema_rising: bool = True


@dataclass(frozen=True)
class HugeIncreaseStrategyConfig:
    trend_gap_min_pct: float = 0.25
    pullback_atr_multiple: float = 0.75
    range_rsi_low: float = 35.0
    range_rsi_high: float = 65.0
    range_lookback: int = 20
    range_edge_fraction: float = 0.25
    volume_ratio: float = 1.0
    atr_stop_multiple: float = 1.0
    trend_reward_risk: float = 2.0
    range_reward_risk: float = 1.25
    leverage: float = 3.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    use_trend: bool = True
    use_range: bool = True
    require_volume: bool = True


@dataclass(frozen=True)
class HighOiStrategyConfig:
    trend_gap_min_pct: float = 0.2
    pullback_atr_multiple: float = 0.75
    minimum_signal_flow_usd: float = 1_000_000.0
    minimum_oi_change_pct: float = 0.0
    volume_ratio: float = 1.0
    atr_stop_multiple: float = 1.0
    reward_risk: float = 2.0
    leverage: float = 3.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    use_signal_flow: bool = True
    require_oi_confirmation: bool = False
    require_volume: bool = False


@dataclass(frozen=True)
class StaticRangeStrategyConfig:
    range_lookback: int = 24
    range_edge_fraction: float = 0.25
    maximum_ema_gap_pct: float = 0.75
    maximum_ema_slope_pct: float = 0.2
    atr_contraction_tolerance: float = 1.05
    rsi_low: float = 35.0
    rsi_high: float = 65.0
    wick_body_ratio: float = 2.0
    minimum_confirmations: int = 2
    stop_atr_buffer: float = 0.25
    minimum_reward_risk: float = 1.5
    leverage: float = 3.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    require_range_regime: bool = True
    require_atr_contraction: bool = True
    use_rsi: bool = True
    use_candlestick: bool = True
    use_macd: bool = True
    use_positioning: bool = True


class VergexCodePolicy:
    name = "code"

    def __init__(
        self,
        profile: AgentProfile,
        *,
        ai500_config: Ai500StrategyConfig | None = None,
        nexus_config: NexusStrategyConfig | None = None,
        hugeincrease_config: HugeIncreaseStrategyConfig | None = None,
        highoi_config: HighOiStrategyConfig | None = None,
        static_config: StaticRangeStrategyConfig | None = None,
    ) -> None:
        self.profile = profile
        if profile.agent_name == "ai500":
            self.strategy: (
                Ai500ReversalStrategy
                | NexusTrendStrategy
                | HugeIncreaseRegimeStrategy
                | HighOiNetflowTrendStrategy
                | StaticRangeReversalStrategy
            ) = Ai500ReversalStrategy(ai500_config)
        elif profile.agent_name == "Nexus":
            self.strategy = NexusTrendStrategy(nexus_config)
        elif profile.agent_name == "hugeincrease":
            self.strategy = HugeIncreaseRegimeStrategy(hugeincrease_config)
        elif profile.agent_name == "highoi":
            self.strategy = HighOiNetflowTrendStrategy(highoi_config)
        elif profile.agent_name == "static":
            self.strategy = StaticRangeReversalStrategy(static_config)
        else:
            raise ValueError(f"unsupported Vergex code policy: {profile.agent_name}")
        self._counters: Counter[str] = Counter()

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        self._counters["decision_requests"] += 1
        actions = self.strategy.decide(snapshot, account, market)
        if actions:
            for action in actions:
                self._counters[action.name] += 1
        else:
            self._counters["watch"] += 1
        return actions

    def config(self) -> dict[str, object]:
        return {
            "strategy": self.profile.strategy_name,
            "parameters": asdict(self.strategy.config),
        }

    def stats(self) -> dict[str, object]:
        return {**self.config(), **dict(self._counters)}

    def state_dict(self) -> dict[str, object]:
        state: dict[str, object] = {
            "schema_version": 1,
            "config": self.config(),
            "counters": dict(self._counters),
        }
        if isinstance(self.strategy, NexusTrendStrategy):
            state["last_entry_signal"] = {
                symbol: at.isoformat()
                for symbol, at in sorted(self.strategy._last_entry_signal.items())
            }
        return state

    def load_state_dict(self, value: dict[str, object]) -> None:
        if value.get("schema_version") != 1 or value.get("config") != self.config():
            raise ValueError("Vergex code policy state does not match runtime config")
        counters = value.get("counters")
        if not isinstance(counters, dict):
            raise ValueError("Vergex code policy counters must be an object")
        self._counters = Counter(
            {str(key): int(item) for key, item in counters.items()}
        )
        if isinstance(self.strategy, NexusTrendStrategy):
            signals = value.get("last_entry_signal", {})
            if not isinstance(signals, dict):
                raise ValueError("Nexus entry signal state must be an object")
            self.strategy._last_entry_signal = {
                str(symbol): datetime.fromisoformat(str(at))
                for symbol, at in signals.items()
            }


class Ai500ReversalStrategy:
    def __init__(self, config: Ai500StrategyConfig | None = None) -> None:
        self.config = config or Ai500StrategyConfig()

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        dataset = market.to_dataset()
        if account.pending_orders:
            return ()
        exit_action = _ai500_exit(account, dataset)
        if exit_action is not None:
            return (exit_action,)
        held = {position.symbol for position in account.positions}
        candidates: list[tuple[int, float, str, str, list[str]]] = []
        for symbol, market_snapshot in snapshot.symbols.items():
            if symbol in held or symbol in snapshot.excluded_symbols:
                continue
            signal = self._signal(symbol, market_snapshot, dataset)
            if signal is not None:
                side, conditions = signal
                candidates.append(
                    (
                        len(conditions),
                        market_snapshot.ai500_score or 0.0,
                        symbol,
                        side,
                        conditions,
                    )
                )
        if not candidates:
            return ()
        _count, _score, symbol, side, conditions = max(candidates)
        action = self._entry_action(
            symbol=symbol,
            side=side,
            reasons=conditions,
            market_snapshot=snapshot.symbols[symbol],
            dataset=dataset,
            account=account,
        )
        return (action,) if action else ()

    def _signal(
        self,
        symbol: str,
        snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
    ) -> tuple[str, list[str]] | None:
        decision_bars = dataset.series(symbol, "15m")
        one_hour = dataset.series(symbol, "1h")
        four_hour = dataset.series(symbol, "4h")
        if min(len(decision_bars), len(one_hour), len(four_hour)) < 20:
            return None
        decision_features = build_features(decision_bars)
        one_features = build_features(one_hour)
        four_features = build_features(four_hour)
        current = decision_bars[-1]
        previous = decision_bars[-2]
        feature = decision_features[-1]
        rsi_values = [item.rsi14 for item in (one_features[-1], four_features[-1]) if item.rsi14 is not None]
        bullish = current.close > current.open
        bearish = current.close < current.open

        top: list[str] = []
        bottom: list[str] = []
        if (
            self.config.use_rsi
            and rsi_values
            and max(rsi_values) >= self.config.rsi_overbought
            and bearish
        ):
            top.append("rsi_reversal")
        if (
            self.config.use_rsi
            and rsi_values
            and min(rsi_values) <= self.config.rsi_oversold
            and bullish
        ):
            bottom.append("rsi_reversal")
        body = max(abs(current.close - current.open), current.close * 1e-6)
        volume_ratio = current.volume / feature.volume_sma20 if feature.volume_sma20 else 0.0
        previous_midpoint = (previous.open + previous.close) / 2.0
        upper_wick = current.high - max(current.open, current.close)
        lower_wick = min(current.open, current.close) - current.low
        if self.config.use_volume_wick and (
            volume_ratio >= self.config.volume_ratio
            and upper_wick / body >= self.config.wick_body_ratio
            and current.close < previous_midpoint
        ):
            top.append("volume_upper_wick")
        if self.config.use_volume_wick and (
            volume_ratio >= self.config.volume_ratio
            and lower_wick / body >= self.config.wick_body_ratio
            and current.close > previous_midpoint
        ):
            bottom.append("volume_lower_wick")
        if self.config.use_bollinger:
            band_signal = _bollinger_reentry(
                decision_bars,
                feature,
                period=self.config.bollinger_period,
                deviations=self.config.bollinger_stddev,
            )
            if band_signal == "short":
                top.append("bollinger_ema_reentry")
            elif band_signal == "long":
                bottom.append("bollinger_ema_reentry")
        if self.config.use_positioning:
            oi_changes = snapshot.metadata.get("open_interest_changes_pct", {})
            if isinstance(oi_changes, dict):
                oi_rising = max(
                    (float(oi_changes.get(key, 0.0)) for key in ("1H", "4H")),
                    default=0.0,
                )
                if oi_rising >= self.config.oi_change_threshold and current.close <= previous.close:
                    top.append("oi_price_divergence")
            netflow = snapshot.metadata.get("institution_netflow", {})
            if isinstance(netflow, dict):
                short_flow = float(netflow.get("5M", netflow.get("15M", 0.0)))
                long_flow = float(netflow.get("1H", netflow.get("4H", 0.0)))
                if short_flow > 0 >= long_flow:
                    bottom.append("netflow_turn")
        if (
            len(top) >= self.config.minimum_confirmations
            and len(top) >= len(bottom)
        ):
            return "short", top
        if len(bottom) >= self.config.minimum_confirmations:
            return "long", bottom
        return None

    def _entry_action(
        self,
        *,
        symbol: str,
        side: str,
        reasons: list[str],
        market_snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
        account: PortfolioSnapshot,
    ) -> VergexAction | None:
        price = market_snapshot.current_price
        bars = dataset.series(symbol, "15m")
        features = build_features(bars)
        if price is None or not features or features[-1].atr14 is None:
            return None
        atr = float(features[-1].atr14)
        recent = bars[-4:]
        if side == "long":
            structure = min(bar.low for bar in recent)
            stop = min(structure, price - atr * self.config.atr_stop_multiple)
            risk_distance = price - stop
            target = price + risk_distance * self.config.reward_risk
            name = "open_long"
        else:
            structure = max(bar.high for bar in recent)
            stop = max(structure, price + atr * self.config.atr_stop_multiple)
            risk_distance = stop - price
            target = price - risk_distance * self.config.reward_risk
            name = "open_short"
        quantity = _risk_quantity(
            equity=account.equity,
            price=price,
            risk_distance=risk_distance,
            risk_fraction=self.config.risk_fraction * self.config.risk_sizing_buffer,
            max_notional_fraction=self.config.max_notional_fraction,
        )
        if quantity <= 0 or price * quantity < (market_snapshot.min_order_notional or 0.0):
            return None
        return VergexAction(
            name=name,
            call_id=f"code-{symbol}-{side}",
            symbol=symbol,
            quantity=quantity,
            quantity_type="COINS",
            leverage=self.config.leverage,
            stop_loss=stop,
            take_profit=target,
            confidence=min(100, len(reasons) * 25),
            reasoning="+".join(reasons)[:100],
            take_profit_fraction=0.5,
        )


class NexusTrendStrategy:
    def __init__(self, config: NexusStrategyConfig | None = None) -> None:
        self.config = config or NexusStrategyConfig()
        self._last_entry_signal: dict[str, datetime] = {}

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        dataset = market.to_dataset()
        if account.pending_orders:
            return ()
        for position in sorted(
            account.positions,
            key=lambda item: (item.symbol, item.opened_at, item.position_id),
        ):
            bars = dataset.series(position.symbol, "1h")
            features = build_features(bars)
            if len(features) < 2:
                continue
            latest = features[-1]
            bearish = latest.candle.close < latest.candle.open
            trend_broken = (
                latest.ema20 is not None and latest.candle.close < latest.ema20
            )
            if bearish or trend_broken:
                return (
                    VergexAction(
                        name="close_position",
                        call_id=f"code-close-{position.position_id}",
                        symbol=position.symbol,
                        side=position.side,
                        position_id=position.position_id,
                        reasoning="1h_bearish" if bearish else "1h_trend_broken",
                    ),
                )
        held = {position.symbol for position in account.positions}
        ranked = sorted(
            snapshot.symbols.values(),
            key=lambda item: (item.ai500_score or 0.0, item.symbol),
            reverse=True,
        )
        for market_snapshot in ranked:
            if market_snapshot.symbol in held or market_snapshot.symbol in snapshot.excluded_symbols:
                continue
            action = self._entry(market_snapshot, dataset, account)
            if action is not None:
                return (action,)
        return ()

    def _entry(
        self,
        snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
        account: PortfolioSnapshot,
    ) -> VergexAction | None:
        bars = dataset.series(snapshot.symbol, "1h")
        features = build_features(bars)
        if len(features) < 2 or snapshot.current_price is None:
            return None
        latest = features[-1]
        previous = features[-2]
        if self._last_entry_signal.get(snapshot.symbol) == latest.candle.timestamp:
            return None
        if (
            latest.ema20 is None
            or previous.ema20 is None
            or latest.atr14 is None
            or (
                self.config.require_bullish_candle
                and latest.candle.close <= latest.candle.open
            )
            or (
                self.config.require_price_above_ema
                and latest.candle.close <= latest.ema20
            )
            or (self.config.require_ema_rising and latest.ema20 <= previous.ema20)
        ):
            return None
        price = snapshot.current_price
        structure = min(bar.low for bar in bars[-3:])
        stop = min(structure, price - latest.atr14 * self.config.atr_stop_multiple)
        risk_distance = price - stop
        quantity = _risk_quantity(
            equity=account.equity,
            price=price,
            risk_distance=risk_distance,
            risk_fraction=self.config.risk_fraction * self.config.risk_sizing_buffer,
            max_notional_fraction=self.config.max_notional_fraction,
        )
        if quantity <= 0 or price * quantity < (snapshot.min_order_notional or 0.0):
            return None
        self._last_entry_signal[snapshot.symbol] = latest.candle.timestamp
        return VergexAction(
            name="open_long",
            call_id=f"code-{snapshot.symbol}-long",
            symbol=snapshot.symbol,
            quantity=quantity,
            quantity_type="COINS",
            leverage=self.config.leverage,
            stop_loss=stop,
            reasoning="1h_bullish_ema20_up",
        )


class HugeIncreaseRegimeStrategy:
    """Trade prompt candidates only after deterministic trend/range classification."""

    def __init__(self, config: HugeIncreaseStrategyConfig | None = None) -> None:
        self.config = config or HugeIncreaseStrategyConfig()

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        dataset = market.to_dataset()
        if account.pending_orders:
            return ()
        exit_action = self._exit(account, dataset)
        if exit_action is not None:
            return (exit_action,)
        held = {position.symbol for position in account.positions}
        candidates: list[tuple[float, str, str, str]] = []
        for symbol in sorted(snapshot.symbols):
            if symbol in held or symbol in snapshot.excluded_symbols:
                continue
            signal = self._signal(symbol, dataset)
            if signal is not None:
                side, regime, strength = signal
                candidates.append((strength, symbol, side, regime))
        if not candidates:
            return ()
        _strength, symbol, side, regime = max(candidates)
        action = self._entry(
            symbol=symbol,
            side=side,
            regime=regime,
            snapshot=snapshot.symbols[symbol],
            dataset=dataset,
            account=account,
        )
        return (action,) if action is not None else ()

    def _signal(
        self, symbol: str, dataset: MarketDataset
    ) -> tuple[str, str, float] | None:
        five = build_features(dataset.series(symbol, "5m"))
        fifteen = build_features(dataset.series(symbol, "15m"))
        hourly = build_features(dataset.series(symbol, "1h"))
        if min(len(five), len(fifteen), len(hourly)) < 2:
            return None
        fast = five[-1]
        fast_previous = five[-2]
        medium = fifteen[-1]
        slow = hourly[-1]
        if any(
            value is None
            for value in (
                fast.atr14,
                fast.volume_sma20,
                medium.ema20,
                medium.rsi14,
                medium.atr14,
                slow.ema20,
                slow.ema20_previous,
                slow.ema50,
            )
        ):
            return None
        volume_average = float(fast.volume_sma20)
        volume_ratio = fast.candle.volume / volume_average if volume_average > 0 else 0.0
        if self.config.require_volume and volume_ratio < self.config.volume_ratio:
            return None
        slow_gap_pct = abs(float(slow.ema20) - float(slow.ema50)) / slow.candle.close * 100
        bullish_fast = (
            fast.candle.close > fast.candle.open
            and fast.candle.close > fast_previous.candle.close
        )
        bearish_fast = (
            fast.candle.close < fast.candle.open
            and fast.candle.close < fast_previous.candle.close
        )
        trending = slow_gap_pct >= self.config.trend_gap_min_pct
        if self.config.use_trend and trending:
            long_trend = (
                float(slow.ema20) > float(slow.ema50)
                and float(slow.ema20) > float(slow.ema20_previous)
                and slow.candle.close > float(slow.ema20)
            )
            short_trend = (
                float(slow.ema20) < float(slow.ema50)
                and float(slow.ema20) < float(slow.ema20_previous)
                and slow.candle.close < float(slow.ema20)
            )
            pullback_distance = self.config.pullback_atr_multiple * float(medium.atr14)
            if (
                long_trend
                and medium.candle.low <= float(medium.ema20) + pullback_distance
                and medium.candle.close >= float(medium.ema20)
                and bullish_fast
            ):
                return "long", "trend_pullback", slow_gap_pct + volume_ratio
            if (
                short_trend
                and medium.candle.high >= float(medium.ema20) - pullback_distance
                and medium.candle.close <= float(medium.ema20)
                and bearish_fast
            ):
                return "short", "trend_pullback", slow_gap_pct + volume_ratio
            return None
        if not self.config.use_range:
            return None
        bars = dataset.series(symbol, "15m")
        if len(bars) < self.config.range_lookback:
            return None
        recent = bars[-self.config.range_lookback :]
        range_low = min(bar.low for bar in recent)
        range_high = max(bar.high for bar in recent)
        width = range_high - range_low
        if width <= 0:
            return None
        lower_edge = range_low + width * self.config.range_edge_fraction
        upper_edge = range_high - width * self.config.range_edge_fraction
        if (
            medium.candle.close <= lower_edge
            and float(medium.rsi14) <= self.config.range_rsi_low
            and bullish_fast
        ):
            return "long", "range_edge", volume_ratio
        if (
            medium.candle.close >= upper_edge
            and float(medium.rsi14) >= self.config.range_rsi_high
            and bearish_fast
        ):
            return "short", "range_edge", volume_ratio
        return None


    def _entry(
        self,
        *,
        symbol: str,
        side: str,
        regime: str,
        snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
        account: PortfolioSnapshot,
    ) -> VergexAction | None:
        price = snapshot.current_price
        bars = dataset.series(symbol, "15m")
        features = build_features(bars)
        if price is None or not features or features[-1].atr14 is None:
            return None
        atr = float(features[-1].atr14)
        recent = bars[-self.config.range_lookback :]
        if side == "long":
            structure = min(bar.low for bar in recent[-4:])
            stop = min(structure, price - atr * self.config.atr_stop_multiple)
            risk_distance = price - stop
            target = price + risk_distance * (
                self.config.trend_reward_risk
                if regime == "trend_pullback"
                else self.config.range_reward_risk
            )
            name = "open_long"
        else:
            structure = max(bar.high for bar in recent[-4:])
            stop = max(structure, price + atr * self.config.atr_stop_multiple)
            risk_distance = stop - price
            target = price - risk_distance * (
                self.config.trend_reward_risk
                if regime == "trend_pullback"
                else self.config.range_reward_risk
            )
            name = "open_short"
        quantity = _risk_quantity(
            equity=account.equity,
            price=price,
            risk_distance=risk_distance,
            risk_fraction=self.config.risk_fraction * self.config.risk_sizing_buffer,
            max_notional_fraction=self.config.max_notional_fraction,
        )
        if (
            target <= 0
            or quantity <= 0
            or price * quantity < (snapshot.min_order_notional or 0.0)
        ):
            return None
        return VergexAction(
            name=name,
            call_id=f"code-{symbol}-{regime}-{side}",
            symbol=symbol,
            quantity=quantity,
            quantity_type="COINS",
            leverage=self.config.leverage,
            stop_loss=stop,
            take_profit=target,
            confidence=75 if regime == "trend_pullback" else 65,
            reasoning=regime,
            take_profit_fraction=1.0,
        )

    @staticmethod
    def _exit(
        account: PortfolioSnapshot, dataset: MarketDataset
    ) -> VergexAction | None:
        for position in sorted(
            account.positions,
            key=lambda item: (item.symbol, item.opened_at, item.position_id),
        ):
            features = build_features(dataset.series(position.symbol, "1h"))
            if not features or features[-1].ema20 is None:
                continue
            latest = features[-1]
            reversed_momentum = (
                position.side == "long"
                and latest.candle.close < latest.candle.open
                and latest.candle.close < float(latest.ema20)
            ) or (
                position.side == "short"
                and latest.candle.close > latest.candle.open
                and latest.candle.close > float(latest.ema20)
            )
            if reversed_momentum:
                return VergexAction(
                    name="close_position",
                    call_id=f"code-close-{position.position_id}",
                    symbol=position.symbol,
                    side=position.side,
                    position_id=position.position_id,
                    reasoning="1h_reverse_momentum",
                )
        return None


class HighOiNetflowTrendStrategy:
    """Trade completed-candle trend pullbacks confirmed by captured netflow."""

    def __init__(self, config: HighOiStrategyConfig | None = None) -> None:
        self.config = config or HighOiStrategyConfig()

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        dataset = market.to_dataset()
        if account.pending_orders:
            return ()
        exit_action = HugeIncreaseRegimeStrategy._exit(account, dataset)
        if exit_action is not None:
            return (exit_action,)
        held = {position.symbol for position in account.positions}
        candidates: list[tuple[float, str, str]] = []
        for symbol in sorted(snapshot.symbols):
            if symbol in held or symbol in snapshot.excluded_symbols:
                continue
            signal = self._signal(snapshot.symbols[symbol], dataset)
            if signal is not None:
                side, strength = signal
                candidates.append((strength, symbol, side))
        if not candidates:
            return ()
        _strength, symbol, side = max(candidates)
        action = self._entry(
            symbol=symbol,
            side=side,
            snapshot=snapshot.symbols[symbol],
            dataset=dataset,
            account=account,
        )
        return (action,) if action is not None else ()

    def _signal(
        self, snapshot: VergexSymbolSnapshot, dataset: MarketDataset
    ) -> tuple[str, float] | None:
        symbol = snapshot.symbol
        five = build_features(dataset.series(symbol, "5m"))
        fifteen = build_features(dataset.series(symbol, "15m"))
        hourly = build_features(dataset.series(symbol, "1h"))
        if min(len(five), len(fifteen), len(hourly)) < 2:
            return None
        fast = five[-1]
        fast_previous = five[-2]
        medium = fifteen[-1]
        slow = hourly[-1]
        if any(
            value is None
            for value in (
                fast.volume_sma20,
                medium.ema20,
                medium.atr14,
                slow.ema20,
                slow.ema20_previous,
                slow.ema50,
            )
        ):
            return None
        volume_average = float(fast.volume_sma20)
        volume_ratio = fast.candle.volume / volume_average if volume_average > 0 else 0.0
        if self.config.require_volume and volume_ratio < self.config.volume_ratio:
            return None
        flow_value = snapshot.metadata.get("signal_flow_usd")
        flow = float(flow_value) if isinstance(flow_value, (int, float)) else None
        if self.config.use_signal_flow and (
            flow is None or abs(flow) < self.config.minimum_signal_flow_usd
        ):
            return None
        allowed_side = (
            "long"
            if flow is not None and flow > 0
            else "short" if flow is not None and flow < 0 else None
        )
        slow_gap_pct = (
            abs(float(slow.ema20) - float(slow.ema50)) / slow.candle.close * 100
        )
        if slow_gap_pct < self.config.trend_gap_min_pct:
            return None
        long_trend = (
            float(slow.ema20) > float(slow.ema50)
            and float(slow.ema20) > float(slow.ema20_previous)
            and slow.candle.close > float(slow.ema20)
        )
        short_trend = (
            float(slow.ema20) < float(slow.ema50)
            and float(slow.ema20) < float(slow.ema20_previous)
            and slow.candle.close < float(slow.ema20)
        )
        pullback_distance = self.config.pullback_atr_multiple * float(medium.atr14)
        bullish_fast = (
            fast.candle.close > fast.candle.open
            and fast.candle.close > fast_previous.candle.close
        )
        bearish_fast = (
            fast.candle.close < fast.candle.open
            and fast.candle.close < fast_previous.candle.close
        )
        if (
            long_trend
            and allowed_side in (None, "long")
            and medium.candle.low <= float(medium.ema20) + pullback_distance
            and medium.candle.close >= float(medium.ema20)
            and bullish_fast
            and self._oi_confirms(snapshot, "long")
        ):
            return "long", self._strength(slow_gap_pct, volume_ratio, flow)
        if (
            short_trend
            and allowed_side in (None, "short")
            and medium.candle.high >= float(medium.ema20) - pullback_distance
            and medium.candle.close <= float(medium.ema20)
            and bearish_fast
            and self._oi_confirms(snapshot, "short")
        ):
            return "short", self._strength(slow_gap_pct, volume_ratio, flow)
        return None

    def _oi_confirms(self, snapshot: VergexSymbolSnapshot, side: str) -> bool:
        if not self.config.require_oi_confirmation:
            return True
        values = snapshot.metadata.get("open_interest_changes_pct")
        if not isinstance(values, dict):
            return False
        changes = [
            float(values[key])
            for key in ("15M", "1H", "4H")
            if isinstance(values.get(key), (int, float))
        ]
        if not changes:
            return False
        threshold = self.config.minimum_oi_change_pct
        return max(changes) >= threshold if side == "long" else min(changes) <= -threshold

    @staticmethod
    def _strength(slow_gap_pct: float, volume_ratio: float, flow: float | None) -> float:
        flow_score = math.log10(1.0 + abs(flow or 0.0) / 1_000_000.0)
        return slow_gap_pct + volume_ratio + flow_score

    def _entry(
        self,
        *,
        symbol: str,
        side: str,
        snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
        account: PortfolioSnapshot,
    ) -> VergexAction | None:
        price = snapshot.current_price
        features = build_features(dataset.series(symbol, "15m"))
        if price is None or not features or features[-1].atr14 is None:
            return None
        atr = float(features[-1].atr14)
        recent = dataset.series(symbol, "15m")[-4:]
        if len(recent) < 2:
            return None
        if side == "long":
            stop = min(
                min(bar.low for bar in recent),
                price - atr * self.config.atr_stop_multiple,
            )
            risk_distance = price - stop
            target = price + risk_distance * self.config.reward_risk
            name = "open_long"
        else:
            stop = max(
                max(bar.high for bar in recent),
                price + atr * self.config.atr_stop_multiple,
            )
            risk_distance = stop - price
            target = price - risk_distance * self.config.reward_risk
            name = "open_short"
        quantity = _risk_quantity(
            equity=account.equity,
            price=price,
            risk_distance=risk_distance,
            risk_fraction=self.config.risk_fraction * self.config.risk_sizing_buffer,
            max_notional_fraction=self.config.max_notional_fraction,
        )
        if (
            target <= 0
            or quantity <= 0
            or price * quantity < (snapshot.min_order_notional or 0.0)
        ):
            return None
        return VergexAction(
            name=name,
            call_id=f"code-{symbol}-netflow-trend-{side}",
            symbol=symbol,
            quantity=quantity,
            quantity_type="COINS",
            leverage=self.config.leverage,
            stop_loss=stop,
            take_profit=target,
            confidence=75,
            reasoning="netflow_trend_pullback",
            take_profit_fraction=1.0,
        )


class StaticRangeReversalStrategy:
    """Trade fixed-universe range edges using completed-candle confirmations."""

    AUTHORIZED_SYMBOLS = frozenset(
        f"{base}{quote}"
        for base in ("ETH", "BNB", "SOL", "HYPE", "ZEC")
        for quote in ("USDT", "USDC")
    )

    def __init__(self, config: StaticRangeStrategyConfig | None = None) -> None:
        self.config = config or StaticRangeStrategyConfig()

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        dataset = market.to_dataset()
        if account.pending_orders:
            return ()
        exit_action = self._exit(account, dataset)
        if exit_action is not None:
            return (exit_action,)
        held = {position.symbol for position in account.positions}
        candidates: list[tuple[float, str, str]] = []
        for symbol in sorted(snapshot.symbols):
            if (
                symbol not in self.AUTHORIZED_SYMBOLS
                or symbol in held
                or symbol in snapshot.excluded_symbols
            ):
                continue
            signal = self._signal(snapshot.symbols[symbol], dataset)
            if signal is not None:
                side, strength = signal
                candidates.append((strength, symbol, side))
        if not candidates:
            return ()
        _strength, symbol, side = max(candidates)
        action = self._entry(
            symbol=symbol,
            side=side,
            snapshot=snapshot.symbols[symbol],
            dataset=dataset,
            account=account,
        )
        return (action,) if action is not None else ()

    def _signal(
        self, snapshot: VergexSymbolSnapshot, dataset: MarketDataset
    ) -> tuple[str, float] | None:
        fifteen = build_features(dataset.series(snapshot.symbol, "15m"))
        hourly = build_features(dataset.series(snapshot.symbol, "1h"))
        four_hour = build_features(dataset.series(snapshot.symbol, "4h"))
        if min(len(fifteen), len(hourly), len(four_hour)) < 2:
            return None
        fast = fifteen[-1]
        previous = fifteen[-2]
        medium = hourly[-1]
        slow = four_hour[-1]
        if any(
            value is None
            for value in (
                fast.rsi14,
                previous.rsi14,
                fast.macd,
                previous.macd,
                fast.atr14,
                medium.atr14,
                medium.ema20,
                medium.ema50,
                slow.ema20,
                slow.ema20_previous,
                slow.ema50,
            )
        ):
            return None
        price = snapshot.current_price
        levels = self._range_levels(snapshot.symbol, dataset)
        if price is None or levels is None:
            return None
        range_low, range_high = levels
        width = range_high - range_low
        if not range_low <= price <= range_high:
            return None
        if self.config.require_range_regime:
            hourly_gap = abs(float(medium.ema20) - float(medium.ema50)) / price * 100
            slow_gap = abs(float(slow.ema20) - float(slow.ema50)) / price * 100
            slow_slope = (
                abs(float(slow.ema20) / float(slow.ema20_previous) - 1) * 100
            )
            if (
                max(hourly_gap, slow_gap) > self.config.maximum_ema_gap_pct
                or slow_slope > self.config.maximum_ema_slope_pct
            ):
                return None
        if self.config.require_atr_contraction:
            if len(hourly) < 6 or hourly[-6].atr14 is None:
                return None
            if float(medium.atr14) > (
                float(hourly[-6].atr14) * self.config.atr_contraction_tolerance
            ):
                return None

        lower_edge = range_low + width * self.config.range_edge_fraction
        upper_edge = range_high - width * self.config.range_edge_fraction
        if price <= lower_edge:
            confirmations = self._confirmations(snapshot, fast, previous, "long")
            if confirmations >= self.config.minimum_confirmations:
                closeness = (lower_edge - price) / width
                return "long", confirmations + closeness
        if price >= upper_edge:
            confirmations = self._confirmations(snapshot, fast, previous, "short")
            if confirmations >= self.config.minimum_confirmations:
                closeness = (price - upper_edge) / width
                return "short", confirmations + closeness
        return None

    def _confirmations(
        self,
        snapshot: VergexSymbolSnapshot,
        current: BarFeatures,
        previous: BarFeatures,
        side: str,
    ) -> int:
        candle = current.candle
        prior = previous.candle
        body = max(abs(candle.close - candle.open), candle.close * 1e-9)
        lower_wick = min(candle.open, candle.close) - candle.low
        upper_wick = candle.high - max(candle.open, candle.close)
        confirmations = 0
        if side == "long":
            if (
                self.config.use_rsi
                and float(previous.rsi14) <= self.config.rsi_low
                and float(current.rsi14) > float(previous.rsi14)
            ):
                confirmations += 1
            bullish_engulf = (
                prior.close < prior.open
                and candle.close > candle.open
                and candle.open <= prior.close
                and candle.close >= prior.open
            )
            if self.config.use_candlestick and (
                lower_wick / body >= self.config.wick_body_ratio or bullish_engulf
            ):
                confirmations += 1
            if (
                self.config.use_macd
                and float(previous.macd) < 0
                and float(current.macd) > float(previous.macd)
            ):
                confirmations += 1
            if self.config.use_positioning and self._positive_netflow(snapshot):
                confirmations += 1
        else:
            if (
                self.config.use_rsi
                and float(previous.rsi14) >= self.config.rsi_high
                and float(current.rsi14) < float(previous.rsi14)
            ):
                confirmations += 1
            bearish_engulf = (
                prior.close > prior.open
                and candle.close < candle.open
                and candle.open >= prior.close
                and candle.close <= prior.open
            )
            if self.config.use_candlestick and (
                upper_wick / body >= self.config.wick_body_ratio or bearish_engulf
            ):
                confirmations += 1
            if (
                self.config.use_macd
                and float(previous.macd) > 0
                and float(current.macd) < float(previous.macd)
            ):
                confirmations += 1
            if self.config.use_positioning and self._oi_price_stall(
                snapshot, current, previous
            ):
                confirmations += 1
        return confirmations

    @staticmethod
    def _positive_netflow(snapshot: VergexSymbolSnapshot) -> bool:
        values = snapshot.metadata.get("institution_netflow")
        return isinstance(values, dict) and any(
            isinstance(value, (int, float)) and value > 0 for value in values.values()
        )

    @staticmethod
    def _oi_price_stall(
        snapshot: VergexSymbolSnapshot,
        current: BarFeatures,
        previous: BarFeatures,
    ) -> bool:
        values = snapshot.metadata.get("open_interest_changes_pct")
        return (
            isinstance(values, dict)
            and any(
                isinstance(value, (int, float)) and value > 0
                for value in values.values()
            )
            and current.candle.close <= previous.candle.close
        )

    def _range_levels(
        self, symbol: str, dataset: MarketDataset
    ) -> tuple[float, float] | None:
        bars = dataset.series(symbol, "1h")
        if len(bars) < self.config.range_lookback:
            return None
        recent = bars[-self.config.range_lookback :]
        low = min(candle.low for candle in recent)
        high = max(candle.high for candle in recent)
        return (low, high) if high > low else None

    def _entry(
        self,
        *,
        symbol: str,
        side: str,
        snapshot: VergexSymbolSnapshot,
        dataset: MarketDataset,
        account: PortfolioSnapshot,
    ) -> VergexAction | None:
        price = snapshot.current_price
        levels = self._range_levels(symbol, dataset)
        features = build_features(dataset.series(symbol, "15m"))
        if price is None or levels is None or not features or features[-1].atr14 is None:
            return None
        range_low, range_high = levels
        midpoint = (range_low + range_high) / 2
        atr = float(features[-1].atr14)
        if side == "long":
            stop = range_low - atr * self.config.stop_atr_buffer
            target = midpoint
            risk_distance = price - stop
            reward_distance = target - price
            name = "open_long"
        else:
            stop = range_high + atr * self.config.stop_atr_buffer
            target = midpoint
            risk_distance = stop - price
            reward_distance = price - target
            name = "open_short"
        if (
            stop <= 0
            or target <= 0
            or risk_distance <= 0
            or reward_distance / risk_distance < self.config.minimum_reward_risk
        ):
            return None
        quantity = _risk_quantity(
            equity=account.equity,
            price=price,
            risk_distance=risk_distance,
            risk_fraction=self.config.risk_fraction * self.config.risk_sizing_buffer,
            max_notional_fraction=self.config.max_notional_fraction,
        )
        if quantity <= 0 or price * quantity < (snapshot.min_order_notional or 0.0):
            return None
        return VergexAction(
            name=name,
            call_id=f"code-{symbol}-static-range-{side}",
            symbol=symbol,
            quantity=quantity,
            quantity_type="COINS",
            leverage=self.config.leverage,
            stop_loss=stop,
            take_profit=target,
            confidence=70,
            reasoning="static_range_edge_reversal",
            take_profit_fraction=1.0,
        )

    def _exit(
        self, account: PortfolioSnapshot, dataset: MarketDataset
    ) -> VergexAction | None:
        for position in sorted(
            account.positions,
            key=lambda item: (item.symbol, item.opened_at, item.position_id),
        ):
            bars = dataset.series(position.symbol, "1h")
            if len(bars) < self.config.range_lookback + 1:
                continue
            reference = bars[-self.config.range_lookback - 1 : -1]
            latest = bars[-1]
            broke_range = (
                position.side == "long"
                and latest.close < min(candle.low for candle in reference)
            ) or (
                position.side == "short"
                and latest.close > max(candle.high for candle in reference)
            )
            if broke_range:
                return VergexAction(
                    name="close_position",
                    call_id=f"code-close-{position.position_id}",
                    symbol=position.symbol,
                    side=position.side,
                    position_id=position.position_id,
                    reasoning="static_range_break",
                )
        return None


def _ai500_exit(account: PortfolioSnapshot, dataset: MarketDataset) -> VergexAction | None:
    for position in sorted(
        account.positions,
        key=lambda item: (item.symbol, item.opened_at, item.position_id),
    ):
        bars = dataset.series(position.symbol, "1h")
        features = build_features(bars)
        if not features or features[-1].ema20 is None:
            continue
        latest = features[-1]
        reverse = (
            position.side == "long"
            and latest.candle.close < latest.candle.open
            and latest.candle.close < latest.ema20
        ) or (
            position.side == "short"
            and latest.candle.close > latest.candle.open
            and latest.candle.close > latest.ema20
        )
        if reverse:
            return VergexAction(
                name="close_position",
                call_id=f"code-close-{position.position_id}",
                symbol=position.symbol,
                side=position.side,
                position_id=position.position_id,
                reasoning="1h_structure_reversal",
            )
    return None


def _bollinger_reentry(
    bars: tuple[Candle, ...],
    feature: BarFeatures,
    *,
    period: int,
    deviations: float,
) -> str | None:
    if len(bars) < period + 1 or feature.ema20 is None:
        return None
    previous_window = [bar.close for bar in bars[-period - 1 : -1]]
    current_window = [bar.close for bar in bars[-period:]]
    previous_mean = statistics.fmean(previous_window)
    current_mean = statistics.fmean(current_window)
    previous_std = statistics.pstdev(previous_window)
    current_std = statistics.pstdev(current_window)
    previous_close = bars[-2].close
    current_close = bars[-1].close
    if (
        previous_close > previous_mean + deviations * previous_std
        and current_close < current_mean + deviations * current_std
        and current_close < feature.ema20
    ):
        return "short"
    if (
        previous_close < previous_mean - deviations * previous_std
        and current_close > current_mean - deviations * current_std
        and current_close > feature.ema20
    ):
        return "long"
    return None


def _risk_quantity(
    *,
    equity: float,
    price: float,
    risk_distance: float,
    risk_fraction: float,
    max_notional_fraction: float,
) -> float:
    if not all(math.isfinite(value) and value > 0 for value in (equity, price, risk_distance)):
        return 0.0
    by_risk = equity * risk_fraction / risk_distance
    by_notional = equity * max_notional_fraction / price
    return min(by_risk, by_notional)
