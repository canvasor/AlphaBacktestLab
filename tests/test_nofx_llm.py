from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from alpha_backtest_lab.nofx.account import AccountConfig, SimulatedAccount
from alpha_backtest_lab.nofx.counterfactual import LlmPolicy, ProviderCallBudgetExceeded
from alpha_backtest_lab.nofx.llm import (
    LlmDecisionError,
    OllamaCloudProvider,
    OpenAICompatibleProvider,
    ReplayCache,
    decision_to_order,
    extract_chat_content,
    parse_decisions,
    validate_decisions,
)
from alpha_backtest_lab.nofx.parser import parse_nofx_prompt
from alpha_backtest_lab.nofx.prompt import inject_account_state
from alpha_backtest_lab.nofx.timeline import RollingMarketState
from tests.test_nofx_parser import SAMPLE_PROMPT, request_with_prompt


class NofxLlmTest(unittest.TestCase):
    def test_replay_cache_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "cache.sqlite"
            cache = ReplayCache(path)
            cache.close()

            self.assertTrue(path.is_file())

    def test_extracts_openai_content_and_decision_array(self):
        content = '<reasoning>wait</reasoning><decision>```json\n[{"symbol":"HYPEUSDT","action":"wait"}]\n```</decision>'
        payload = json.dumps({"choices": [{"message": {"content": content}}]})

        self.assertEqual(content, extract_chat_content(payload))
        self.assertEqual([{"symbol": "HYPEUSDT", "action": "wait"}], parse_decisions(content))

    def test_requires_decision_xml_block(self):
        with self.assertRaises(LlmDecisionError):
            parse_decisions('[{"symbol":"HYPEUSDT","action":"wait"}]')

    def test_rejects_open_with_insufficient_reward_risk(self):
        snapshot = parse_nofx_prompt(request_with_prompt(SAMPLE_PROMPT))
        decisions = [
            {
                "symbol": "HYPEUSDT",
                "action": "open_long",
                "confidence": 90,
                "leverage": 2,
                "position_size_usd": 9,
                "stop_loss": 58,
                "take_profit": 61,
                "risk_usd": 1,
            }
        ]

        valid, errors = validate_decisions(decisions, snapshot)

        self.assertEqual([], valid)
        self.assertTrue(any("reward/risk" in error for error in errors))

    def test_rejects_non_positive_risk_budget(self):
        snapshot = parse_nofx_prompt(request_with_prompt(SAMPLE_PROMPT))
        decisions = [
            {
                "symbol": "HYPEUSDT",
                "action": "open_long",
                "confidence": 90,
                "leverage": 2,
                "position_size_usd": 9,
                "stop_loss": 58,
                "take_profit": 63,
                "risk_usd": 0,
            }
        ]

        valid, errors = validate_decisions(decisions, snapshot)

        self.assertEqual([], valid)
        self.assertTrue(any("risk_usd must be positive" in error for error in errors))

    def test_empty_response_is_cached_and_consumes_logical_call_budget(self):
        payload = {
            "choices": [{"message": {"content": "", "reasoning_content": "unfinished reasoning"}, "finish_reason": "length"}],
            "usage": {"total_tokens": 100},
        }

        class Response:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return payload

        with tempfile.TemporaryDirectory() as directory:
            cache = ReplayCache(Path(directory) / "cache.sqlite")
            provider = OpenAICompatibleProvider(
                api_base="https://example.test",
                api_key="secret",
                model="model",
                cache=cache,
                thinking_mode="disabled",
            )
            policy = LlmPolicy(provider, max_provider_calls=1)
            first = request_with_prompt(SAMPLE_PROMPT, 1)
            second = replace(first, id=2, user_prompt=SAMPLE_PROMPT.replace("12:56:43", "12:57:43"))
            snapshot = parse_nofx_prompt(first)
            account = SimulatedAccount(AccountConfig()).snapshot(
                datetime(2026, 7, 17, 13, 1, tzinfo=timezone.utc)
            )
            with patch("alpha_backtest_lab.nofx.llm.requests.post", return_value=Response()) as post:
                policy.decide(first, snapshot, account, RollingMarketState())
                with self.assertRaises(ProviderCallBudgetExceeded):
                    policy.decide(second, parse_nofx_prompt(second), account, RollingMarketState())
                cached = provider.complete(
                    replace(
                        first,
                        user_prompt=inject_account_state(first.user_prompt, account),
                    )
                )
            cache.close()

        self.assertEqual(1, provider.logical_calls)
        self.assertEqual(1, provider.network_calls)
        self.assertTrue(cached.cached)
        self.assertEqual("unfinished reasoning", cached.content)
        self.assertEqual(1, post.call_count)
        self.assertEqual(
            {"type": "disabled"},
            post.call_args.kwargs["json"]["thinking"],
        )
        self.assertEqual(1, policy.stats()["provider_calls"])

    def test_thinking_mode_is_validated(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleProvider(
                api_base="https://example.test",
                api_key="secret",
                model="model",
                thinking_mode="sometimes",
            )

    def test_ollama_cloud_uses_native_thinking_control_and_maps_usage(self):
        payload = {
            "message": {
                "role": "assistant",
                "content": '<decision>[{"symbol":"HYPEUSDT","action":"wait"}]</decision>',
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 11,
            "eval_count": 9,
        }

        class Response:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return payload

        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            max_output_tokens=512,
            thinking_mode="disabled",
        )
        with patch("alpha_backtest_lab.nofx.llm.requests.post", return_value=Response()) as post:
            result = provider.complete(request_with_prompt(SAMPLE_PROMPT, 1))

        called = post.call_args.kwargs
        self.assertEqual("https://ollama.com/api/chat", post.call_args.args[0])
        self.assertFalse(called["json"]["think"])
        self.assertEqual(512, called["json"]["options"]["num_predict"])
        self.assertEqual(11, result.usage["prompt_tokens"])
        self.assertEqual(9, result.usage["completion_tokens"])
        self.assertEqual(20, result.usage["total_tokens"])
        self.assertEqual("stop", result.usage["finish_reason"])
        self.assertEqual(1, result.usage["complete_responses"])
        self.assertNotIn("thinking_responses", result.usage)
        self.assertNotIn("secret", str(provider.config_summary()))

    def test_ollama_cloud_rejects_incomplete_or_missing_telemetry(self):
        payloads = [
            {
                "message": {
                    "content": '<decision>[{"symbol":"HYPEUSDT","action":"wait"}]</decision>'
                },
                "done": False,
                "done_reason": "stop",
                "prompt_eval_count": 11,
                "eval_count": 9,
            },
            {
                "message": {
                    "content": '<decision>[{"symbol":"HYPEUSDT","action":"wait"}]</decision>'
                },
                "done": True,
                "done_reason": "stop",
            },
        ]

        for payload in payloads:
            with self.subTest(payload=payload):
                class Response:
                    status_code = 200

                    @staticmethod
                    def raise_for_status():
                        return None

                    @staticmethod
                    def json():
                        return payload

                provider = OllamaCloudProvider(
                    api_base="https://ollama.com/v1",
                    api_key="secret",
                    model="deepseek-v4-flash:cloud",
                )
                with patch(
                    "alpha_backtest_lab.nofx.llm.requests.post",
                    return_value=Response(),
                ):
                    result = provider.complete(request_with_prompt(SAMPLE_PROMPT, 1))

                self.assertEqual(0, result.usage["complete_responses"])
                with self.assertRaises(LlmDecisionError):
                    parse_decisions(result.content)

    def test_ollama_cloud_does_not_retry_non_retryable_4xx(self):
        class Response:
            status_code = 401

            @staticmethod
            def raise_for_status():
                raise requests.HTTPError("unauthorized")

        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            max_retries=2,
        )
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response(),
        ) as post:
            with self.assertRaises(requests.HTTPError):
                provider.complete(request_with_prompt(SAMPLE_PROMPT, 1))

        self.assertEqual(1, post.call_count)
        self.assertEqual(1, provider.network_calls)

    def test_managed_risk_accepts_signal_only_open_and_builds_bounded_order(self):
        snapshot = parse_nofx_prompt(request_with_prompt(SAMPLE_PROMPT))
        raw = [
            {
                "symbol": "HYPEUSDT",
                "action": "open_long",
                "confidence": 90,
                "leverage": 2,
            }
        ]

        managed, managed_errors = validate_decisions(raw, snapshot, managed_risk=True)
        legacy, legacy_errors = validate_decisions(raw, snapshot)

        self.assertEqual([], managed_errors)
        self.assertEqual(1, len(managed))
        self.assertEqual([], legacy)
        self.assertTrue(any("position_size_usd" in error for error in legacy_errors))
        order = decision_to_order(
            managed[0],
            datetime(2026, 7, 17, 13, 1, tzinfo=timezone.utc),
            managed_risk=True,
            atr=2.5,
        )
        self.assertIsNone(order.position_size_usd)
        self.assertIsNone(order.stop_loss)
        self.assertIsNone(order.take_profit)
        with self.assertRaisesRegex(LlmDecisionError, "positive finite ATR"):
            decision_to_order(
                managed[0],
                datetime(2026, 7, 17, 13, 1, tzinfo=timezone.utc),
                managed_risk=True,
                atr=None,
            )
        self.assertEqual(2.5, order.atr)

    def test_retry_cannot_exceed_http_call_budget(self):
        class Response:
            status_code = 500

            @staticmethod
            def raise_for_status():
                raise requests.HTTPError("server error")

        provider = OpenAICompatibleProvider(
            api_base="https://example.test",
            api_key="secret",
            model="model",
            max_retries=2,
        )
        policy = LlmPolicy(provider, max_provider_calls=1)
        request = request_with_prompt(SAMPLE_PROMPT, 1)
        snapshot = parse_nofx_prompt(request)
        account = SimulatedAccount(AccountConfig()).snapshot(
            datetime(2026, 7, 17, 13, 1, tzinfo=timezone.utc)
        )

        with patch("alpha_backtest_lab.nofx.llm.requests.post", return_value=Response()) as post:
            with self.assertRaises(ProviderCallBudgetExceeded):
                policy.decide(request, snapshot, account, RollingMarketState())

        self.assertEqual(1, provider.logical_calls)
        self.assertEqual(1, provider.network_calls)
        self.assertEqual(1, post.call_count)


if __name__ == "__main__":
    unittest.main()
