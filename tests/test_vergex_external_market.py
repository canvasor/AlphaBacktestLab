from __future__ import annotations

import io
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import requests

from alpha_backtest_lab.market import Candle
from alpha_backtest_lab.vergex.account import PortfolioTrade
from alpha_backtest_lab.vergex.external_market import (
    BinanceFuturesCandleClient,
    BinanceFuturesArchiveClient,
    ExternalCandle,
    ExternalMarketError,
    ExternalPriceAudit,
    PriceAuditThresholds,
    build_trade_market_requirements,
    floor_timeframe,
    planned_binance_calls,
    planned_archive_calls,
    validate_external_audit_report,
    verified_external_symbols,
)


class _Response:
    def __init__(self, payload: object, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code
        self.headers = {
            "Content-Length": str(len(payload))
        } if isinstance(payload, bytes) else {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self) -> object:
        return self.payload

    def iter_content(self, chunk_size: int):
        assert isinstance(self.payload, bytes)
        for offset in range(0, len(self.payload), chunk_size):
            yield self.payload[offset : offset + chunk_size]


class VergexExternalMarketTest(unittest.TestCase):
    def test_builds_fail_closed_requirements_only_for_traded_symbols(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)
        trade = PortfolioTrade(
            position_id="position",
            symbol="BTCUSDT",
            side="long",
            entry_at=start,
            exit_at=end,
            entry_price=100,
            exit_price=101,
            quantity=1,
            leverage=2,
            gross_pnl=1,
            entry_fee=0,
            exit_fee=0,
            slippage_cost=0,
            net_pnl=1,
            exit_reason="model_close",
        )

        manifest = build_trade_market_requirements(
            [trade], timeframe="5m", start=start, end=end
        )

        self.assertFalse(manifest["gate"]["passed"])
        self.assertEqual("BTCUSDT", manifest["requirements"][0]["symbol"])
        self.assertEqual("5m", manifest["requirements"][0]["timeframe"])
        self.assertEqual("missing", manifest["requirements"][0]["reference_status"])

    def test_empty_trades_fail_closed(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)

        manifest = build_trade_market_requirements([], timeframe="15m", start=start, end=end)

        self.assertFalse(manifest["gate"]["passed"])
        self.assertEqual([], manifest["requirements"])
        self.assertIn("no OOS trades", manifest["gate"]["failures"][0])

    def test_rejects_unsupported_timeframe(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 2, tzinfo=UTC)

        with self.assertRaisesRegex(ValueError, "unsupported timeframe"):
            build_trade_market_requirements([], timeframe="7m", start=start, end=end)

    def test_binance_client_paginates_forward_and_parses_completed_5m_candles(self):
        start = datetime(2026, 8, 1, tzinfo=UTC)
        rows = [_binance_row(start + timedelta(minutes=5 * index)) for index in range(3)]
        client = BinanceFuturesCandleClient(
            max_retries=0,
            max_network_calls=2,
            page_limit=2,
        )

        with patch(
            "alpha_backtest_lab.vergex.external_market.requests.get",
            side_effect=[_Response(rows[:2]), _Response(rows[2:])],
        ) as get:
            candles = client.fetch(
                "btcusdt",
                timeframe="5m",
                start=start,
                end=start + timedelta(minutes=15),
            )

        self.assertEqual(3, len(candles))
        self.assertEqual("BTCUSDT", candles[0].symbol)
        self.assertEqual(2, client.network_calls)
        self.assertEqual(
            int((start + timedelta(minutes=10)).timestamp() * 1_000),
            get.call_args_list[1].kwargs["params"]["startTime"],
        )
        self.assertEqual(1, get.call_args_list[1].kwargs["params"]["limit"])

    def test_binance_exchange_info_requires_trading_perpetual(self):
        client = BinanceFuturesCandleClient(max_retries=0, max_network_calls=1)
        payload = {
            "symbols": [
                {"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL"},
                {"symbol": "OLDUSDT", "status": "SETTLING", "contractType": "PERPETUAL"},
                {"symbol": "BTCUSDT_2609", "status": "TRADING", "contractType": "CURRENT_QUARTER"},
            ]
        }

        with patch(
            "alpha_backtest_lab.vergex.external_market.requests.get",
            return_value=_Response(payload),
        ):
            listed = client.listed_symbols()

        self.assertEqual(frozenset({"BTCUSDT"}), listed)

    def test_archive_client_uses_monthly_then_daily_files_without_disk_writes(self):
        start = datetime(2026, 7, 31, tzinfo=UTC)
        end = datetime(2026, 8, 2, 0, 5, tzinfo=UTC)
        payloads = [
            _archive([_binance_row(start)]),
            _archive([_binance_row(datetime(2026, 8, 1, tzinfo=UTC))]),
            _archive([_binance_row(datetime(2026, 8, 2, tzinfo=UTC))]),
        ]
        client = BinanceFuturesArchiveClient(
            max_retries=0,
            max_network_calls=3,
            delay_seconds=0,
        )

        with patch(
            "alpha_backtest_lab.vergex.external_market.requests.get",
            side_effect=[_Response(payload) for payload in payloads],
        ) as get:
            candles = client.fetch(
                "BTCUSDT", timeframe="5m", start=start, end=end
            )

        self.assertEqual(3, len(candles))
        self.assertEqual(3, client.network_calls)
        self.assertEqual(3, client.downloaded_archives)
        self.assertIn("monthly/klines", get.call_args_list[0].args[0])
        self.assertIn("daily/klines", get.call_args_list[1].args[0])

    def test_archive_monthly_404_falls_back_to_daily(self):
        start = datetime(2026, 7, 31, tzinfo=UTC)
        end = datetime(2026, 8, 1, 0, 5, tzinfo=UTC)
        payload = _archive([_binance_row(start)])
        client = BinanceFuturesArchiveClient(
            max_retries=0,
            max_network_calls=3,
            delay_seconds=0,
        )

        with patch(
            "alpha_backtest_lab.vergex.external_market.requests.get",
            side_effect=[_Response(b"", 404), _Response(payload), _Response(b"", 404)],
        ):
            candles = client.fetch(
                "BTCUSDT", timeframe="5m", start=start, end=end
            )

        self.assertEqual(1, len(candles))
        self.assertEqual(2, client.missing_archives)
        self.assertEqual(1, client.unresolved_archive_groups)
        self.assertEqual(3, client.network_calls)

    def test_dynamic_5m_audit_uses_internal_observation_span(self):
        start = datetime(2026, 8, 1, tzinfo=UTC)
        external = [_external_candle(start + timedelta(minutes=5 * index)) for index in range(4)]
        audit = ExternalPriceAudit(
            {"BTCUSDT": external},
            start=start,
            end=start + timedelta(minutes=20),
            thresholds=PriceAuditThresholds(
                minimum_matched_candles=2,
                minimum_internal_match_ratio=1,
                minimum_external_match_ratio=1,
                maximum_close_p95_bps=0,
                maximum_close_bps=0,
            ),
            source="binance-usdm",
            timeframe="5m",
            external_coverage_scope="internal-span",
        )
        audit.consume(_internal_candle(start + timedelta(minutes=5)))
        audit.consume(_internal_candle(start + timedelta(minutes=10)))

        report = audit.report(requests_seen=2, requests_parsed=2)

        self.assertTrue(report["gate"]["passed"])
        self.assertTrue(report["by_symbol"]["BTCUSDT"]["gate"]["passed"])
        self.assertEqual(2, report["by_symbol"]["BTCUSDT"]["external_candles"])
        self.assertEqual("binance-usdm", report["source"])
        self.assertEqual("5m", report["interval"])

    def test_dynamic_5m_audit_compares_only_observed_candidate_slots(self):
        start = datetime(2026, 8, 1, tzinfo=UTC)
        external = [_external_candle(start + timedelta(minutes=5 * index)) for index in range(4)]
        audit = ExternalPriceAudit(
            {"BTCUSDT": external},
            start=start,
            end=start + timedelta(minutes=20),
            thresholds=PriceAuditThresholds(
                minimum_matched_candles=2,
                minimum_internal_match_ratio=1,
                minimum_external_match_ratio=1,
                maximum_close_p95_bps=0,
                maximum_close_bps=0,
            ),
            source="binance-usdm",
            timeframe="5m",
            external_coverage_scope="observed",
        )
        audit.consume(_internal_candle(start))
        audit.consume(_internal_candle(start + timedelta(minutes=15)))

        report = audit.report(requests_seen=2, requests_parsed=2)
        result = report["by_symbol"]["BTCUSDT"]

        self.assertTrue(result["gate"]["passed"])
        self.assertEqual(2, result["external_candles"])
        self.assertEqual(4, result["external_window_candles"])
        self.assertEqual(1, result["external_match_ratio"])

    def test_report_identity_validation_and_verified_symbols_are_fail_closed(self):
        report = _external_report()
        validate_external_audit_report(
            report,
            agent="Nexus",
            database_metadata_sha256="db",
            versions=["v1"],
            oos_start="start",
            oos_end="end",
            timeframe="5m",
        )
        self.assertEqual(frozenset({"BTCUSDT"}), verified_external_symbols(report))

        report["run"]["agent"] = "ai500"
        with self.assertRaisesRegex(ExternalMarketError, "metadata mismatch"):
            validate_external_audit_report(
                report,
                agent="Nexus",
                database_metadata_sha256="db",
                versions=["v1"],
                oos_start="start",
                oos_end="end",
                timeframe="5m",
            )
        report["gate"]["passed"] = False
        report["gate"]["integrity_passed"] = False
        self.assertEqual(frozenset(), verified_external_symbols(report))

    def test_partial_report_exposes_symbols_only_when_integrity_passes(self):
        report = _external_report()
        report["gate"]["passed"] = False
        report["gate"]["integrity_passed"] = True

        self.assertEqual(frozenset({"BTCUSDT"}), verified_external_symbols(report))

    def test_call_plan_and_timeframe_floor_are_bounded(self):
        start = datetime(2026, 8, 1, 0, 3, tzinfo=UTC)
        self.assertEqual(
            datetime(2026, 8, 1, 0, 0, tzinfo=UTC),
            floor_timeframe(start, "5m"),
        )
        self.assertEqual(
            7,
            planned_binance_calls(
                symbols=["BTCUSDT", "ETHUSDT"],
                timeframe="5m",
                start=start,
                end=start + timedelta(minutes=5 * 2_001),
                page_limit=1_000,
            ),
        )
        self.assertEqual(
            {"primary": 10, "maximum_with_daily_fallback": 20},
            planned_archive_calls(
                symbols=["BTCUSDT", "ETHUSDT"],
                timeframe="5m",
                start=datetime(2026, 7, 27, tzinfo=UTC),
                end=datetime(2026, 8, 4, tzinfo=UTC),
            ),
        )


def _binance_row(timestamp: datetime) -> list[object]:
    timestamp_ms = int(timestamp.timestamp() * 1_000)
    return [timestamp_ms, "100", "102", "99", "101", "10", timestamp_ms + 299_999]


def _archive(rows: list[list[object]]) -> bytes:
    payload = "\n".join(",".join(map(str, row)) for row in rows).encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("candles.csv", payload)
    return output.getvalue()


def _external_candle(timestamp: datetime) -> ExternalCandle:
    return ExternalCandle(
        symbol="BTCUSDT",
        timestamp=timestamp,
        close_time=timestamp + timedelta(minutes=5) - timedelta(milliseconds=1),
        open=100,
        high=102,
        low=99,
        close=101,
        volume=10,
    )


def _internal_candle(timestamp: datetime) -> Candle:
    return Candle(
        symbol="BTCUSDT",
        timeframe="5m",
        timestamp=timestamp,
        open=100,
        high=102,
        low=99,
        close=101,
        volume=10,
        observed_at=timestamp + timedelta(minutes=6),
        source_request_id=1,
    )


def _external_report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "run": {
            "provider": "binance-public-data-usdm",
            "agent": "Nexus",
            "database_metadata_sha256": "db",
            "versions": ["v1"],
            "oos_start": "start",
            "oos_end": "end",
            "timeframe": "5m",
            "unresolved_archive_groups": 0,
        },
        "audit": {
            "source": "binance-public-data-usdm",
            "interval": "5m",
            "external_coverage_scope": "observed",
            "by_symbol": {"BTCUSDT": {"gate": {"passed": True}}},
            "prompt_parse_ratio": 1.0,
            "gate": {"thresholds": {"minimum_prompt_parse_ratio": 0.98}},
        },
        "gate": {
            "passed": True,
            "integrity_passed": True,
            "checks": {
                "oos_replay_metrics_match": True,
                "all_archive_groups_resolved": True,
            },
            "verified_symbols": ["BTCUSDT"],
        },
    }


if __name__ == "__main__":
    unittest.main()
