from __future__ import annotations

import hashlib
import unittest

from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE

from tests.test_vergex_parser import prompt, request


class WatchPolicy:
    name = "watch"

    def __init__(self) -> None:
        self.decisions = 0

    def decide(self, snapshot, account, market):
        self.decisions += 1
        return ()

    def stats(self):
        return {"decisions": self.decisions}


class VergexCounterfactualTest(unittest.TestCase):
    def test_freezes_system_version_and_is_deterministic(self):
        selected = request(prompt())
        skipped = request(prompt())
        skipped = skipped.__class__(
            **{**skipped.__dict__, "id": 8, "system_prompt": "other strategy"}
        )
        version = hashlib.sha256(selected.system_prompt.encode("utf-8")).hexdigest()

        first = run_vergex_counterfactual(
            [skipped, selected],
            profile=NEXUS_PROFILE,
            policies={"watch": WatchPolicy()},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=version,
        )
        second = run_vergex_counterfactual(
            [skipped, selected],
            profile=NEXUS_PROFILE,
            policies={"watch": WatchPolicy()},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=version,
        )

        self.assertEqual(1, first.data_stats["version_skipped"])
        self.assertEqual(1, first.data_stats["requests_parsed"])
        self.assertEqual([version], first.to_dict()["system_prompt_sha256_allowlist"])
        self.assertEqual("2026-01-01T00:03:00+00:00", first.data_stats["first_market_at"])
        self.assertEqual(first.timeline_sha256, second.timeline_sha256)
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_accepts_only_explicit_multi_version_allowlist(self):
        first_request = request(prompt())
        second_request = first_request.__class__(
            **{**first_request.__dict__, "id": 8, "system_prompt": "other strategy"}
        )
        versions = {
            hashlib.sha256(item.system_prompt.encode("utf-8")).hexdigest()
            for item in (first_request, second_request)
        }

        result = run_vergex_counterfactual(
            [first_request, second_request],
            profile=NEXUS_PROFILE,
            policies={"watch": WatchPolicy()},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            allowed_system_prompt_sha256=versions,
        )

        self.assertEqual(2, result.data_stats["requests_parsed"])
        self.assertNotIn("version_skipped", result.data_stats)
        self.assertEqual(versions, set(result.system_prompt_sha256_allowlist))
        self.assertIsNone(result.system_prompt_sha256)

    def test_requires_account_config_for_every_policy(self):
        selected = request(prompt())
        version = hashlib.sha256(selected.system_prompt.encode("utf-8")).hexdigest()

        with self.assertRaisesRegex(ValueError, "exactly match"):
            run_vergex_counterfactual(
                [selected],
                profile=NEXUS_PROFILE,
                policies={"one": WatchPolicy(), "two": WatchPolicy()},
                account_config={"one": PortfolioConfig(execution_timeframe="5m")},
                system_prompt_sha256=version,
            )

    def test_decision_selector_preserves_market_updates_without_calling_policy(self):
        selected = request(prompt())
        version = hashlib.sha256(selected.system_prompt.encode("utf-8")).hexdigest()
        policy = WatchPolicy()

        result = run_vergex_counterfactual(
            [selected],
            profile=NEXUS_PROFILE,
            policies={"watch": policy},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=version,
            decision_selector=lambda _market_time: False,
        )

        self.assertEqual(0, policy.decisions)
        self.assertEqual(1, result.data_stats["decision_bars_observed"])
        self.assertEqual(1, result.data_stats["decision_bars_sampled_out"])
        self.assertNotIn("decision_requests", result.data_stats)
        self.assertGreater(result.data_stats["completed_bars_observed"], 0)


if __name__ == "__main__":
    unittest.main()
