from __future__ import annotations

from dataclasses import dataclass

from .models import Candle


@dataclass(frozen=True)
class BarFeatures:
    candle: Candle
    ema20: float | None
    ema20_previous: float | None
    ema50: float | None
    macd: float | None
    rsi14: float | None
    atr14: float | None
    volume_sma20: float | None


def build_features(candles: tuple[Candle, ...] | list[Candle]) -> tuple[BarFeatures, ...]:
    if not candles:
        return ()
    closes = [candle.close for candle in candles]
    volumes = [candle.volume for candle in candles]
    ema12 = _ema(closes, 12)
    ema20 = _ema(closes, 20)
    ema26 = _ema(closes, 26)
    ema50 = _ema(closes, 50)
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(candles, 14)
    volume_sma20 = _sma(volumes, 20)
    features: list[BarFeatures] = []
    for index, candle in enumerate(candles):
        macd = None
        if ema12[index] is not None and ema26[index] is not None:
            macd = ema12[index] - ema26[index]
        features.append(
            BarFeatures(
                candle=candle,
                ema20=ema20[index],
                ema20_previous=ema20[index - 1] if index > 0 else None,
                ema50=ema50[index],
                macd=macd,
                rsi14=rsi14[index],
                atr14=atr14[index],
                volume_sma20=volume_sma20[index],
            )
        )
    return tuple(features)


def _ema(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    value = sum(values[:period]) / period
    result[period - 1] = value
    multiplier = 2.0 / (period + 1)
    for index in range(period, len(values)):
        value = (values[index] - value) * multiplier + value
        result[index] = value
    return result


def _sma(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    running = 0.0
    for index, value in enumerate(values):
        running += value
        if index >= period:
            running -= values[index - period]
        if index >= period - 1:
            result[index] = running / period
    return result


def _rsi(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return result
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    result[period] = _rsi_value(average_gain, average_loss)
    for index in range(period + 1, len(values)):
        average_gain = (average_gain * (period - 1) + gains[index - 1]) / period
        average_loss = (average_loss * (period - 1) + losses[index - 1]) / period
        result[index] = _rsi_value(average_gain, average_loss)
    return result


def _rsi_value(average_gain: float, average_loss: float) -> float:
    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0
    relative_strength = average_gain / average_loss
    return 100.0 - 100.0 / (1.0 + relative_strength)


def _atr(candles: tuple[Candle, ...] | list[Candle], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(candles)
    if len(candles) < period:
        return result
    true_ranges: list[float] = []
    for index, candle in enumerate(candles):
        if index == 0:
            true_ranges.append(candle.high - candle.low)
        else:
            previous_close = candles[index - 1].close
            true_ranges.append(
                max(
                    candle.high - candle.low,
                    abs(candle.high - previous_close),
                    abs(candle.low - previous_close),
                )
            )
    value = sum(true_ranges[:period]) / period
    result[period - 1] = value
    for index in range(period, len(candles)):
        value = (value * (period - 1) + true_ranges[index]) / period
        result[index] = value
    return result
