from __future__ import annotations

import math
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import requests

from .models import Candle


HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_COIN_BY_SYMBOL = {
    "HYPEUSDT": "HYPE",
    "SUIUSDT": "SUI",
    "ZECUSDT": "ZEC",
}
NOFX_CANDIDATE_SYMBOLS = (
    "BSBUSDT",
    "HYPEUSDT",
    "LABUSDT",
    "SUIUSDT",
    "ZECUSDT",
)
FIFTEEN_MINUTES = timedelta(minutes=15)
MAX_HYPERLIQUID_CANDLES = 5_000


class ExternalMarketError(ValueError):
    pass


@dataclass(frozen=True)
class ExternalCandle:
    symbol: str
    timestamp: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def price_tuple(self) -> tuple[float, float, float, float, float]:
        return (self.open, self.high, self.low, self.close, self.volume)


@dataclass(frozen=True)
class PriceAuditThresholds:
    minimum_matched_candles: int = 100
    minimum_internal_match_ratio: float = 0.98
    minimum_external_match_ratio: float = 0.98
    minimum_prompt_parse_ratio: float = 0.98
    maximum_close_p95_bps: float = 50.0
    maximum_close_bps: float = 200.0

    def __post_init__(self) -> None:
        if self.minimum_matched_candles < 1:
            raise ValueError("minimum_matched_candles must be positive")
        for name in (
            "minimum_internal_match_ratio",
            "minimum_external_match_ratio",
            "minimum_prompt_parse_ratio",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be finite and between 0 and 1")
        for name in ("maximum_close_p95_bps", "maximum_close_bps"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")


class HyperliquidCandleClient:
    """Fetches a bounded 15-minute candle window from Hyperliquid mainnet."""

    def __init__(
        self,
        *,
        endpoint: str = HYPERLIQUID_INFO_URL,
        timeout_seconds: float = 20.0,
        max_retries: int = 1,
        max_network_calls: int = 6,
        delay_seconds: float = 0.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        if max_network_calls < 1:
            raise ValueError("max_network_calls must be positive")
        self.endpoint = endpoint
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.max_network_calls = max_network_calls
        self.delay_seconds = max(0.0, delay_seconds)
        self.network_calls = 0

    def fetch_15m(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
    ) -> tuple[ExternalCandle, ...]:
        symbol = symbol.upper()
        coin = HYPERLIQUID_COIN_BY_SYMBOL.get(symbol)
        if coin is None:
            raise ExternalMarketError(f"no exact Hyperliquid mapping for {symbol}")
        start = _require_utc(start, "start")
        end = _require_utc(end, "end")
        if end <= start:
            raise ExternalMarketError("end must be after start")
        requested_slots = math.ceil((end - start) / FIFTEEN_MINUTES)
        if requested_slots > MAX_HYPERLIQUID_CANDLES:
            raise ExternalMarketError(
                f"requested {requested_slots} candles; Hyperliquid retains at most "
                f"{MAX_HYPERLIQUID_CANDLES} recent candles per interval"
            )

        start_ms = int(start.timestamp() * 1_000)
        end_ms = int(end.timestamp() * 1_000)
        body = {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": "15m",
                "startTime": start_ms,
                "endTime": end_ms,
            },
        }
        response = None
        for attempt in range(self.max_retries + 1):
            if self.network_calls >= self.max_network_calls:
                raise ExternalMarketError(
                    f"external market call budget exhausted after {self.network_calls} attempts"
                )
            self.network_calls += 1
            response = None
            try:
                response = requests.post(
                    self.endpoint,
                    json=body,
                    headers={"Content-Type": "application/json"},
                    timeout=self.timeout_seconds,
                )
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    break
                response.raise_for_status()
            except requests.RequestException:
                retryable = response is None or response.status_code == 429 or response.status_code >= 500
                if not retryable or attempt >= self.max_retries:
                    raise
                time.sleep(min(2**attempt, 4))
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        assert response is not None
        return _parse_hyperliquid_candles(
            response.json(),
            symbol=symbol,
            coin=coin,
            start_ms=start_ms,
            end_ms=end_ms,
        )


@dataclass
class _SymbolAudit:
    internal: dict[datetime, tuple[float, float, float, float, float]] = field(default_factory=dict)
    duplicate_internal: int = 0
    conflicting_internal: int = 0
    exact_ohlc: int = 0
    deviations: dict[str, list[float]] = field(
        default_factory=lambda: {name: [] for name in ("open", "high", "low", "close")}
    )
    volume_ratios: list[float] = field(default_factory=list)
    zero_external_volume: int = 0


class ExternalPriceAudit:
    """Compares first-observed prompt candles with a bounded external reference."""

    def __init__(
        self,
        external_by_symbol: dict[str, Iterable[ExternalCandle]],
        *,
        start: datetime,
        end: datetime,
        thresholds: PriceAuditThresholds | None = None,
        source: str = "hyperliquid-mainnet",
        timeframe: str = "15m",
        external_coverage_scope: str = "window",
    ) -> None:
        self.start = _require_utc(start, "start")
        self.end = _require_utc(end, "end")
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if not source.strip():
            raise ValueError("source must be non-empty")
        if timeframe not in {"5m", "15m"}:
            raise ValueError("external audit timeframe must be 5m or 15m")
        if external_coverage_scope not in {"window", "internal-span", "observed"}:
            raise ValueError(
                "external_coverage_scope must be window, internal-span, or observed"
            )
        self.source = source.strip()
        self.timeframe = timeframe
        self.external_coverage_scope = external_coverage_scope
        self.thresholds = thresholds or PriceAuditThresholds()
        self.external: dict[str, dict[datetime, ExternalCandle]] = {}
        for raw_symbol, candles in external_by_symbol.items():
            symbol = raw_symbol.upper()
            indexed: dict[datetime, ExternalCandle] = {}
            for candle in candles:
                if candle.symbol != symbol:
                    raise ExternalMarketError(
                        f"external candle symbol {candle.symbol} does not match {symbol}"
                    )
                if not self.start <= candle.timestamp < self.end:
                    continue
                previous = indexed.get(candle.timestamp)
                if previous is not None and previous.price_tuple() != candle.price_tuple():
                    raise ExternalMarketError(
                        f"conflicting external candle for {symbol} at {candle.timestamp.isoformat()}"
                    )
                indexed[candle.timestamp] = candle
            self.external[symbol] = indexed
        self._audits = {symbol: _SymbolAudit() for symbol in self.external}
        self.unsupported_internal_candles = 0
        self._largest_close: list[dict[str, Any]] = []

    def consume(self, candle: Candle) -> None:
        if candle.timeframe != self.timeframe or candle.is_current:
            return
        symbol = candle.symbol.upper()
        audit = self._audits.get(symbol)
        if audit is None:
            self.unsupported_internal_candles += 1
            return
        if not self.start <= candle.timestamp < self.end or candle.close_time > self.end:
            return
        values = candle.price_tuple()
        previous = audit.internal.get(candle.timestamp)
        if previous is not None:
            if previous == values:
                audit.duplicate_internal += 1
            else:
                audit.conflicting_internal += 1
            return
        audit.internal[candle.timestamp] = values
        external = self.external[symbol].get(candle.timestamp)
        if external is None:
            return

        exact = True
        for field_name in ("open", "high", "low", "close"):
            internal_value = float(getattr(candle, field_name))
            external_value = float(getattr(external, field_name))
            deviation = abs(internal_value - external_value) / external_value * 10_000
            audit.deviations[field_name].append(deviation)
            exact = exact and internal_value == external_value
            if field_name == "close":
                self._largest_close.append(
                    {
                        "symbol": symbol,
                        "timestamp": candle.timestamp.isoformat(),
                        "internal_close": internal_value,
                        "external_close": external_value,
                        "deviation_bps": round(deviation, 4),
                    }
                )
        if exact:
            audit.exact_ohlc += 1
        if external.volume > 0:
            audit.volume_ratios.append(candle.volume / external.volume)
        else:
            audit.zero_external_volume += 1

    def report(
        self,
        *,
        unsupported_symbols: Iterable[str] = (),
        requests_seen: int | None = None,
        requests_parsed: int | None = None,
    ) -> dict[str, Any]:
        if (requests_seen is None) != (requests_parsed is None):
            raise ValueError("requests_seen and requests_parsed must be provided together")
        if requests_seen is not None and not 0 <= int(requests_parsed) <= requests_seen:
            raise ValueError("prompt parse counters are invalid")
        by_symbol = {
            symbol: self._symbol_report(symbol, audit)
            for symbol, audit in sorted(self._audits.items())
        }
        gate_failures: list[str] = []
        for symbol, result in by_symbol.items():
            symbol_failures: list[str] = []
            if result["matched_candles"] < self.thresholds.minimum_matched_candles:
                symbol_failures.append(
                    f"{symbol}: matched_candles {result['matched_candles']} < "
                    f"{self.thresholds.minimum_matched_candles}"
                )
            if result["internal_match_ratio"] < self.thresholds.minimum_internal_match_ratio:
                symbol_failures.append(
                    f"{symbol}: internal_match_ratio {result['internal_match_ratio']:.6f} < "
                    f"{self.thresholds.minimum_internal_match_ratio:.6f}"
                )
            if result["external_match_ratio"] < self.thresholds.minimum_external_match_ratio:
                symbol_failures.append(
                    f"{symbol}: external_match_ratio {result['external_match_ratio']:.6f} < "
                    f"{self.thresholds.minimum_external_match_ratio:.6f}"
                )
            close = result["price_deviation_bps"]["close"]
            if close["p95"] is None or close["p95"] > self.thresholds.maximum_close_p95_bps:
                symbol_failures.append(
                    f"{symbol}: close_p95_bps {close['p95']} > "
                    f"{self.thresholds.maximum_close_p95_bps}"
                )
            if close["max"] is None or close["max"] > self.thresholds.maximum_close_bps:
                symbol_failures.append(
                    f"{symbol}: close_max_bps {close['max']} > "
                    f"{self.thresholds.maximum_close_bps}"
                )
            result["gate"] = {"passed": not symbol_failures, "failures": symbol_failures}
            gate_failures.extend(symbol_failures)
        prompt_parse_ratio = (
            _ratio(int(requests_parsed), requests_seen)
            if requests_seen is not None
            else None
        )
        if (
            prompt_parse_ratio is not None
            and prompt_parse_ratio < self.thresholds.minimum_prompt_parse_ratio
        ):
            gate_failures.append(
                f"prompt_parse_ratio {prompt_parse_ratio:.6f} < "
                f"{self.thresholds.minimum_prompt_parse_ratio:.6f}"
            )

        overall = _combine_symbol_reports(by_symbol)
        largest = sorted(
            self._largest_close,
            key=lambda item: item["deviation_bps"],
            reverse=True,
        )[:20]
        return {
            "source": self.source,
            "interval": self.timeframe,
            "window": {"start": self.start.isoformat(), "end": self.end.isoformat()},
            "external_coverage_scope": self.external_coverage_scope,
            "supported_symbols": sorted(self.external),
            "unsupported_symbols": sorted({symbol.upper() for symbol in unsupported_symbols}),
            "unsupported_internal_candles": self.unsupported_internal_candles,
            "prompt_parse_ratio": prompt_parse_ratio,
            "by_symbol": by_symbol,
            "overall": overall,
            "gate": {
                "passed": not gate_failures,
                "thresholds": asdict(self.thresholds),
                "failures": gate_failures,
                "volume_used_for_gate": False,
                "scope": "exactly_mapped_symbols",
            },
            "largest_close_deviations": largest,
        }

    def _symbol_report(self, symbol: str, audit: _SymbolAudit) -> dict[str, Any]:
        external = self.external[symbol]
        internal_keys = set(audit.internal)
        external_keys = set(external)
        external_window_candles = len(external_keys)
        if self.external_coverage_scope == "internal-span" and internal_keys:
            first, last = min(internal_keys), max(internal_keys)
            external_keys = {timestamp for timestamp in external_keys if first <= timestamp <= last}
        elif self.external_coverage_scope == "observed":
            external_keys &= internal_keys
        matched = internal_keys & external_keys
        return {
            "internal_candles": len(internal_keys),
            "external_candles": len(external_keys),
            "external_window_candles": external_window_candles,
            "matched_candles": len(matched),
            "missing_external": len(internal_keys - external_keys),
            "missing_internal": len(external_keys - internal_keys),
            "internal_match_ratio": _ratio(len(matched), len(internal_keys)),
            "external_match_ratio": _ratio(len(matched), len(external_keys)),
            "duplicate_internal": audit.duplicate_internal,
            "conflicting_internal": audit.conflicting_internal,
            "exact_ohlc": audit.exact_ohlc,
            "price_deviation_bps": {
                field_name: _summary(values)
                for field_name, values in sorted(audit.deviations.items())
            },
            "internal_to_external_volume_ratio": _summary(audit.volume_ratios),
            "zero_external_volume": audit.zero_external_volume,
        }


def floor_15m(value: datetime) -> datetime:
    value = _require_utc(value, "value")
    return value.replace(minute=value.minute - value.minute % 15, second=0, microsecond=0)


def _parse_hyperliquid_candles(
    payload: Any,
    *,
    symbol: str,
    coin: str,
    start_ms: int,
    end_ms: int,
) -> tuple[ExternalCandle, ...]:
    if not isinstance(payload, list):
        raise ExternalMarketError("Hyperliquid candle response must be an array")
    indexed: dict[int, ExternalCandle] = {}
    for row in payload:
        if not isinstance(row, dict):
            raise ExternalMarketError("Hyperliquid candle row must be an object")
        try:
            timestamp_ms = int(row["t"])
            close_ms = int(row["T"])
            row_coin = str(row["s"])
            interval = str(row["i"])
            values = [float(row[name]) for name in ("o", "h", "l", "c", "v")]
        except (KeyError, TypeError, ValueError) as exc:
            raise ExternalMarketError("invalid Hyperliquid candle row") from exc
        if row_coin != coin or interval != "15m":
            raise ExternalMarketError("Hyperliquid candle symbol or interval mismatch")
        if timestamp_ms % 900_000 != 0 or close_ms != timestamp_ms + 899_999:
            raise ExternalMarketError("Hyperliquid candle has an invalid 15m time boundary")
        if timestamp_ms < start_ms or timestamp_ms >= end_ms or close_ms > end_ms:
            continue
        open_, high, low, close, volume = values
        if not all(math.isfinite(value) for value in values):
            raise ExternalMarketError("Hyperliquid candle contains a non-finite value")
        if min(open_, high, low, close) <= 0 or volume < 0:
            raise ExternalMarketError("Hyperliquid candle contains an invalid price or volume")
        if high < max(open_, close, low) or low > min(open_, close, high):
            raise ExternalMarketError("Hyperliquid candle violates OHLC bounds")
        candle = ExternalCandle(
            symbol=symbol,
            timestamp=datetime.fromtimestamp(timestamp_ms / 1_000, tz=timezone.utc),
            close_time=datetime.fromtimestamp(close_ms / 1_000, tz=timezone.utc),
            open=open_,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )
        previous = indexed.get(timestamp_ms)
        if previous is not None and previous.price_tuple() != candle.price_tuple():
            raise ExternalMarketError(
                f"conflicting Hyperliquid candle at {candle.timestamp.isoformat()}"
            )
        indexed[timestamp_ms] = candle
    return tuple(indexed[key] for key in sorted(indexed))


def _require_utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "mean": None, "median": None, "p95": None, "max": None}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": round(statistics.fmean(ordered), 6),
        "median": round(statistics.median(ordered), 6),
        "p95": round(_percentile(ordered, 0.95), 6),
        "max": round(ordered[-1], 6),
    }


def _percentile(ordered: list[float], percentile: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0


def _combine_symbol_reports(by_symbol: dict[str, dict[str, Any]]) -> dict[str, Any]:
    keys = (
        "internal_candles",
        "external_candles",
        "external_window_candles",
        "matched_candles",
        "missing_external",
        "missing_internal",
        "duplicate_internal",
        "conflicting_internal",
        "exact_ohlc",
    )
    result = {key: sum(int(report[key]) for report in by_symbol.values()) for key in keys}
    result["internal_match_ratio"] = _ratio(result["matched_candles"], result["internal_candles"])
    result["external_match_ratio"] = _ratio(result["matched_candles"], result["external_candles"])
    return result
