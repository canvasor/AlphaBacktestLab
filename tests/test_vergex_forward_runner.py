from __future__ import annotations

import json
import stat
import tempfile
import unittest
from argparse import Namespace
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from alpha_backtest_lab.nofx.llm import OllamaCloudProvider
from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.llm import (
    VERGEX_LLM_PROTOCOL_V2,
    VERGEX_LLM_STRATEGY_V2,
    VergexLlmConfig,
    VergexLlmPolicy,
)
from alpha_backtest_lab.vergex.profiles import AI500_PROFILE
from alpha_backtest_lab.vergex.strategy import Ai500StrategyConfig
from scripts.run_vergex_forward import (
    _atomic_json,
    _load_candidate,
    _validate_candidate_runtime,
    _validate_forward_start,
)


class VergexForwardRunnerTest(unittest.TestCase):
    def test_candidate_requires_complete_frozen_v2_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "candidate.json"
            report = candidate_report()
            path.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(report, _load_candidate(path, agent="ai500"))

            report["run"]["window"] = []
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "approved frozen"):
                _load_candidate(path, agent="ai500")

    def test_forward_start_must_be_after_development_window(self):
        report = candidate_report()
        with self.assertRaisesRegex(SystemExit, "after"):
            _validate_forward_start(
                datetime(2026, 7, 27, tzinfo=UTC), report
            )
        _validate_forward_start(datetime(2026, 7, 28, tzinfo=UTC), report)

    def test_runtime_must_match_candidate_parameters(self):
        strategy = Ai500StrategyConfig()
        portfolio = PortfolioConfig()
        policy = llm_policy()
        report = candidate_report(
            strategy=strategy, portfolio=portfolio, policy=policy
        )
        args = Namespace(
            llm_thinking_mode="disabled",
            max_estimated_prompt_tokens=15_000,
            max_output_tokens=2048,
        )
        _validate_candidate_runtime(
            args=args,
            candidate=report,
            strategy=strategy,
            portfolio_config=portfolio,
            llm_policy=policy,
        )
        args.max_output_tokens = 1024
        with self.assertRaisesRegex(SystemExit, "output token limit"):
            _validate_candidate_runtime(
                args=args,
                candidate=report,
                strategy=strategy,
                portfolio_config=portfolio,
                llm_policy=policy,
            )

    def test_atomic_json_replaces_complete_private_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            _atomic_json(path, {"cursor": 1}, mode=0o600, compact=True)
            _atomic_json(path, {"cursor": 2}, mode=0o600, compact=True)

            self.assertEqual({"cursor": 2}, json.loads(path.read_text()))
            self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
            self.assertFalse(path.with_name(".state.json.tmp").exists())


def llm_policy() -> VergexLlmPolicy:
    provider = OllamaCloudProvider(
        api_base="https://ollama.com/v1",
        api_key="secret",
        model="deepseek-v4-flash:cloud",
    )
    return VergexLlmPolicy(
        AI500_PROFILE,
        provider,
        config=VergexLlmConfig(
            strategy_version=VERGEX_LLM_STRATEGY_V2,
            tool_protocol_version=VERGEX_LLM_PROTOCOL_V2,
        ),
        max_estimated_prompt_tokens=15_000,
    )


def candidate_report(
    *,
    strategy: Ai500StrategyConfig | None = None,
    portfolio: PortfolioConfig | None = None,
    policy: VergexLlmPolicy | None = None,
) -> dict[str, object]:
    strategy = strategy or Ai500StrategyConfig()
    portfolio = portfolio or PortfolioConfig()
    policy = policy or llm_policy()
    return {
        "schema_version": 1,
        "run": {
            "agent": "ai500",
            "git_dirty": False,
            "llm_strategy_version": VERGEX_LLM_STRATEGY_V2,
            "window": {
                "kind": "development_research",
                "start": "2026-05-23T00:00:00+00:00",
                "end": "2026-07-27T00:00:00+00:00",
            },
            "provider": "ollama-cloud",
            "model_identity_gate": {"passed": True},
            "account_config": asdict(portfolio),
            "frozen_strategy": {"parameters": asdict(strategy)},
            "llm_config": policy.config(),
            "llm_thinking_mode": "disabled",
            "max_estimated_prompt_tokens": 15_000,
            "max_output_tokens": 2048,
        },
        "selection": {
            "candidate": "llm",
            "deployment_allowed": False,
            "market_data_policy": {
                "mode": "captured_prompt_only",
                "external_backfill": False,
            },
            "gate": {
                "diagnostic_checks_without_window_passed": True,
                "checks": {
                    "frozen_oos_window": False,
                    "minimum_trades": True,
                    "positive_return": True,
                    "profit_factor": True,
                    "max_drawdown": True,
                    "cost_2x_positive": True,
                    "prompt_market_data": True,
                    "llm_validity": True,
                },
            },
        },
    }


if __name__ == "__main__":
    unittest.main()
