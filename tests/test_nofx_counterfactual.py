from __future__ import annotations

import hashlib
import unittest
from dataclasses import replace
from datetime import datetime, timezone

from alpha_backtest_lab.nofx.account import AccountConfig
from alpha_backtest_lab.nofx.counterfactual import LlmPolicy, run_counterfactual
from alpha_backtest_lab.nofx.llm import OpenAICompatibleProvider, ProviderResult
from tests.test_nofx_parser import SAMPLE_PROMPT, request_with_prompt


UTC = timezone.utc


class ScriptedProvider:
    name = "scripted"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, request):
        self.prompts.append(request.user_prompt)
        index = len(self.prompts)
        if index == 1:
            decision = (
                '<decision>[{"symbol":"HYPEUSDT","action":"open_long","confidence":90,'
                '"leverage":1,"position_size_usd":1000,"stop_loss":58,"take_profit":66,'
                '"risk_usd":50}]</decision>'
            )
        elif index == 2:
            decision = '<decision>[{"symbol":"HYPEUSDT","action":"close_long"}]</decision>'
        else:
            decision = '<decision>[{"symbol":"HYPEUSDT","action":"wait"}]</decision>'
        return ProviderResult(content=decision, usage={"total_tokens": 10})


def prompt_at(minute: int) -> str:
    if minute == 1:
        return SAMPLE_PROMPT
    if minute == 16:
        return (
            SAMPLE_PROMPT.replace("Time: 2026-07-17 12:56:43", "Time: 2026-07-17 13:16:00")
            .replace(
                "07-17 13:00    59.6940   59.6940   59.6940   59.6940   0.00 <- current",
                "07-17 13:00    59.6940   60.5000   59.5000   60.0000   100.00\n"
                "07-17 13:15    60.0000   60.0000   60.0000   60.0000   0.00 <- current",
            )
            .replace("current_price = 59.6940", "current_price = 60.0000")
        )
    return (
        prompt_at(16)
        .replace("Time: 2026-07-17 13:16:00", "Time: 2026-07-17 13:31:00")
        .replace(
            "07-17 13:15    60.0000   60.0000   60.0000   60.0000   0.00 <- current",
            "07-17 13:15    60.0000   60.5000   59.5000   60.2000   100.00\n"
            "07-17 13:30    60.2000   60.2000   60.2000   60.2000   0.00 <- current",
        )
        .replace("current_price = 60.0000", "current_price = 60.2000")
    )


class NofxCounterfactualTest(unittest.TestCase):
    def test_llm_sees_position_and_close_executes_at_future_open(self):
        provider = ScriptedProvider()
        requests = []
        for index, minute in enumerate((1, 16, 31), 1):
            request = request_with_prompt(prompt_at(minute), index)
            requests.append(
                replace(request, created_at=datetime(2026, 7, 17, 13, minute, tzinfo=UTC))
            )

        result = run_counterfactual(
            requests,
            {"llm": LlmPolicy(provider, max_provider_calls=10)},
            account_config=AccountConfig(fee_bps=0, slippage_bps=0),
        )

        self.assertEqual(3, len(provider.prompts))
        self.assertNotIn("Equity 18.41", provider.prompts[0])
        self.assertIn("Positions 1", provider.prompts[1])
        self.assertIn("HYPEUSDT LONG", provider.prompts[1])
        self.assertEqual(1, len(result.accounts["llm"].trades))
        self.assertEqual("model_close", result.accounts["llm"].trades[0].exit_reason)
        self.assertEqual(3, result.policy_stats["llm"]["valid_responses"])

    def test_cache_key_changes_with_injected_prompt(self):
        provider = OpenAICompatibleProvider(api_base="https://example.test", api_key="secret", model="model")
        first = request_with_prompt(SAMPLE_PROMPT, 1)
        second = replace(first, user_prompt=SAMPLE_PROMPT.replace("Equity 18.41", "Equity 10000.00"))

        self.assertNotEqual(provider.cache_key(first), provider.cache_key(second))
        self.assertNotIn("secret", str(provider.config_summary()))

    def test_cache_key_changes_with_api_base(self):
        request = request_with_prompt(SAMPLE_PROMPT, 1)
        first = OpenAICompatibleProvider(
            api_base="https://first.example/v1", api_key="secret", model="model"
        )
        second = OpenAICompatibleProvider(
            api_base="https://second.example/v1", api_key="secret", model="model"
        )

        self.assertNotEqual(first.cache_key(request), second.cache_key(request))

    def test_decision_limit_stops_normally_without_an_extra_provider_call(self):
        provider = ScriptedProvider()
        requests = [
            replace(
                request_with_prompt(prompt_at(minute), index),
                created_at=datetime(2026, 7, 17, 13, minute, tzinfo=UTC),
            )
            for index, minute in enumerate((1, 16, 31), 1)
        ]

        result = run_counterfactual(
            requests,
            {"llm": LlmPolicy(provider, max_provider_calls=1)},
            account_config=AccountConfig(fee_bps=0, slippage_bps=0),
            max_decision_requests=1,
        )

        self.assertEqual(1, len(provider.prompts))
        self.assertEqual(1, result.data_stats["decision_requests"])
        self.assertEqual(1, result.data_stats["decision_limit_reached"])
        self.assertEqual(
            hashlib.sha256(b"1\n").hexdigest(),
            result.data_stats["decision_request_ids_sha256"],
        )
        self.assertIsNone(result.stopped_reason)

    def test_utc_daily_cadence_calls_once_per_day(self):
        provider = ScriptedProvider()
        next_day_prompt = (
            prompt_at(1)
            .replace("2026-07-17", "2026-07-18")
            .replace("07-17", "07-18")
        )
        requests = [
            replace(
                request_with_prompt(prompt_at(1), 1),
                created_at=datetime(2026, 7, 17, 13, 1, tzinfo=UTC),
            ),
            replace(
                request_with_prompt(prompt_at(16), 2),
                created_at=datetime(2026, 7, 17, 13, 16, tzinfo=UTC),
            ),
            replace(
                request_with_prompt(next_day_prompt, 3),
                created_at=datetime(2026, 7, 18, 13, 1, tzinfo=UTC),
            ),
        ]

        result = run_counterfactual(
            requests,
            {"llm": LlmPolicy(provider, max_provider_calls=10)},
            account_config=AccountConfig(fee_bps=0, slippage_bps=0),
            decision_cadence="utc-daily",
        )

        self.assertEqual(2, len(provider.prompts))
        self.assertEqual(2, result.data_stats["decision_requests"])
        self.assertEqual(1, result.data_stats["decision_cadence_skips"])
        self.assertEqual("utc-daily", result.data_stats["decision_cadence"])

        with self.assertRaisesRegex(ValueError, "decision_cadence"):
            run_counterfactual(
                [],
                {"llm": LlmPolicy(ScriptedProvider(), max_provider_calls=1)},
                decision_cadence="hourly",
            )

if __name__ == "__main__":
    unittest.main()
