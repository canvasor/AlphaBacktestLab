from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from typing import Any

from alpha_backtest_lab.market import Candle, MarketDataset, RollingMarketState
from alpha_backtest_lab.nofx.indicators import BarFeatures, build_features

from .account import PortfolioSnapshot
from .models import AgentProfile, VergexSnapshot
from .profiles import STATIC_AUTHORIZED_SYMBOLS


COMPACT_PROMPT_VERSION = "vergex-compact-v1"


@dataclass(frozen=True)
class CompactPromptConfig:
    recent_decision_bars: int = 6
    chars_per_token_estimate: float = 1.5

    def __post_init__(self) -> None:
        if not 1 <= self.recent_decision_bars <= 12:
            raise ValueError("recent_decision_bars must be between 1 and 12")
        if self.chars_per_token_estimate <= 0:
            raise ValueError("chars_per_token_estimate must be positive")


class VergexCompactPromptBuilder:
    """Render bounded account and completed-market state for a Vergex LLM policy."""

    def __init__(self, config: CompactPromptConfig | None = None) -> None:
        self.config = config or CompactPromptConfig()
        self._feature_cache: dict[
            tuple[str, str],
            tuple[
                tuple[int, object, tuple[float, float, float, float, float]],
                tuple[BarFeatures, ...],
            ],
        ] = {}
        self._counters: Counter[str] = Counter()

    def render(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
        profile: AgentProfile,
    ) -> str:
        payload = self.payload(snapshot, account, market, profile)
        return self.render_payload(payload)

    def render_payload(self, payload: dict[str, Any]) -> str:
        compact = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        rendered = (
            "The JSON below is the complete authoritative counterfactual state. "
            "Market indicators use only completed candles first observed by `asof`; `px` is the "
            "only intrabar observation. Never use remembered account state or omitted candles.\n"
            f"VERGEX_COUNTERFACTUAL_STATE_JSON:{compact}\n"
        )
        self._counters["prompts_rendered"] += 1
        self._counters["rendered_chars"] += len(rendered)
        self._counters["max_rendered_chars"] = max(
            self._counters["max_rendered_chars"], len(rendered)
        )
        return rendered

    def payload(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
        profile: AgentProfile,
    ) -> dict[str, Any]:
        dataset = market.to_dataset()
        features: dict[tuple[str, str], tuple[BarFeatures, ...]] = {}
        needed = {
            (symbol, timeframe)
            for symbol in snapshot.symbols
            for timeframe in profile.required_timeframes
        }
        for key in self._feature_cache.keys() - needed:
            del self._feature_cache[key]
        for key in sorted(needed):
            candles = dataset.candles.get(key, ())
            if not candles:
                continue
            signature = (len(candles), candles[-1].timestamp, candles[-1].price_tuple())
            cached = self._feature_cache.get(key)
            if cached is None or cached[0] != signature:
                cached = (signature, build_features(candles))
                self._feature_cache[key] = cached
                self._counters["feature_series_rebuilt"] += 1
            features[key] = cached[1]

        symbols: dict[str, Any] = {}
        for symbol in sorted(snapshot.symbols):
            source = snapshot.symbols[symbol]
            frames: dict[str, Any] = {}
            for timeframe in profile.required_timeframes:
                series = features.get((symbol, timeframe), ())
                if not series:
                    continue
                latest = series[-1]
                if latest.candle.close_time > account.as_of:
                    raise ValueError("compact prompt attempted to include an unclosed candle")
                frames[timeframe] = _feature_row(latest, series[-2] if len(series) > 1 else None)
            recent = dataset.series(symbol, profile.decision_timeframe)[
                -self.config.recent_decision_bars :
            ]
            metadata = source.metadata
            eligible = symbol not in snapshot.excluded_symbols
            if profile.agent_name == "static":
                eligible = eligible and symbol in STATIC_AUTHORIZED_SYMBOLS
            symbol_payload = {
                "eligible": eligible,
                "px": _number(source.current_price),
                "score": _number(source.ai500_score),
                "funding": _number(source.funding_rate),
                "oi": _number(source.open_interest_latest),
                "oi_chg": _numeric_mapping(metadata.get("open_interest_changes_pct")),
                "netflow": _numeric_mapping(metadata.get("institution_netflow")),
                "min_notional": _number(source.min_order_notional),
                "min_quantity": _number(source.min_order_quantity),
                "tf": frames,
                "recent": [_candle_row(candle) for candle in recent],
            }
            if profile.agent_name == "highoi":
                symbol_payload["signal_flow"] = _number(
                    metadata.get("signal_flow_usd")
                )
            if profile.agent_name == "static":
                symbol_payload["range"] = _static_range_state(
                    symbol,
                    dataset,
                    features.get((symbol, "1h"), ()),
                    source.current_price,
                )
            symbols[symbol] = symbol_payload
        return {
            "v": COMPACT_PROMPT_VERSION,
            "agent": profile.agent_name,
            "asof": account.as_of.isoformat(),
            "market_time": snapshot.market_time.isoformat(),
            "account": {
                "balance": _number(account.balance),
                "equity": _number(account.equity),
                "available": _number(account.available_balance),
                "margin": _number(account.margin_used),
                "unrealized": _number(account.unrealized_pnl),
                "realized": _number(account.realized_pnl),
                "positions": [_position_row(position) for position in account.positions],
                "orders": [_order_row(order) for order in account.pending_orders],
            },
            "symbols": symbols,
        }

    def estimate_tokens(self, *parts: object) -> int:
        characters = 0
        for part in parts:
            if isinstance(part, str):
                characters += len(part)
            else:
                characters += len(
                    json.dumps(part, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
                )
        return math.ceil(characters / self.config.chars_per_token_estimate)

    def stats(self) -> dict[str, int | float]:
        rendered = self._counters["prompts_rendered"]
        return {
            **dict(self._counters),
            "average_rendered_chars": round(
                self._counters["rendered_chars"] / rendered, 2
            )
            if rendered
            else 0.0,
        }

    def state_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "counters": dict(self._counters),
        }

    def load_state_dict(self, value: dict[str, Any]) -> None:
        if value.get("schema_version") != 1 or not isinstance(
            value.get("counters"), dict
        ):
            raise ValueError("unsupported compact prompt builder state")
        self._counters = Counter(
            {
                str(key): int(item)
                for key, item in value["counters"].items()
            }
        )
        self._feature_cache.clear()


def _feature_row(current: BarFeatures, previous: BarFeatures | None) -> dict[str, Any]:
    candle = current.candle
    ema_slope = None
    if current.ema20 is not None and current.ema20_previous not in {None, 0}:
        ema_slope = (current.ema20 / float(current.ema20_previous) - 1) * 100
    atr_pct = current.atr14 / candle.close * 100 if current.atr14 and candle.close else None
    volume_ratio = (
        candle.volume / current.volume_sma20 if current.volume_sma20 else None
    )
    return {
        "t": candle.close_time.isoformat(),
        "o": _number(candle.open),
        "h": _number(candle.high),
        "l": _number(candle.low),
        "c": _number(candle.close),
        "v": _number(candle.volume),
        "ema20": _number(current.ema20),
        "ema50": _number(current.ema50),
        "ema_slope_pct": _number(ema_slope),
        "macd": _number(current.macd),
        "rsi14": _number(current.rsi14),
        "atr14": _number(current.atr14),
        "atr_pct": _number(atr_pct),
        "volume_ratio": _number(volume_ratio),
        "return_pct": _number(
            (candle.close / previous.candle.close - 1) * 100
            if previous and previous.candle.close
            else None
        ),
    }


def _static_range_state(
    symbol: str,
    dataset: MarketDataset,
    hourly_features: tuple[BarFeatures, ...],
    price: float | None,
) -> dict[str, Any]:
    bars = dataset.series(symbol, "1h")
    windows: dict[str, dict[str, float | None]] = {}
    for lookback in (12, 24, 48):
        if len(bars) < lookback:
            continue
        recent = bars[-lookback:]
        low = min(candle.low for candle in recent)
        high = max(candle.high for candle in recent)
        width = high - low
        windows[str(lookback)] = {
            "low": _number(low),
            "high": _number(high),
            "mid": _number((low + high) / 2),
            "position_pct": _number(
                (price - low) / width * 100
                if price is not None and width > 0
                else None
            ),
        }
    latest_atr = hourly_features[-1].atr14 if hourly_features else None
    reference_atr = hourly_features[-6].atr14 if len(hourly_features) >= 6 else None
    return {
        "windows": windows,
        "atr14": _number(latest_atr),
        "atr14_reference_5h": _number(reference_atr),
        "atr_ratio": _number(
            latest_atr / reference_atr
            if latest_atr is not None and reference_atr not in {None, 0}
            else None
        ),
    }


def _candle_row(candle: Candle) -> list[str | float]:
    return [
        candle.close_time.isoformat(),
        float(_number(candle.open)),
        float(_number(candle.high)),
        float(_number(candle.low)),
        float(_number(candle.close)),
        float(_number(candle.volume)),
    ]


def _position_row(position: object) -> dict[str, Any]:
    return {
        "id": getattr(position, "position_id"),
        "symbol": getattr(position, "symbol"),
        "side": getattr(position, "side"),
        "opened_at": getattr(position, "opened_at").isoformat(),
        "entry": _number(getattr(position, "entry_price")),
        "quantity": _number(getattr(position, "quantity")),
        "leverage": _number(getattr(position, "leverage")),
        "stop": _number(getattr(position, "stop_loss")),
        "target": _number(getattr(position, "take_profit")),
    }


def _order_row(order: object) -> dict[str, Any]:
    action = getattr(order, "action")
    return {
        "id": getattr(order, "order_id"),
        "submitted_at": getattr(order, "submitted_at").isoformat(),
        "action": getattr(action, "name"),
        "symbol": getattr(action, "symbol"),
    }


def _numeric_mapping(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): number
        for key, item in sorted(value.items())
        if (number := _number(item)) is not None
    }


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return float(f"{number:.8g}") if math.isfinite(number) else None
