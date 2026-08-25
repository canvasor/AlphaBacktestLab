from __future__ import annotations

import hashlib
import unittest
from dataclasses import replace
from datetime import UTC, datetime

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

    def test_can_drain_market_after_decision_limit_without_calling_policy(self):
        requests = [
            request_at(3, "12-31 23:55", 7),
            request_at(8, "01-01 00:00", 8),
            request_at(13, "01-01 00:05", 9),
        ]
        version = hashlib.sha256(requests[0].system_prompt.encode("utf-8")).hexdigest()
        policy = WatchPolicy()

        result = run_vergex_counterfactual(
            requests,
            profile=NEXUS_PROFILE,
            policies={"watch": policy},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=version,
            max_decisions=1,
            drain_after_decision_limit=True,
        )

        self.assertEqual(1, policy.decisions)
        self.assertEqual(3, result.data_stats["requests_seen"])
        self.assertEqual(1, result.data_stats["decision_limit_reached"])
        self.assertEqual(2, result.data_stats["decision_bars_after_limit"])
        self.assertEqual("2026-01-01T00:13:00+00:00", result.data_stats["last_market_at"])


def request_at(minute: int, candle_time: str, request_id: int):
    rendered = prompt(candle_time=candle_time).replace(
        "**Timestamp**: 2026-01-01 00:03:00 UTC",
        f"**Timestamp**: 2026-01-01 00:{minute:02d}:00 UTC",
    )
    forming_start = minute - 3
    rendered = rendered.replace(
        "2026-01-01 00:00 UTC -> 2026-01-01 00:05 UTC (5m)",
        (
            f"2026-01-01 00:{forming_start:02d} UTC -> "
            f"2026-01-01 00:{forming_start + 5:02d} UTC (5m)"
        ),
    )
    base = request(rendered)
    market_time = datetime(2026, 1, 1, 0, minute, tzinfo=UTC)
    return replace(
        base,
        id=request_id,
        created_at=market_time,
        request_id=f"r{request_id}",
        market_timestamp=market_time.isoformat(),
    )


if __name__ == "__main__":
    unittest.main()
