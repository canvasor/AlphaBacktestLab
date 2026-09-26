import hashlib
import unittest
from types import SimpleNamespace

from alpha_backtest_lab.nofx.llm import OllamaCloudProvider
from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.actions import VergexActionError
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.llm import VergexLlmPolicy
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt, VergexPromptError
from alpha_backtest_lab.vergex.postfreeze import postfreeze_data_gate
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE
from tests.test_vergex_counterfactual import WatchPolicy, request_at
from tests.test_vergex_parser import prompt, request


class DiagnosticsTest(unittest.TestCase):
    def gate(self, data, expected=2, policies=None):
        return postfreeze_data_gate(
            {"passed": True, "checks": {"parse_ratio": True}}, data,
            versions=["known"], expected_requests=expected, policies=policies or {},
        )

    def test_unknown_version_parse_failures_are_not_hidden(self):
        data = {"requests_seen": 2, "source_exhausted": True, "versions": {
            "known": {"requests_seen": 1, "requests_accepted": 1},
            "unknown": {"requests_seen": 1, "parse_errors": 1},
        }}
        result = self.gate(data)
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["known_prompt_versions"])
        self.assertTrue(result["checks"]["complete_request_window"])

    def test_coverage_and_provider_budget_are_independent(self):
        data = {"requests_seen": 2, "source_exhausted": True, "versions": {}}
        self.assertTrue(self.gate(data)["passed"])
        self.assertFalse(self.gate(data, expected=3)["passed"])
        self.assertFalse(self.gate({**data, "source_exhausted": False})["passed"])
        self.assertFalse(self.gate(data, policies={"llm": {"provider_budget_exhausted": 1}})["passed"])

    def test_parser_identifies_stale_fallback_without_accepting_it(self):
        text = prompt().replace("- Current Price: 10.6", "- Current Price: 10.6 (note: not a live price — source kline_close_fallback, up to one interval stale; treat with lower confidence)")
        with self.assertRaises(VergexPromptError) as caught:
            parse_vergex_prompt(request(text))
        self.assertEqual("stale_price_fallback", caught.exception.code)

    def test_error_counts_continue_after_sample_cap(self):
        req = request("bad prompt")
        result = run_vergex_counterfactual(
            [req] * 60, profile=NEXUS_PROFILE, policies={"watch": WatchPolicy()},
            account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=hashlib.sha256(req.system_prompt.encode()).hexdigest(),
        )
        self.assertEqual(50, len(result.data_stats["errors"]))
        self.assertEqual({"missing_timestamp": 60}, result.data_stats["parse_error_counts"])
        self.assertTrue(result.data_stats["source_exhausted"])

    def test_decision_limit_does_not_claim_source_exhaustion(self):
        requests = [request_at(3, "12-31 23:55", 7), request_at(8, "01-01 00:00", 8)]
        result = run_vergex_counterfactual(
            requests, profile=NEXUS_PROFILE, policies={"watch": WatchPolicy()},
            account_config=PortfolioConfig(execution_timeframe="5m"), max_decisions=1,
            system_prompt_sha256=hashlib.sha256(requests[0].system_prompt.encode()).hexdigest(),
        )
        self.assertFalse(result.data_stats["source_exhausted"])

    def test_llm_error_counter_survives_sample_cap_and_state_storage(self):
        provider = OllamaCloudProvider(api_base="https://example.invalid", api_key="test", model="test")
        policy = VergexLlmPolicy(NEXUS_PROFILE, provider)
        snapshot = SimpleNamespace(request_id=1, market_time=request(prompt()).created_at)
        for _ in range(25):
            policy._record_error(snapshot, VergexActionError("symbol_not_available", "BTCUSDT"))
        self.assertEqual(20, len(policy.stats()["errors"]))
        self.assertEqual(25, policy.stats()["error_code_symbol_not_available"])
        policy.load_state_dict(policy.state_dict())
        self.assertEqual(25, policy.stats()["error_code_symbol_not_available"])
