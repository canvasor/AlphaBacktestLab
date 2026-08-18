from __future__ import annotations

import csv
import io
import math
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

import requests

from alpha_backtest_lab.market import TIMEFRAME_MINUTES
from alpha_backtest_lab.nofx.external_market import (
    ExternalCandle,
    ExternalMarketError,
    ExternalPriceAudit,
    PriceAuditThresholds,
)

from .account import PortfolioTrade


BINANCE_USDM_BASE_URL = "https://fapi.binance.com"
BINANCE_ARCHIVE_BASE_URL = "https://data.binance.vision"
BINANCE_KLINE_LIMIT = 1_000
MAX_CANDLES_PER_SYMBOL = 5_000
SUPPORTED_AUDIT_TIMEFRAMES = frozenset({"5m", "15m"})


def build_trade_market_requirements(
    trades: Iterable[PortfolioTrade],
    *,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> dict[str, object]:
    if timeframe not in TIMEFRAME_MINUTES:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    if end <= start:
        raise ValueError("end must be after start")
    items = list(trades)
    counts = Counter(trade.symbol for trade in items)
    requirements = [
        {
            "symbol": symbol,
            "timeframe": timeframe,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "trade_legs": counts[symbol],
            "reference_status": "missing",
        }
        for symbol in sorted(counts)
    ]
    failures = [f"{item['symbol']}: independent reference candles not supplied" for item in requirements]
    if not requirements:
        failures.append("no OOS trades available to define an external-market universe")
    return {
        "schema_version": 1,
        "scope": "symbols_traded_by_frozen_oos_baseline",
        "requirements": requirements,
        "thresholds": {
            "minimum_matched_candles": 100,
            "minimum_time_coverage": 0.98,
            "minimum_parse_ratio": 0.98,
            "maximum_close_p95_bps": 50,
            "maximum_close_bps": 200,
            "volume_used_for_gate": False,
        },
        "gate": {"passed": False, "failures": failures},
    }


class BinanceFuturesCandleClient:
    """Fetch bounded, completed USD-M futures candles with forward pagination."""

    def __init__(
        self,
        *,
        base_url: str = BINANCE_USDM_BASE_URL,
        timeout_seconds: float = 20.0,
        max_retries: int = 1,
        max_network_calls: int = 150,
        delay_seconds: float = 0.0,
        page_limit: int = BINANCE_KLINE_LIMIT,
        max_candles_per_symbol: int = MAX_CANDLES_PER_SYMBOL,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must be non-empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        if max_network_calls < 1:
            raise ValueError("max_network_calls must be positive")
        if not 1 <= page_limit <= 1_500:
            raise ValueError("page_limit must be between 1 and 1500")
        if max_candles_per_symbol < 1:
            raise ValueError("max_candles_per_symbol must be positive")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.max_network_calls = max_network_calls
        self.delay_seconds = max(0.0, delay_seconds)
        self.page_limit = page_limit
        self.max_candles_per_symbol = max_candles_per_symbol
        self.network_calls = 0

    def listed_symbols(self) -> frozenset[str]:
        payload = self._get_json("/fapi/v1/exchangeInfo", params={})
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
            raise ExternalMarketError("Binance exchangeInfo response is invalid")
        result: set[str] = set()
        for item in payload["symbols"]:
            if not isinstance(item, dict):
                raise ExternalMarketError("Binance exchangeInfo symbol row is invalid")
            symbol = item.get("symbol")
            status = item.get("status")
            contract_type = item.get("contractType")
            if (
                isinstance(symbol, str)
                and status == "TRADING"
                and contract_type in {"PERPETUAL", "TRADIFI_PERPETUAL"}
            ):
                result.add(symbol.upper())
        return frozenset(result)

    def fetch(
        self,
        symbol: str,
        *,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> tuple[ExternalCandle, ...]:
        symbol = _require_symbol(symbol)
        interval_ms = _interval_milliseconds(timeframe)
        start = _require_utc(start, "start")
        end = _require_utc(end, "end")
        if end <= start:
            raise ExternalMarketError("end must be after start")
        requested = math.ceil((end - start) / timedelta(milliseconds=interval_ms))
        if requested > self.max_candles_per_symbol:
            raise ExternalMarketError(
                f"requested {requested} {timeframe} candles for {symbol}; limit is "
                f"{self.max_candles_per_symbol}"
            )

        start_ms = int(start.timestamp() * 1_000)
        end_ms = int(end.timestamp() * 1_000)
        cursor = start_ms
        indexed: dict[int, ExternalCandle] = {}
        while cursor < end_ms:
            remaining = math.ceil((end_ms - cursor) / interval_ms)
            payload = self._get_json(
                "/fapi/v1/klines",
                params={
                    "symbol": symbol,
                    "interval": timeframe,
                    "startTime": cursor,
                    "endTime": end_ms - 1,
                    "limit": min(self.page_limit, remaining),
                },
            )
            rows = _parse_binance_page(
                payload,
                symbol=symbol,
                timeframe=timeframe,
                start_ms=start_ms,
                end_ms=end_ms,
            )
            if not rows:
                break
            for timestamp_ms, candle in rows:
                previous = indexed.get(timestamp_ms)
                if previous is not None and previous.price_tuple() != candle.price_tuple():
                    raise ExternalMarketError(
                        f"conflicting Binance candle for {symbol} at "
                        f"{candle.timestamp.isoformat()}"
                    )
                indexed[timestamp_ms] = candle
            next_cursor = rows[-1][0] + interval_ms
            if next_cursor <= cursor:
                raise ExternalMarketError("Binance kline pagination did not advance")
            cursor = next_cursor
            if len(rows) < min(self.page_limit, remaining):
                break
        return tuple(indexed[key] for key in sorted(indexed))

    def _get_json(self, path: str, *, params: dict[str, object]) -> Any:
        response = None
        for attempt in range(self.max_retries + 1):
            if self.network_calls >= self.max_network_calls:
                raise ExternalMarketError(
                    f"external market call budget exhausted after {self.network_calls} attempts"
                )
            self.network_calls += 1
            response = None
            try:
                response = requests.get(
                    f"{self.base_url}{path}",
                    params=params,
                    timeout=self.timeout_seconds,
                )
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    break
                response.raise_for_status()
            except requests.RequestException:
                retryable = (
                    response is None
                    or response.status_code == 429
                    or response.status_code >= 500
                )
                if not retryable or attempt >= self.max_retries:
                    raise
                time.sleep(min(2**attempt, 4))
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        assert response is not None
        return response.json()


class BinanceFuturesArchiveClient:
    """Read official USD-M kline ZIPs in memory without retaining raw archives."""

    def __init__(
        self,
        *,
        base_url: str = BINANCE_ARCHIVE_BASE_URL,
        timeout_seconds: float = 20.0,
        max_retries: int = 1,
        max_network_calls: int = 300,
        delay_seconds: float = 0.0,
        max_archive_bytes: int = 8 * 1024 * 1024,
        max_csv_bytes: int = 32 * 1024 * 1024,
        max_candles_per_symbol: int = MAX_CANDLES_PER_SYMBOL,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must be non-empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0 or max_network_calls < 1:
            raise ValueError("invalid retry or network call budget")
        if max_archive_bytes < 1 or max_csv_bytes < 1 or max_candles_per_symbol < 1:
            raise ValueError("archive and candle limits must be positive")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.max_network_calls = max_network_calls
        self.delay_seconds = max(0.0, delay_seconds)
        self.max_archive_bytes = max_archive_bytes
        self.max_csv_bytes = max_csv_bytes
        self.max_candles_per_symbol = max_candles_per_symbol
        self.network_calls = 0
        self.downloaded_archives = 0
        self.missing_archives = 0
        self.unresolved_archive_groups = 0
        self.downloaded_bytes = 0

    def fetch(
        self,
        symbol: str,
        *,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> tuple[ExternalCandle, ...]:
        symbol = _require_symbol(symbol)
        interval_ms = _interval_milliseconds(timeframe)
        start = _require_utc(start, "start")
        end = _require_utc(end, "end")
        if end <= start:
            raise ExternalMarketError("end must be after start")
        requested = math.ceil((end - start) / timedelta(milliseconds=interval_ms))
        if requested > self.max_candles_per_symbol:
            raise ExternalMarketError(
                f"requested {requested} {timeframe} candles for {symbol}; limit is "
                f"{self.max_candles_per_symbol}"
            )
        start_ms = int(start.timestamp() * 1_000)
        end_ms = int(end.timestamp() * 1_000)
        indexed: dict[int, ExternalCandle] = {}
        for primary, fallback in _archive_groups(symbol, timeframe, start.date(), end.date()):
            payload = self._download(primary)
            archives = [(primary, payload)] if payload is not None else []
            if payload is None:
                archives = [(path, self._download(path)) for path in fallback]
                if not archives or any(content is None for _path, content in archives):
                    self.unresolved_archive_groups += 1
            for path, content in archives:
                if content is None:
                    continue
                rows = _read_archive_rows(
                    content,
                    path=path,
                    max_csv_bytes=self.max_csv_bytes,
                )
                parsed = _parse_binance_page(
                    rows,
                    symbol=symbol,
                    timeframe=timeframe,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
                for timestamp_ms, candle in parsed:
                    previous = indexed.get(timestamp_ms)
                    if previous is not None and previous.price_tuple() != candle.price_tuple():
                        raise ExternalMarketError(
                            f"conflicting Binance archive candle for {symbol} at "
                            f"{candle.timestamp.isoformat()}"
                        )
                    indexed[timestamp_ms] = candle
        return tuple(indexed[key] for key in sorted(indexed))

    def _download(self, path: str) -> bytes | None:
        response = None
        for attempt in range(self.max_retries + 1):
            if self.network_calls >= self.max_network_calls:
                raise ExternalMarketError(
                    f"external market call budget exhausted after {self.network_calls} attempts"
                )
            self.network_calls += 1
            response = None
            try:
                response = requests.get(
                    f"{self.base_url}/{path}",
                    timeout=self.timeout_seconds,
                    stream=True,
                )
                if response.status_code == 404:
                    self.missing_archives += 1
                    return None
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    break
                response.raise_for_status()
            except requests.RequestException:
                retryable = (
                    response is None
                    or response.status_code == 429
                    or response.status_code >= 500
                )
                if not retryable or attempt >= self.max_retries:
                    raise
                time.sleep(min(2**attempt, 4))
        assert response is not None
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                declared_bytes = int(declared)
            except ValueError as exc:
                raise ExternalMarketError(
                    f"Binance archive has invalid Content-Length: {path}"
                ) from exc
            if declared_bytes < 0 or declared_bytes > self.max_archive_bytes:
                raise ExternalMarketError(f"Binance archive exceeds byte limit: {path}")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > self.max_archive_bytes:
                raise ExternalMarketError(f"Binance archive exceeds byte limit: {path}")
            chunks.append(chunk)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        self.downloaded_archives += 1
        self.downloaded_bytes += total
        return b"".join(chunks)


def floor_timeframe(value: datetime, timeframe: str) -> datetime:
    value = _require_utc(value, "value")
    minutes = TIMEFRAME_MINUTES.get(timeframe)
    if minutes is None or minutes >= 60:
        raise ValueError("floor_timeframe supports minute intervals below one hour")
    return value.replace(
        minute=value.minute - value.minute % minutes,
        second=0,
        microsecond=0,
    )


def planned_binance_calls(
    *, symbols: Iterable[str], timeframe: str, start: datetime, end: datetime, page_limit: int
) -> int:
    if not 1 <= page_limit <= 1_500:
        raise ValueError("page_limit must be between 1 and 1500")
    interval_ms = _interval_milliseconds(timeframe)
    start = _require_utc(start, "start")
    end = _require_utc(end, "end")
    if end <= start:
        raise ValueError("end must be after start")
    candles = math.ceil((end - start) / timedelta(milliseconds=interval_ms))
    count = len({_require_symbol(symbol) for symbol in symbols})
    return 1 + count * math.ceil(candles / page_limit)


def planned_archive_calls(
    *, symbols: Iterable[str], timeframe: str, start: datetime, end: datetime
) -> dict[str, int]:
    _interval_milliseconds(timeframe)
    start = _require_utc(start, "start")
    end = _require_utc(end, "end")
    if end <= start:
        raise ValueError("end must be after start")
    normalized = {_require_symbol(symbol) for symbol in symbols}
    primary = 0
    worst_case = 0
    for symbol in normalized:
        for _path, fallback in _archive_groups(symbol, timeframe, start.date(), end.date()):
            primary += 1
            worst_case += 1 + len(fallback)
    return {"primary": primary, "maximum_with_daily_fallback": worst_case}


def validate_external_audit_report(
    report: dict[str, Any],
    *,
    agent: str,
    database_metadata_sha256: str,
    versions: Iterable[str],
    oos_start: str,
    oos_end: str,
    timeframe: str,
) -> None:
    if report.get("schema_version") != 1:
        raise ExternalMarketError("unsupported Vergex external audit report")
    run = report.get("run")
    if not isinstance(run, dict):
        raise ExternalMarketError("external audit report is missing run metadata")
    expected = {
        "agent": agent,
        "database_metadata_sha256": database_metadata_sha256,
        "oos_start": oos_start,
        "oos_end": oos_end,
        "timeframe": timeframe,
    }
    mismatched = [key for key, value in expected.items() if run.get(key) != value]
    if mismatched:
        raise ExternalMarketError(
            "external audit report metadata mismatch: " + ", ".join(mismatched)
        )
    if sorted(run.get("versions") or []) != sorted(set(versions)):
        raise ExternalMarketError("external audit report version allowlist mismatch")
    audit = report.get("audit")
    if not isinstance(audit, dict) or audit.get("interval") != timeframe:
        raise ExternalMarketError("external audit report timeframe mismatch")
    if audit.get("source") != run.get("provider"):
        raise ExternalMarketError("external audit report provider mismatch")
    if audit.get("external_coverage_scope") != "observed":
        raise ExternalMarketError("external audit report coverage scope mismatch")
    gate = report.get("gate")
    if not isinstance(gate, dict) or not isinstance(gate.get("passed"), bool):
        raise ExternalMarketError("external audit report gate is invalid")
    checks = gate.get("checks")
    if not isinstance(checks, dict):
        raise ExternalMarketError("external audit report checks are invalid")
    audit_gate = audit.get("gate")
    if not isinstance(audit_gate, dict):
        raise ExternalMarketError("external audit report audit gate is invalid")
    thresholds = audit_gate.get("thresholds")
    if not isinstance(thresholds, dict):
        raise ExternalMarketError("external audit report thresholds are invalid")
    parse_ratio = audit.get("prompt_parse_ratio")
    minimum_parse_ratio = thresholds.get("minimum_prompt_parse_ratio")
    parse_passed = (
        isinstance(parse_ratio, (int, float))
        and isinstance(minimum_parse_ratio, (int, float))
        and parse_ratio >= minimum_parse_ratio
    )
    expected_integrity = (
        checks.get("oos_replay_metrics_match") is True
        and checks.get("all_archive_groups_resolved") is True
        and run.get("unresolved_archive_groups") == 0
        and parse_passed
    )
    if gate.get("integrity_passed") is not expected_integrity:
        raise ExternalMarketError("external audit report integrity gate mismatch")
    if expected_integrity:
        verified = verified_external_symbols(report)
        declared = frozenset(str(value).upper() for value in gate.get("verified_symbols") or [])
        if verified != declared:
            raise ExternalMarketError("external audit report verified symbols mismatch")


def verified_external_symbols(report: dict[str, Any] | None) -> frozenset[str]:
    if not report:
        return frozenset()
    gate = report.get("gate")
    if not isinstance(gate, dict):
        return frozenset()
    usable = gate.get("integrity_passed", gate.get("passed", False))
    if usable is not True:
        return frozenset()
    audit = report.get("audit")
    by_symbol = audit.get("by_symbol") if isinstance(audit, dict) else None
    if not isinstance(by_symbol, dict):
        return frozenset()
    return frozenset(
        str(symbol).upper()
        for symbol, result in by_symbol.items()
        if isinstance(result, dict) and bool(result.get("gate", {}).get("passed"))
    )


def _parse_binance_page(
    payload: Any,
    *,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
) -> list[tuple[int, ExternalCandle]]:
    if not isinstance(payload, list):
        raise ExternalMarketError("Binance kline response must be an array")
    interval_ms = _interval_milliseconds(timeframe)
    parsed: list[tuple[int, ExternalCandle]] = []
    previous_timestamp: int | None = None
    for row in payload:
        if not isinstance(row, list) or len(row) < 7:
            raise ExternalMarketError("Binance kline row must contain at least seven values")
        try:
            timestamp_ms = int(row[0])
            close_ms = int(row[6])
            values = [float(row[index]) for index in range(1, 6)]
        except (TypeError, ValueError) as exc:
            raise ExternalMarketError("invalid Binance kline row") from exc
        if previous_timestamp is not None and timestamp_ms <= previous_timestamp:
            raise ExternalMarketError("Binance kline page is not strictly chronological")
        previous_timestamp = timestamp_ms
        if timestamp_ms % interval_ms != 0 or close_ms != timestamp_ms + interval_ms - 1:
            raise ExternalMarketError("Binance kline has an invalid time boundary")
        if timestamp_ms < start_ms or timestamp_ms >= end_ms or close_ms > end_ms:
            continue
        open_, high, low, close, volume = values
        if not all(math.isfinite(value) for value in values):
            raise ExternalMarketError("Binance kline contains a non-finite value")
        if min(open_, high, low, close) <= 0 or volume < 0:
            raise ExternalMarketError("Binance kline contains an invalid price or volume")
        if high < max(open_, close, low) or low > min(open_, close, high):
            raise ExternalMarketError("Binance kline violates OHLC bounds")
        parsed.append(
            (
                timestamp_ms,
                ExternalCandle(
                    symbol=symbol,
                    timestamp=datetime.fromtimestamp(timestamp_ms / 1_000, tz=timezone.utc),
                    close_time=datetime.fromtimestamp(close_ms / 1_000, tz=timezone.utc),
                    open=open_,
                    high=high,
                    low=low,
                    close=close,
                    volume=volume,
                ),
            )
        )
    return parsed


def _archive_groups(
    symbol: str,
    timeframe: str,
    start: date,
    end: date,
) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []
    cursor = start.replace(day=1)
    final_month = end.replace(day=1)
    while cursor <= final_month:
        next_month = _next_month(cursor)
        first_day = max(start, cursor)
        last_day = min(end, next_month - timedelta(days=1))
        daily = [
            _archive_path(symbol, timeframe, "daily", day.isoformat())
            for day in _dates(first_day, last_day)
        ]
        if cursor < final_month:
            month = f"{cursor.year:04d}-{cursor.month:02d}"
            groups.append((_archive_path(symbol, timeframe, "monthly", month), daily))
        else:
            groups.extend((path, []) for path in daily)
        cursor = next_month
    return groups


def _archive_path(symbol: str, timeframe: str, cadence: str, suffix: str) -> str:
    filename = f"{symbol}-{timeframe}-{suffix}.zip"
    return f"data/futures/um/{cadence}/klines/{symbol}/{timeframe}/{filename}"


def _read_archive_rows(
    payload: bytes, *, path: str, max_csv_bytes: int
) -> list[list[object]]:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            if len(members) != 1 or not members[0].filename.endswith(".csv"):
                raise ExternalMarketError(f"Binance archive must contain one CSV: {path}")
            member = members[0]
            if member.file_size > max_csv_bytes:
                raise ExternalMarketError(f"Binance archive CSV exceeds byte limit: {path}")
            with archive.open(member) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                rows = [list(row) for row in csv.reader(text) if row and row[0] != "open_time"]
    except (
        OSError,
        RuntimeError,
        UnicodeError,
        csv.Error,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
    ) as exc:
        raise ExternalMarketError(f"invalid Binance ZIP archive: {path}") from exc
    return rows


def _dates(start: date, end: date) -> Iterable[date]:
    cursor = start
    while cursor <= end:
        yield cursor
        cursor += timedelta(days=1)


def _next_month(value: date) -> date:
    return date(value.year + int(value.month == 12), value.month % 12 + 1, 1)


def _interval_milliseconds(timeframe: str) -> int:
    if timeframe not in SUPPORTED_AUDIT_TIMEFRAMES:
        raise ExternalMarketError(f"unsupported Binance audit timeframe: {timeframe}")
    return TIMEFRAME_MINUTES[timeframe] * 60_000


def _require_symbol(symbol: str) -> str:
    normalized = str(symbol).strip().upper()
    if not normalized.endswith("USDT") or not normalized[:-4].isalnum():
        raise ExternalMarketError(f"unsupported Binance USD-M symbol: {symbol}")
    return normalized


def _require_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ExternalMarketError(f"{name} must be timezone-aware UTC")
    return value.astimezone(timezone.utc)


__all__ = [
    "BINANCE_ARCHIVE_BASE_URL",
    "BINANCE_KLINE_LIMIT",
    "BINANCE_USDM_BASE_URL",
    "BinanceFuturesCandleClient",
    "BinanceFuturesArchiveClient",
    "ExternalMarketError",
    "ExternalPriceAudit",
    "PriceAuditThresholds",
    "build_trade_market_requirements",
    "floor_timeframe",
    "planned_binance_calls",
    "planned_archive_calls",
    "validate_external_audit_report",
    "verified_external_symbols",
]
