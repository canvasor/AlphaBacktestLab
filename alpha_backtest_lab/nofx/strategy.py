from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from .dataset import MarketDataset
from .indicators import BarFeatures, build_features


@dataclass(frozen=True)
class StrategyConfig:
    volume_ratio: float = 1.05
    atr_stop_multiple: float = 1.2
    reward_risk: float = 3.2
    long_rsi_min: float = 52.0
    long_rsi_max: float = 72.0
    short_rsi_min: float = 28.0
    short_rsi_max: float = 48.0
    minimum_supporting_signals: int = 2
    risk_fraction: float = 0.005
    max_notional_fraction: float = 0.5
    max_trades_per_day: int = 2
    max_holding_bars: int = 48
    max_signal_delay_minutes: int = 20
    max_entry_delay_minutes: int = 20
    max_position_data_gap_minutes: int = 60

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


@dataclass(frozen=True)
class EntrySignal:
    signal_at: datetime
    symbol: str
    side: str
    reference_price: float
    atr: float
    score: float
    reason: str
    stop_distance_fraction: float | None = None
    reward_risk: float | None = None
    notional_fraction: float | None = None


class NofxTrendStrategy:
    """Mechanical interpretation of the captured NOFX multi-timeframe rules."""

    def __init__(self, config: StrategyConfig | None = None) -> None:
        self.config = config or StrategyConfig()

    def generate_signals(
        self,
        dataset: MarketDataset,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[EntrySignal, ...]:
        feature_sets: dict[tuple[str, str], tuple[BarFeatures, ...]] = {
            key: build_features(candles) for key, candles in dataset.candles.items()
        }
        return self.generate_signals_from_features(feature_sets, start=start, end=end)

    def generate_signals_from_features(
        self,
        feature_sets: dict[tuple[str, str], tuple[BarFeatures, ...]],
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[EntrySignal, ...]:
        higher_indexes = {
            key: _FeatureIndex(features)
            for key, features in feature_sets.items()
            if key[1] in {"30m", "1h", "4h"}
        }
        signals: list[EntrySignal] = []
        symbols = sorted({key[0] for key in feature_sets})
        for symbol in symbols:
            for current in feature_sets.get((symbol, "15m"), ()):
                signal_at = current.candle.observed_at
                if signal_at - current.candle.close_time > timedelta(minutes=self.config.max_signal_delay_minutes):
                    continue
                if start and signal_at < start:
                    continue
                if end and signal_at >= end:
                    continue
                higher = {
                    timeframe: higher_indexes.get((symbol, timeframe), _EMPTY_INDEX).latest(signal_at)
                    for timeframe in ("30m", "1h", "4h")
                }
                signal = self._evaluate(current, higher, signal_at)
                if signal:
                    signals.append(signal)
        return tuple(sorted(signals, key=lambda signal: (signal.signal_at, -signal.score, signal.symbol)))

    def _evaluate(
        self,
        current: BarFeatures,
        higher: dict[str, BarFeatures | None],
        signal_at: datetime,
    ) -> EntrySignal | None:
        required = (
            current.ema20,
            current.ema20_previous,
            current.macd,
            current.rsi14,
            current.atr14,
            current.volume_sma20,
        )
        if any(value is None for value in required) or any(higher[tf] is None for tf in higher):
            return None
        frame30 = higher["30m"]
        frame1h = higher["1h"]
        frame4h = higher["4h"]
        assert frame30 and frame1h and frame4h
        if not _feature_ready(frame30) or not _feature_ready(frame1h) or not _feature_ready(frame4h):
            return None

        long = self._long_score(current, frame30, frame1h, frame4h)
        short = self._short_score(current, frame30, frame1h, frame4h)
        if long is None and short is None:
            return None
        side, score, support = ("long", *long) if short is None or (long and long[0] >= short[0]) else ("short", *short)
        return EntrySignal(
            signal_at=signal_at,
            symbol=current.candle.symbol,
            side=side,
            reference_price=current.candle.close,
            atr=float(current.atr14),
            score=score,
            reason=f"{side}: 15m/30m aligned; support={support}; 1h/4h filter passed",
        )

    def _long_score(
        self,
        current: BarFeatures,
        frame30: BarFeatures,
        frame1h: BarFeatures,
        frame4h: BarFeatures,
    ) -> tuple[float, int] | None:
        if not (
            current.candle.close > current.ema20
            and current.ema20 > current.ema20_previous
            and frame30.candle.close > frame30.ema20
            and frame30.macd >= 0
        ):
            return None
        if frame1h.candle.close < frame1h.ema20 and frame1h.macd < 0:
            return None
        if frame4h.candle.close < frame4h.ema20 and frame4h.ema20 < frame4h.ema20_previous and frame4h.macd < 0:
            return None
        support = sum(
            (
                current.macd > 0,
                self.config.long_rsi_min <= current.rsi14 <= self.config.long_rsi_max,
                current.candle.volume >= current.volume_sma20 * self.config.volume_ratio,
            )
        )
        if support < self.config.minimum_supporting_signals:
            return None
        score = support + (current.candle.close / current.ema20 - 1.0) * 100.0
        return score, support

    def _short_score(
        self,
        current: BarFeatures,
        frame30: BarFeatures,
        frame1h: BarFeatures,
        frame4h: BarFeatures,
    ) -> tuple[float, int] | None:
        if not (
            current.candle.close < current.ema20
            and current.ema20 < current.ema20_previous
            and frame30.candle.close < frame30.ema20
            and frame30.macd <= 0
        ):
            return None
        if frame1h.candle.close > frame1h.ema20 and frame1h.macd > 0:
            return None
        if frame4h.candle.close > frame4h.ema20 and frame4h.ema20 > frame4h.ema20_previous and frame4h.macd > 0:
            return None
        support = sum(
            (
                current.macd < 0,
                self.config.short_rsi_min <= current.rsi14 <= self.config.short_rsi_max,
                current.candle.volume >= current.volume_sma20 * self.config.volume_ratio,
            )
        )
        if support < self.config.minimum_supporting_signals:
            return None
        score = support + (current.ema20 / current.candle.close - 1.0) * 100.0
        return score, support


class _FeatureIndex:
    def __init__(self, features: tuple[BarFeatures, ...]) -> None:
        self.features = features
        self.close_times = [feature.candle.close_time for feature in features]

    def latest(self, available_at: datetime) -> BarFeatures | None:
        index = bisect_right(self.close_times, available_at) - 1
        return self.features[index] if index >= 0 else None


_EMPTY_INDEX = _FeatureIndex(())


def _feature_ready(feature: BarFeatures) -> bool:
    return all(
        value is not None
        for value in (feature.ema20, feature.ema20_previous, feature.macd, feature.rsi14)
    )
