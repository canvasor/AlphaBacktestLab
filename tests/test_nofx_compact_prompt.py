from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone

from alpha_backtest_lab.nofx.account import AccountConfig, SimulatedAccount
from alpha_backtest_lab.nofx.compact_prompt import CompactPromptBuilder
from alpha_backtest_lab.nofx.counterfactual import COMPACT_SYSTEM_PROMPT, LlmPolicy
from alpha_backtest_lab.nofx.llm import ProviderResult
from alpha_backtest_lab.nofx.parser import parse_nofx_prompt
from alpha_backtest_lab.nofx.timeline import RollingMarketState
from tests.test_nofx_parser import SAMPLE_PROMPT, request_with_prompt


UTC = timezone.utc


class NofxCompactPromptTest(unittest.TestCase):
    def test_uses_only_completed_candles_and_simulated_account(self):
        request = request_with_prompt(SAMPLE_PROMPT)
        snapshot = parse_nofx_prompt(request)
        market = RollingMarketState()
        update = market.observe(snapshot, request.created_at)
        account = SimulatedAccount(AccountConfig()).advance(
            completed_bars=update.completed_bars,
            current_bars=update.current_bars,
            mark_prices=update.mark_prices,
            as_of=request.created_at,
        )
        builder = CompactPromptBuilder()

        payload = builder.payload(snapshot, account, market)
        rendered = builder.render(snapshot, account, market)

        recent = payload["symbols"]["HYPEUSDT"]["r15"]
        self.assertEqual(["07-17 12:30", "07-17 12:45"], [row[0] for row in recent])
        self.assertNotIn("07-17 13:00", rendered)
        self.assertIn("Account: Equity 10000.00", rendered)
        self.assertNotIn("Equity 18.41", rendered)
        last_closed = payload["symbols"]["HYPEUSDT"]["tf"]["15m"]["t"]
        self.assertLessEqual(
            datetime.fromisoformat(last_closed),
            datetime(2026, 7, 17, 13, 1, 24, tzinfo=UTC),
        )

    def test_estimator_is_conservative_for_token_dense_json(self):
        builder = CompactPromptBuilder()

        self.assertEqual(1_000, builder.estimate_tokens("x" * 500, "1" * 1_000))

    def test_compact_policy_replaces_stale_captured_system_limits(self):
        class CapturingProvider:
            name = "capturing"

            def __init__(self):
                self.request = None

            def complete(self, request):
                self.request = request
                return ProviderResult(
                    content='<decision>[{"symbol":"HYPEUSDT","action":"wait"}]</decision>',
                    usage={"finish_reason": "stop"},
                )

        request = replace(
            request_with_prompt(SAMPLE_PROMPT),
            system_prompt="Position Value Limit: max 9 USDT",
        )
        snapshot = parse_nofx_prompt(request)
        market = RollingMarketState()
        market.observe(snapshot, request.created_at)
        account = SimulatedAccount(AccountConfig()).snapshot(request.created_at)
        provider = CapturingProvider()

        policy = LlmPolicy(provider, prompt_mode="compact")
        policy.decide(request, snapshot, account, market)

        self.assertEqual(COMPACT_SYSTEM_PROMPT, provider.request.system_prompt)
        self.assertNotIn("max 9 USDT", provider.request.system_prompt)
        self.assertEqual(1, policy.stats()["finish_reason_stop"])


if __name__ == "__main__":
    unittest.main()
