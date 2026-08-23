from __future__ import annotations

import hashlib
import json
import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.vergex.parser import VergexPromptError, parse_vergex_prompt


def request(prompt: str, *, agent: str = "Nexus") -> CapturedRequest:
    tools = [{"type": "function", "function": {"name": "watch", "parameters": {}}}]
    return CapturedRequest(
        id=7,
        created_at=datetime(2026, 1, 1, 0, 4, tzinfo=UTC),
        request_id="r7",
        decision_id="d7",
        platform_name="Vergex",
        agent_name=agent,
        requested_model="deepseek-v4-flash",
        endpoint="/vergex/nexus/v1/chat/completions",
        mode="capture",
        market_timestamp="2026-01-01T00:03:00Z",
        prompt_hash="hash",
        system_prompt="strategy\n\n## Risk Management Rules\nrisk",
        user_prompt=prompt,
        raw_request_json=json.dumps({"messages": [], "tools": tools}),
    )


def prompt(*, candle_time: str = "12-31 23:55", high: str = "11") -> str:
    frame = """
#### BTCUSDT ({timeframe})

**Bars** (1 candles):

| Time | Open | High | Low | Close | Volume |
| {candle_time} | 10 | {high} | 9 | 10.5 | 100 |

**Current period (forming, not yet closed):**
- Period: {start} UTC -> {end} UTC ({timeframe}), elapsed 3/5 min
- Current price: 10.6
"""
    frames = "".join(
        frame.format(
            timeframe=timeframe,
            candle_time={"5m": candle_time, "15m": "12-31 23:45", "1h": "12-31 23:00"}[timeframe],
            high=high,
            start={"5m": "2026-01-01 00:00", "15m": "2026-01-01 00:00", "1h": "2026-01-01 00:00"}[timeframe],
            end={"5m": "2026-01-01 00:05", "15m": "2026-01-01 00:15", "1h": "2026-01-01 01:00"}[timeframe],
        )
        for timeframe in ("5m", "15m", "1h")
    )
    return f"""# Trading Context

**Timestamp**: 2026-01-01 00:03:00 UTC

## Account Summary

| Metric | Value |
| Initial Balance | 16 |
| Total Equity | 16 |

## Performance Statistics

| Metric | Value |
| Total Trades | 0 |

## Market Data

### BTCUSDT

**Signal Sources**: AI500 Smart Score (Score 63.8)
- Current Price: 10.6
**Min Order Size**: 10.00 USDT (0.01 coins)
{frames}
## Your Task
watch
"""


def static_prompt() -> str:
    return (
        prompt()
        .replace("#### BTCUSDT (5m)", "#### BTCUSDT (4h)")
        .replace("| 12-31 23:55 |", "| 12-31 20:00 |")
        .replace(
            "2026-01-01 00:00 UTC -> 2026-01-01 00:05 UTC (5m)",
            "2026-01-01 00:00 UTC -> 2026-01-01 04:00 UTC (4h)",
        )
    )


class VergexParserTest(unittest.TestCase):
    def test_parses_nexus_tables_and_uses_previous_year(self):
        snapshot = parse_vergex_prompt(request(prompt()))

        market = snapshot.symbols["BTCUSDT"]
        self.assertEqual(63.8, market.ai500_score)
        self.assertEqual(0.01, market.min_order_quantity)
        self.assertEqual(datetime(2025, 12, 31, 23, 55, tzinfo=UTC), market.timeframes["5m"].candles[0].timestamp)
        self.assertEqual(datetime(2026, 1, 1, 0, 5, tzinfo=UTC), market.forming_periods["5m"].end)
        self.assertIsNotNone(snapshot.tools_schema_sha256)
        self.assertEqual(hashlib.sha256(b"strategy").hexdigest(), snapshot.strategy_rule_sha256)

    def test_parses_hugeincrease_with_its_own_profile(self):
        snapshot = parse_vergex_prompt(request(prompt(), agent="hugeincrease"))

        self.assertEqual("hugeincrease", snapshot.agent_name)
        self.assertEqual({"5m", "15m", "1h"}, set(snapshot.symbols["BTCUSDT"].timeframes))

    def test_parses_highoi_signal_flow_with_its_own_profile(self):
        rendered = prompt().replace(
            "AI500 Smart Score (Score 63.8)", "Netflow Top (Flow 14.39M)"
        )
        snapshot = parse_vergex_prompt(request(rendered, agent="highoi"))
        market = snapshot.symbols["BTCUSDT"]

        self.assertEqual("highoi", snapshot.agent_name)
        self.assertIsNone(market.ai500_score)
        self.assertEqual("Netflow Top (Flow 14.39M)", market.metadata["signal_sources"])
        self.assertEqual(14_390_000, market.metadata["signal_flow_usd"])
        self.assertEqual({"5m", "15m", "1h"}, set(market.timeframes))

    def test_parses_static_with_its_own_multitimeframe_profile(self):
        snapshot = parse_vergex_prompt(request(static_prompt(), agent="static"))

        self.assertEqual("static", snapshot.agent_name)
        self.assertEqual({"15m", "1h", "4h"}, set(snapshot.symbols["BTCUSDT"].timeframes))

    def test_rejects_future_closed_bar(self):
        with self.assertRaisesRegex(VergexPromptError, "future_closed_candle"):
            parse_vergex_prompt(request(prompt(candle_time="01-01 00:00")))

    def test_rejects_invalid_ohlc_bounds(self):
        with self.assertRaisesRegex(VergexPromptError, "invalid_ohlc_bounds"):
            parse_vergex_prompt(request(prompt(high="9.5")))

    def test_repairs_only_small_source_rounding_error(self):
        snapshot = parse_vergex_prompt(request(prompt(high="10.499")))

        market = snapshot.symbols["BTCUSDT"]
        self.assertEqual(10.5, market.timeframes["5m"].candles[0].high)
        self.assertEqual(3, market.metadata["ohlc_rounding_repairs"])

    def test_parses_funding_oi_and_netflow_tables_by_symbol(self):
        auxiliary = """
#### Funding Rates
| Symbol | Rate | Interval |
| BTCUSDT | -0.010000% | 8h |
#### Open Interest
| Symbol | OI | OI (USDT) | 1H Chg | 4H Chg |
| BTCUSDT | 100 | 1060 | +2.00% | -1.00% |
#### Institution Netflow
| Symbol | 5M | 1H | 4H |
| BTCUSDT | 50 | -100 | -200 |
"""
        rendered = prompt().replace("\n## Your Task", auxiliary + "\n## Your Task")
        market = parse_vergex_prompt(request(rendered)).symbols["BTCUSDT"]

        self.assertEqual(-0.0001, market.funding_rate)
        self.assertEqual(100, market.open_interest_latest)
        self.assertEqual(0.02, market.metadata["open_interest_changes_pct"]["1H"])
        self.assertEqual(50, market.metadata["institution_netflow"]["5M"])


if __name__ == "__main__":
    unittest.main()
