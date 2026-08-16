from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import requests

from alpha_backtest_lab.nofx.external_market import (
    ExternalCandle,
    ExternalMarketError,
    ExternalPriceAudit,
    HyperliquidCandleClient,
    PriceAuditThresholds,
    floor_15m,
)
from alpha_backtest_lab.nofx.models import Candle


UTC = timezone.utc


class _Response:
    def __init__(self, payload, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


class HyperliquidCandleClientTest(unittest.TestCase):
    def test_fetches_bounded_completed_candles_with_exact_mapping(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        first_ms = int(start.timestamp() * 1_000)
        payload = [
            {
                "t": first_ms,
                "T": first_ms + 899_999,
                "s": "HYPE",
                "i": "15m",
                "o": "65.0",
                "h": "66.0",
                "l": "64.0",
                "c": "65.5",
                "v": "100",
                "n": 2,
            },
            {
                "t": first_ms + 900_000,
                "T": first_ms + 1_799_999,
                "s": "HYPE",
                "i": "15m",
                "o": "65.5",
                "h": "66.0",
                "l": "65.0",
                "c": "65.8",
                "v": "80",
            },
        ]
        client = HyperliquidCandleClient(max_retries=0, max_network_calls=1)

        with patch(
            "alpha_backtest_lab.nofx.external_market.requests.post",
            return_value=_Response(payload),
        ) as post:
            candles = client.fetch_15m(
                "HYPEUSDT",
                start=start,
                end=start + timedelta(minutes=20),
            )

        self.assertEqual(1, len(candles))
        self.assertEqual(65.5, candles[0].close)
        self.assertEqual("HYPE", post.call_args.kwargs["json"]["req"]["coin"])
        self.assertEqual("15m", post.call_args.kwargs["json"]["req"]["interval"])
        self.assertEqual(1, client.network_calls)

    def test_retries_server_error_but_not_client_error(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        client = HyperliquidCandleClient(max_retries=1, max_network_calls=2)
        with patch(
            "alpha_backtest_lab.nofx.external_market.requests.post",
            side_effect=[_Response([], 500), _Response([])],
        ) as post, patch("alpha_backtest_lab.nofx.external_market.time.sleep"):
            self.assertEqual(
                (),
                client.fetch_15m(
                    "SUIUSDT",
                    start=start,
                    end=start + timedelta(hours=1),
                ),
            )
        self.assertEqual(2, post.call_count)

        client = HyperliquidCandleClient(max_retries=2, max_network_calls=3)
        with patch(
            "alpha_backtest_lab.nofx.external_market.requests.post",
            return_value=_Response([], 400),
        ) as post:
            with self.assertRaises(requests.HTTPError):
                client.fetch_15m(
                    "SUIUSDT",
                    start=start,
                    end=start + timedelta(hours=1),
                )
        self.assertEqual(1, post.call_count)

    def test_rejects_unknown_symbol_and_unbounded_window(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        client = HyperliquidCandleClient()
        with self.assertRaisesRegex(ExternalMarketError, "no exact"):
            client.fetch_15m(
                "LABUSDT",
                start=start,
                end=start + timedelta(hours=1),
            )
        with self.assertRaisesRegex(ExternalMarketError, "at most"):
            client.fetch_15m(
                "HYPEUSDT",
                start=start,
                end=start + timedelta(days=60),
            )

    def test_rejects_mismatched_symbol_interval_and_time_boundary(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        first_ms = int(start.timestamp() * 1_000)
        base = {
            "t": first_ms,
            "T": first_ms + 899_999,
            "s": "HYPE",
            "i": "15m",
            "o": "65",
            "h": "66",
            "l": "64",
            "c": "65.5",
            "v": "100",
        }
        invalid_rows = [
            {**base, "s": "SUI"},
            {**base, "i": "1h"},
            {**base, "T": first_ms + 900_000},
        ]
        for row in invalid_rows:
            with self.subTest(row=row):
                client = HyperliquidCandleClient(max_retries=0, max_network_calls=1)
                with patch(
                    "alpha_backtest_lab.nofx.external_market.requests.post",
                    return_value=_Response([row]),
                ):
                    with self.assertRaises(ExternalMarketError):
                        client.fetch_15m(
                            "HYPEUSDT",
                            start=start,
                            end=start + timedelta(hours=1),
                        )


class ExternalPriceAuditTest(unittest.TestCase):
    def test_reports_price_parity_and_applies_per_symbol_gate(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        external = [
            ExternalCandle(
                symbol="HYPEUSDT",
                timestamp=start,
                close_time=start + timedelta(minutes=15) - timedelta(milliseconds=1),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=20,
            ),
            ExternalCandle(
                symbol="HYPEUSDT",
                timestamp=start + timedelta(minutes=15),
                close_time=start + timedelta(minutes=30) - timedelta(milliseconds=1),
                open=101,
                high=103,
                low=100,
                close=102,
                volume=40,
            ),
        ]
        audit = ExternalPriceAudit(
            {"HYPEUSDT": external},
            start=start,
            end=start + timedelta(minutes=31),
            thresholds=PriceAuditThresholds(
                minimum_matched_candles=2,
                minimum_internal_match_ratio=1.0,
                maximum_close_p95_bps=20,
                maximum_close_bps=20,
            ),
        )
        audit.consume(_internal_candle(start, 101.1, volume=100))
        audit.consume(
            _internal_candle(
                start + timedelta(minutes=15),
                102.1,
                volume=200,
            )
        )
        report = audit.report(unsupported_symbols=["LABUSDT"])

        self.assertTrue(report["gate"]["passed"])
        self.assertEqual(2, report["by_symbol"]["HYPEUSDT"]["matched_candles"])
        self.assertEqual(1.0, report["by_symbol"]["HYPEUSDT"]["internal_match_ratio"])
        self.assertEqual(["LABUSDT"], report["unsupported_symbols"])
        self.assertFalse(report["gate"]["volume_used_for_gate"])
        self.assertAlmostEqual(
            5.0,
            report["by_symbol"]["HYPEUSDT"]["internal_to_external_volume_ratio"]["median"],
        )
        self.assertEqual("exactly_mapped_symbols", report["gate"]["scope"])

    def test_missing_reference_fails_gate_without_division_error(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        audit = ExternalPriceAudit(
            {"ZECUSDT": []},
            start=start,
            end=start + timedelta(hours=1),
            thresholds=PriceAuditThresholds(minimum_matched_candles=1),
        )
        audit.consume(_internal_candle(start, 101, symbol="ZECUSDT"))
        report = audit.report()

        self.assertFalse(report["gate"]["passed"])
        self.assertEqual(1, report["by_symbol"]["ZECUSDT"]["missing_external"])
        self.assertIsNone(
            report["by_symbol"]["ZECUSDT"]["price_deviation_bps"]["close"]["p95"]
        )

    def test_floor_15m_preserves_utc(self):
        value = datetime(2026, 7, 1, 12, 29, 59, tzinfo=UTC)
        self.assertEqual(
            datetime(2026, 7, 1, 12, 15, tzinfo=UTC),
            floor_15m(value),
        )

    def test_external_coverage_and_prompt_parse_ratio_are_gated(self):
        start = datetime(2026, 7, 1, tzinfo=UTC)
        external = [
            ExternalCandle(
                symbol="HYPEUSDT",
                timestamp=start + timedelta(minutes=15 * index),
                close_time=start + timedelta(minutes=15 * (index + 1))
                - timedelta(milliseconds=1),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=20,
            )
            for index in range(3)
        ]
        audit = ExternalPriceAudit(
            {"HYPEUSDT": external},
            start=start,
            end=start + timedelta(hours=1),
            thresholds=PriceAuditThresholds(
                minimum_matched_candles=1,
                minimum_external_match_ratio=0.5,
            ),
        )
        audit.consume(_internal_candle(start, 101))
        report = audit.report(requests_seen=100, requests_parsed=90)

        self.assertFalse(report["gate"]["passed"])
        self.assertEqual(0.9, report["prompt_parse_ratio"])
        self.assertTrue(
            any("external_match_ratio" in failure for failure in report["gate"]["failures"])
        )
        self.assertTrue(
            any("prompt_parse_ratio" in failure for failure in report["gate"]["failures"])
        )

    def test_rejects_nonfinite_or_negative_thresholds(self):
        invalid = (
            {"maximum_close_p95_bps": float("nan")},
            {"maximum_close_bps": float("inf")},
            {"maximum_close_bps": -1},
            {"minimum_external_match_ratio": float("nan")},
        )
        for values in invalid:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    PriceAuditThresholds(**values)


def _internal_candle(
    timestamp: datetime,
    close: float,
    *,
    symbol: str = "HYPEUSDT",
    volume: float = 1,
) -> Candle:
    return Candle(
        symbol=symbol,
        timeframe="15m",
        timestamp=timestamp,
        open=close - 1,
        high=close + 1,
        low=close - 2,
        close=close,
        volume=volume,
        observed_at=timestamp + timedelta(minutes=20),
        source_request_id=1,
    )


if __name__ == "__main__":
    unittest.main()
