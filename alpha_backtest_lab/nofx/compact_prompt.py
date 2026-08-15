from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .account import AccountSnapshot
from .indicators import BarFeatures, build_features
from .models import Candle, NofxSnapshot
from .prompt import render_account_state
from .timeline import RollingMarketState


COMPACT_PROMPT_VERSION = "nofx-compact-v1"
TIMEFRAMES = ("15m", "30m", "1h", "4h")


@dataclass(frozen=True)
class CompactPromptConfig:
    recent_15m_bars: int = 6
    chars_per_token_estimate: float = 1.5

    def __post_init__(self) -> None:
        if not 1 <= self.recent_15m_bars <= 12:
            raise ValueError("recent_15m_bars must be between 1 and 12")
        if self.chars_per_token_estimate <= 0:
            raise ValueError("chars_per_token_estimate must be positive")


class CompactPromptBuilder:
    """Builds a bounded feature prompt from first-observed completed candles."""

    def __init__(self, config: CompactPromptConfig | None = None) -> None:
        self.config = config or CompactPromptConfig()
        self._feature_cache: dict[
            tuple[str, str],
            tuple[tuple[int, datetime, tuple[float, float, float, float, float]], tuple[BarFeatures, ...]],
        ] = {}
        self._counters: Counter[str] = Counter()

    def render(
        self,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> str:
        payload = self.payload(snapshot, account, market)
        account_line, positions = render_account_state(account)
        candidates = ", ".join(sorted(snapshot.symbols))
        compact_json = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        rendered = (
            f"Time: {snapshot.market_time.isoformat()}\n"
            f"Decision captured at: {account.as_of.isoformat()}\n\n"
            f"{account_line}\n\n{positions}\n\n"
            f"## Candidate Coins ({len(snapshot.symbols)} coins)\n{candidates}\n\n"
            "## Completed Market Features\n"
            "Only `px` is an intrabar observation. All `tf` indicators and `r15` bars are "
            "recomputed from candles completed and first observed by the decision time.\n"
            "Keys: px=current price, oi=open interest [latest,average], fr=funding rate, "
            "t=last close time, d=trend, ep=EMA20 slope %, ap=ATR %, vr=volume/SMA20, "
            "rp=one-bar return %, r15=[time,open,high,low,close,volume].\n"
            f"COMPLETED_MARKET_FEATURES_JSON:{compact_json}\n"
        )
        self._counters["prompts_rendered"] += 1
        self._counters["rendered_chars"] += len(rendered)
        self._counters["max_rendered_chars"] = max(
            self._counters["max_rendered_chars"], len(rendered)
        )
        return rendered

    def payload(
        self,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> dict[str, Any]:
        dataset = market.to_dataset()
        feature_sets: dict[tuple[str, str], tuple[BarFeatures, ...]] = {}
        for key, candles in dataset.candles.items():
            if not candles:
                continue
            signature = (len(candles), candles[-1].timestamp, candles[-1].price_tuple())
            cached = self._feature_cache.get(key)
            if cached is None or cached[0] != signature:
                cached = (signature, build_features(candles))
                self._feature_cache[key] = cached
                self._counters["feature_series_rebuilt"] += 1
            feature_sets[key] = cached[1]

        symbols: dict[str, Any] = {}
        for symbol in sorted(snapshot.symbols):
            source = snapshot.symbols[symbol]
            frames: dict[str, Any] = {}
            for timeframe in TIMEFRAMES:
                features = feature_sets.get((symbol, timeframe), ())
                if not features:
                    continue
                latest = features[-1]
                if latest.candle.close_time > account.as_of:
                    raise ValueError("compact prompt attempted to include an unclosed candle")
                previous = features[-2] if len(features) > 1 else None
                frames[timeframe] = _feature_row(latest, previous)
            recent = dataset.candles.get((symbol, "15m"), ())[-self.config.recent_15m_bars :]
            symbols[symbol] = {
                "px": _number(source.current_price),
                "oi": [_number(source.open_interest_latest), _number(source.open_interest_average)],
                "fr": _number(source.funding_rate),
                "tf": frames,
                "r15": [_candle_row(candle) for candle in recent],
            }
        return {
            "v": COMPACT_PROMPT_VERSION,
            "asof": account.as_of.isoformat(),
            "market_time": snapshot.market_time.isoformat(),
            "symbols": symbols,
        }

    def stats(self) -> dict[str, int | float]:
        rendered = self._counters["prompts_rendered"]
        total_chars = self._counters["rendered_chars"]
        return {
            **dict(self._counters),
            "average_rendered_chars": round(total_chars / rendered, 2) if rendered else 0.0,
        }

    def latest_feature(self, symbol: str, timeframe: str) -> BarFeatures | None:
        cached = self._feature_cache.get((symbol, timeframe))
        return cached[1][-1] if cached and cached[1] else None

    def estimate_tokens(self, system_prompt: str, user_prompt: str, suffix: str = "") -> int:
        total_chars = len(system_prompt) + len(user_prompt) + len(suffix)
        return max(1, math.ceil(total_chars / self.config.chars_per_token_estimate))


def _feature_row(current: BarFeatures, previous: BarFeatures | None) -> dict[str, Any]:
    candle = current.candle
    ema_slope = None
    if current.ema20 is not None and current.ema20_previous not in (None, 0):
        ema_slope = (current.ema20 / current.ema20_previous - 1.0) * 100.0
    atr_pct = current.atr14 / candle.close * 100.0 if current.atr14 and candle.close else None
    volume_ratio = (
        candle.volume / current.volume_sma20
        if current.volume_sma20 not in (None, 0)
        else None
    )
    return_pct = (
        (candle.close / previous.candle.close - 1.0) * 100.0
        if previous and previous.candle.close
        else None
    )
    return {
        "t": candle.close_time.isoformat(),
        "o": _number(candle.open),
        "h": _number(candle.high),
        "l": _number(candle.low),
        "c": _number(candle.close),
        "v": _number(candle.volume),
        "e20": _number(current.ema20),
        "e50": _number(current.ema50),
        "ep": _number(ema_slope),
        "m": _number(current.macd),
        "r": _number(current.rsi14),
        "a": _number(current.atr14),
        "ap": _number(atr_pct),
        "vr": _number(volume_ratio),
        "rp": _number(return_pct),
        "d": _trend(current),
    }


def _trend(feature: BarFeatures) -> str:
    if feature.ema20 is None or feature.ema20_previous is None:
        return "na"
    if feature.candle.close > feature.ema20 and feature.ema20 > feature.ema20_previous:
        return "up"
    if feature.candle.close < feature.ema20 and feature.ema20 < feature.ema20_previous:
        return "down"
    return "flat"


def _candle_row(candle: Candle) -> list[str | float | None]:
    return [
        candle.timestamp.strftime("%m-%d %H:%M"),
        _number(candle.open),
        _number(candle.high),
        _number(candle.low),
        _number(candle.close),
        _number(candle.volume),
    ]


def _number(value: float | None) -> float | None:
    return float(f"{value:.8g}") if value is not None else None
