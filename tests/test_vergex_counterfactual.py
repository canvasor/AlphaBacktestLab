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
        self.assertEqual("2026-01-01T00:03:00+00:00", first.data_stats["first_market_at"])
        self.assertEqual(first.timeline_sha256, second.timeline_sha256)
        self.assertEqual(first.to_dict(), second.to_dict())


if __name__ == "__main__":
    unittest.main()
