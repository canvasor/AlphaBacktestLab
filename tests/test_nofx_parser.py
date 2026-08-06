from __future__ import annotations

import unittest
from datetime import datetime, timezone

from alpha_backtest_lab.nofx.dataset import build_market_dataset
from alpha_backtest_lab.nofx.models import NofxRequest
from alpha_backtest_lab.nofx.parser import parse_nofx_prompt


UTC = timezone.utc


def request_with_prompt(prompt: str, request_id: int = 1) -> NofxRequest:
    return NofxRequest(
        id=request_id,
        created_at=datetime(2026, 7, 17, 13, 1, 24, tzinfo=UTC),
        request_id=f"request-{request_id}",
        prompt_hash=f"hash-{request_id}",
        system_prompt="system",
        user_prompt=prompt,
    )


SAMPLE_PROMPT = """Time: 2026-07-17 12:56:43 UTC | Period: #2 | Runtime: 0 minutes

Account: Equity 18.41 | Balance 18.31 (99.4%) | PnL +0.00% | Margin 0.0% | Positions 0

Current Positions: None

## Candidate Coins (1 coins)

=== HYPEUSDT Market Data ===

current_price = 59.6940, current_ema20 = 59.990, current_macd = -0.012, current_rsi7 = 36.052

Open Interest: Latest: 4633016.10 Average: 4628383.08

Funding Rate: -6.09e-05

=== 15M Timeframe (oldest -> latest) ===

Time(UTC)      Open      High      Low       Close     Volume
07-17 12:30    60.0610   60.1210   59.8630   60.0140   77483.07
07-17 12:45    60.0140   60.0140   59.6190   59.6940   91130.83
07-17 13:00    59.6940   59.6940   59.6940   59.6940   0.00 <- current

EMA20: [60.0594, 60.0550, 60.0207]
ATR14: 0.3958

=== 30M Timeframe (oldest -> latest) ===

Time(UTC)      Open      High      Low       Close     Volume
07-17 12:30    60.0610   60.1210   59.6190   59.6940   168613.90
"""


class NofxParserTest(unittest.TestCase):
    def test_parses_real_time_header_market_fields_and_candles(self):
        snapshot = parse_nofx_prompt(request_with_prompt(SAMPLE_PROMPT))

        self.assertEqual(datetime(2026, 7, 17, 12, 56, 43, tzinfo=UTC), snapshot.market_time)
        self.assertEqual(18.41, snapshot.account_equity)
        self.assertFalse(snapshot.has_positions)
        market = snapshot.symbols["HYPEUSDT"]
        self.assertEqual(59.694, market.current_price)
        self.assertEqual(-6.09e-05, market.funding_rate)
        self.assertEqual(3, len(market.timeframes["15m"].candles))
        self.assertTrue(market.timeframes["15m"].candles[-1].is_current)
        self.assertEqual(0.3958, market.timeframes["15m"].indicators["atr14"])

    def test_dataset_excludes_current_candle_and_deduplicates(self):
        first = request_with_prompt(SAMPLE_PROMPT, 1)
        second = request_with_prompt(SAMPLE_PROMPT, 2)

        dataset = build_market_dataset([first, second])

        self.assertEqual(2, len(dataset.series("HYPEUSDT", "15m")))
        self.assertEqual(2, dataset.stats.current_candles_excluded)
        self.assertGreater(dataset.stats.duplicate_candles, 0)


if __name__ == "__main__":
    unittest.main()
