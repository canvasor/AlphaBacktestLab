from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from alpha_backtest_lab.market import Candle, RollingMarketState, TimeframeSnapshot
from alpha_backtest_lab.nofx.llm import (
    LlmProviderCallBudgetExceeded,
    OllamaCloudProvider,
)
from alpha_backtest_lab.vergex.account import PortfolioAccount, PortfolioConfig
from alpha_backtest_lab.vergex.actions import parse_action_response
from alpha_backtest_lab.vergex.compact_prompt import VergexCompactPromptBuilder
from alpha_backtest_lab.vergex.llm import (
    VERGEX_LLM_PROTOCOL_V2,
    VERGEX_LLM_STRATEGY_V1,
    VERGEX_LLM_STRATEGY_V2,
    VERGEX_LLM_STRATEGY_V3,
    VergexLlmConfig,
    VergexLlmPolicy,
    _v2_market_ready,
    action_tools,
    compact_system_prompt,
)
from alpha_backtest_lab.vergex.models import (
    VergexDecisionFocus,
    VergexSnapshot,
    VergexSymbolSnapshot,
)
from alpha_backtest_lab.vergex.profiles import (
    AI500_PROFILE,
    HIGHOI_PROFILE,
    HUGEINCREASE_PROFILE,
    NEXUS_PROFILE,
    STATIC_PROFILE,
)
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt

from tests.test_vergex_parser import prompt, request


class Response:
    status_code = 200

    def __init__(self, name: str, arguments: dict[str, object]) -> None:
        self.payload = {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": name, "arguments": arguments}}],
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 100,
            "eval_count": 20,
        }

    @staticmethod
    def raise_for_status() -> None:
        return None

    def json(self) -> dict[str, object]:
        return self.payload


class VergexLlmTest(unittest.TestCase):
    def test_v2_is_explicit_symmetric_and_does_not_change_v1(self):
        v1 = compact_system_prompt(AI500_PROFILE, VERGEX_LLM_STRATEGY_V1)
        v2 = compact_system_prompt(AI500_PROFILE, VERGEX_LLM_STRATEGY_V2)

        self.assertIn("Trade exhaustion reversals", v1)
        self.assertNotIn("regime-first", v1)
        self.assertIn("symmetric regime-first trend policy", v2)
        self.assertIn("mirror every comparison", v2)
        self.assertIn("position or pending order", v2)
        self.assertIn("Return exactly one tool call", v2)
        self.assertNotEqual(v1, v2)

    def test_hugeincrease_prompt_is_regime_specific_and_v2_fails_closed(self):
        prompt_text = compact_system_prompt(HUGEINCREASE_PROFILE)

        self.assertIn("classify the 1h market as trend or range", prompt_text)
        self.assertIn("symmetrically to long and short", prompt_text)
        self.assertIn("account order", prompt_text)
        self.assertNotIn("Never open short", prompt_text)
        with self.assertRaisesRegex(ValueError, "not defined"):
            compact_system_prompt(HUGEINCREASE_PROFILE, VERGEX_LLM_STRATEGY_V2)

    def test_highoi_prompt_uses_captured_flow_and_v2_fails_closed(self):
        prompt_text = compact_system_prompt(HIGHOI_PROFILE)

        self.assertIn("`signal_flow`", prompt_text)
        self.assertIn("positive flow permits only a long", prompt_text)
        self.assertIn("negative flow permits only a short", prompt_text)
        self.assertIn("Open-interest changes", prompt_text)
        with self.assertRaisesRegex(ValueError, "not defined"):
            compact_system_prompt(HIGHOI_PROFILE, VERGEX_LLM_STRATEGY_V2)

    def test_static_prompt_is_range_specific_and_v2_fails_closed(self):
        prompt_text = compact_system_prompt(STATIC_PROFILE)

        self.assertIn("`range.windows`", prompt_text)
        self.assertIn("lower 25%", prompt_text)
        self.assertIn("upper 25%", prompt_text)
        self.assertIn("ETH, BNB, SOL, HYPE and ZEC", prompt_text)
        self.assertIn("completed 1h range break", prompt_text)
        self.assertIn("exactly one tool call per decision", prompt_text)
        self.assertIn("instead of emitting one watch call for every symbol", prompt_text)
        with self.assertRaisesRegex(ValueError, "not defined"):
            compact_system_prompt(STATIC_PROFILE, VERGEX_LLM_STRATEGY_V2)

        focused = compact_system_prompt(STATIC_PROFILE, VERGEX_LLM_STRATEGY_V3)
        self.assertIn("`research_focus`", focused)
        self.assertIn("only its proposed", focused)
        self.assertIn("Do not rank another symbol", focused)
        with self.assertRaisesRegex(ValueError, "not defined"):
            compact_system_prompt(AI500_PROFILE, VERGEX_LLM_STRATEGY_V3)

    def test_static_v3_requires_and_applies_exact_current_focus(self):
        snapshot = static_market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=STATIC_PROFILE.decision_delay_minutes,
            decision_timeframe=STATIC_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount().snapshot(snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            thinking_mode="disabled",
        )
        config = VergexLlmConfig(
            strategy_version=VERGEX_LLM_STRATEGY_V3,
            range_lookback=24,
        )
        with self.assertRaisesRegex(ValueError, "requires Static candidate focus"):
            VergexLlmPolicy(STATIC_PROFILE, provider, config=config)

        focus = VergexDecisionFocus(
            request_id=snapshot.request_id,
            market_time=snapshot.market_time,
            symbol="ETHUSDT",
            side="long",
            evidence=("aligned_edge_3of3", "candle_reversal", "rsi_turn"),
            edge_depth=0.1,
            source_version="static-range-candidate-probe-v2",
        )
        policy = VergexLlmPolicy(
            STATIC_PROFILE,
            provider,
            config=config,
            max_provider_calls=1,
            focus_resolver=lambda _market_time: focus,
        )
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response("watch", {"symbol": "ETHUSDT"}),
        ) as post:
            actions = policy.decide(snapshot, account, market)

        self.assertEqual("watch", actions[0].name)
        request_json = post.call_args.kwargs["json"]
        user_prompt = request_json["messages"][-1]["content"]
        self.assertIn('"research_focus"', user_prompt)
        self.assertIn('"side":"long"', user_prompt)
        self.assertIn('"symbol":"ETHUSDT"', user_prompt)
        self.assertNotIn("BTCUSDT", user_prompt)
        functions = {
            tool["function"]["name"]: tool["function"]
            for tool in request_json["tools"]
        }
        self.assertEqual(
            {"watch", "hold", "open_long", "close_position"}, set(functions)
        )
        self.assertEqual(
            ["ETHUSDT"],
            functions["watch"]["parameters"]["properties"]["symbol"]["enum"],
        )
        self.assertEqual(1, policy.stats()["focused_decisions"])
        self.assertEqual("ETHUSDT", policy.stats()["decision_samples"][0]["focus_symbol"])
        self.assertEqual(
            "static-range-candidate-probe-v2",
            policy.config()["research_focus_source_version"],
        )

    def test_static_v3_rejects_stale_focus_without_provider_call(self):
        snapshot = static_market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=STATIC_PROFILE.decision_delay_minutes,
            decision_timeframe=STATIC_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        stale = VergexDecisionFocus(
            request_id=snapshot.request_id + 1,
            market_time=snapshot.market_time,
            symbol="ETHUSDT",
            side="long",
            evidence=(),
            edge_depth=0,
            source_version="static-range-candidate-probe-v2",
        )
        policy = VergexLlmPolicy(
            STATIC_PROFILE,
            provider,
            config=VergexLlmConfig(
                strategy_version=VERGEX_LLM_STRATEGY_V3,
                range_lookback=24,
            ),
            focus_resolver=lambda _market_time: stale,
        )
        with patch("alpha_backtest_lab.nofx.llm.requests.post") as post:
            actions = policy.decide(
                snapshot, PortfolioAccount().snapshot(snapshot.market_time), market
            )

        self.assertEqual((), actions)
        self.assertFalse(post.called)
        self.assertEqual(1, policy.stats()["invalid_responses"])

    def test_policy_config_records_strategy_and_prompt_versions(self):
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        policy = VergexLlmPolicy(
            AI500_PROFILE,
            provider,
            config=VergexLlmConfig(strategy_version=VERGEX_LLM_STRATEGY_V2),
        )

        self.assertEqual(VERGEX_LLM_STRATEGY_V2, policy.config()["strategy_version"])
        self.assertEqual("vergex-compact-v1", policy.config()["prompt_version"])

        policy._counters.update({"decision_requests": 3, "valid_responses": 2})
        policy.provider.logical_calls = 2
        policy.provider.network_calls = 2
        restored_provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        restored = VergexLlmPolicy(
            AI500_PROFILE,
            restored_provider,
            config=VergexLlmConfig(strategy_version=VERGEX_LLM_STRATEGY_V2),
        )
        restored.load_state_dict(policy.state_dict())

        self.assertEqual(policy.state_dict(), restored.state_dict())

    def test_v2_tool_protocol_preserves_frozen_ai500_config(self):
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        policy = VergexLlmPolicy(
            AI500_PROFILE,
            provider,
            config=VergexLlmConfig(
                strategy_version=VERGEX_LLM_STRATEGY_V2,
                tool_protocol_version=VERGEX_LLM_PROTOCOL_V2,
            ),
        )

        self.assertEqual(
            {
                "prompt_version": "vergex-compact-v1",
                "strategy_version": "vergex-llm-strategy-v2",
                "no_call_warmup": True,
                "tool_protocol_version": "vergex-llm-tools-v2",
                "atr_stop_multiple": 1.0,
                "reward_risk": 2.0,
                "risk_fraction": 0.005,
                "risk_sizing_buffer": 0.95,
                "max_notional_fraction": 0.5,
            },
            policy.config(),
        )

    def test_v2_readiness_requires_complete_features_for_one_eligible_symbol(self):
        fields = {
            "ema20": 1.0,
            "ema50": 1.0,
            "ema_slope_pct": 0.1,
            "macd": 0.1,
            "rsi14": 50.0,
        }
        payload = {
            "symbols": {
                "BTCUSDT": {
                    "eligible": True,
                    "tf": {timeframe: dict(fields) for timeframe in ("15m", "1h", "4h")},
                }
            }
        }

        self.assertTrue(_v2_market_ready(payload, AI500_PROFILE))
        payload["symbols"]["BTCUSDT"]["tf"]["4h"]["ema50"] = None
        self.assertFalse(_v2_market_ready(payload, AI500_PROFILE))

    def test_v2_skips_provider_while_indicators_are_warming_up(self):
        snapshot = market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=AI500_PROFILE.decision_delay_minutes,
            decision_timeframe=AI500_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        policy = VergexLlmPolicy(
            AI500_PROFILE,
            provider,
            config=VergexLlmConfig(strategy_version=VERGEX_LLM_STRATEGY_V2),
        )

        actions = policy.decide(
            snapshot, PortfolioAccount().snapshot(snapshot.market_time), market
        )

        self.assertEqual((), actions)
        self.assertEqual(1, policy.stats()["warmup_skips"])
        self.assertEqual(0, policy.stats()["provider_calls"])

    def test_forward_policy_halts_when_provider_budget_is_exhausted(self):
        snapshot = market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=AI500_PROFILE.decision_delay_minutes,
            decision_timeframe=AI500_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        policy = VergexLlmPolicy(
            AI500_PROFILE,
            provider,
            max_provider_calls=0,
            halt_on_provider_budget_exhausted=True,
        )

        with self.assertRaises(LlmProviderCallBudgetExceeded):
            policy.decide(
                snapshot, PortfolioAccount().snapshot(snapshot.market_time), market
            )

        self.assertEqual(1, policy.stats()["provider_budget_exhausted"])

    def test_ollama_transmits_tools_and_normalizes_native_tool_call(self):
        captured = request(prompt())
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            thinking_mode="disabled",
        )
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response("watch", {"symbol": "BTCUSDT"}),
        ) as post:
            result = provider.complete(captured)

        self.assertEqual("watch", parse_action_response(result.content)[0].name)
        self.assertEqual("watch", post.call_args.kwargs["json"]["tools"][0]["function"]["name"])
        self.assertFalse(post.call_args.kwargs["json"]["think"])

    def test_policy_tool_schema_enumerates_only_current_context_symbols(self):
        tools = action_tools(
            HUGEINCREASE_PROFILE,
            candidate_symbols={"INUSDT", "BEATUSDT"},
            position_symbols={"OLDUSDT"},
        )
        functions = {tool["function"]["name"]: tool["function"] for tool in tools}

        self.assertEqual(
            ["BEATUSDT", "INUSDT"],
            functions["watch"]["parameters"]["properties"]["symbol"]["enum"],
        )
        self.assertEqual(
            ["BEATUSDT", "INUSDT"],
            functions["open_long"]["parameters"]["properties"]["symbol"]["enum"],
        )
        self.assertEqual(
            ["BEATUSDT", "INUSDT", "OLDUSDT"],
            functions["close_position"]["parameters"]["properties"]["symbol"]["enum"],
        )

    def test_tool_schema_removes_open_actions_while_account_is_managed(self):
        tools = action_tools(
            HUGEINCREASE_PROFILE,
            candidate_symbols={"INUSDT"},
            position_symbols={"BILLUSDT"},
            allow_open=False,
        )

        names = {tool["function"]["name"] for tool in tools}
        self.assertEqual({"watch", "hold", "close_position"}, names)

        short_tools = action_tools(
            STATIC_PROFILE,
            candidate_symbols={"ETHUSDT"},
            open_side="short",
        )
        short_names = {tool["function"]["name"] for tool in short_tools}
        self.assertIn("open_short", short_names)
        self.assertNotIn("open_long", short_names)

    def test_compact_prompt_uses_simulated_account_and_completed_market(self):
        snapshot = parse_vergex_prompt(request(prompt()))
        market = RollingMarketState(
            decision_delay_minutes=NEXUS_PROFILE.decision_delay_minutes,
            decision_timeframe=NEXUS_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount(PortfolioConfig(initial_equity=12_345)).snapshot(
            snapshot.market_time
        )

        rendered = VergexCompactPromptBuilder().render(
            snapshot, account, market, NEXUS_PROFILE
        )

        self.assertIn('"balance":12345.0', rendered)
        self.assertIn('"equity":12345.0', rendered)
        self.assertNotIn("Initial Balance", rendered)
        self.assertNotIn("Performance Statistics", rendered)
        self.assertIn('"t":"2026-01-01T00:00:00+00:00"', rendered)

        highoi_symbol = replace(
            snapshot.symbols["BTCUSDT"],
            metadata={"signal_flow_usd": 14_390_000.0},
        )
        highoi_snapshot = replace(
            snapshot,
            agent_name="highoi",
            symbols={"BTCUSDT": highoi_symbol},
        )
        highoi_rendered = VergexCompactPromptBuilder().render(
            highoi_snapshot, account, market, HIGHOI_PROFILE
        )
        self.assertIn('"signal_flow":14390000.0', highoi_rendered)
        self.assertNotIn('"signal_flow"', rendered)

    def test_policy_replaces_model_sizing_with_bounded_atr_risk(self):
        snapshot = market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=AI500_PROFILE.decision_delay_minutes,
            decision_timeframe=AI500_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount().snapshot(snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            thinking_mode="disabled",
        )
        policy = VergexLlmPolicy(AI500_PROFILE, provider, max_provider_calls=1)
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response(
                "open_long",
                {"symbol": "BTCUSDT", "leverage": 5},
            ),
        ) as post:
            action = policy.decide(snapshot, account, market)[0]

        risk = (snapshot.symbols["BTCUSDT"].current_price - action.stop_loss) * action.quantity
        self.assertLessEqual(risk, 47.5 + 1e-9)
        self.assertEqual("COINS", action.quantity_type)
        self.assertGreater(action.take_profit, snapshot.symbols["BTCUSDT"].current_price)
        self.assertLess(policy.stats()["max_estimated_prompt_tokens"], 10_000)
        self.assertEqual(
            "open_long", post.call_args.kwargs["json"]["tools"][2]["function"]["name"]
        )
        symbol_schema = post.call_args.kwargs["json"]["tools"][2]["function"][
            "parameters"
        ]["properties"]["symbol"]
        self.assertEqual(["BTCUSDT"], symbol_schema["enum"])

    def test_static_prompt_whitelist_and_range_risk_are_deterministic(self):
        snapshot = static_market_snapshot()
        market = RollingMarketState(
            decision_delay_minutes=STATIC_PROFILE.decision_delay_minutes,
            decision_timeframe=STATIC_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        account = PortfolioAccount().snapshot(snapshot.market_time)
        payload = VergexCompactPromptBuilder().payload(
            snapshot, account, market, STATIC_PROFILE
        )

        self.assertTrue(payload["symbols"]["ETHUSDT"]["eligible"])
        self.assertFalse(payload["symbols"]["BTCUSDT"]["eligible"])
        range_state = payload["symbols"]["ETHUSDT"]["range"]
        self.assertEqual(95.0, range_state["windows"]["24"]["low"])
        self.assertEqual(109.0, range_state["windows"]["24"]["high"])
        self.assertEqual(102.0, range_state["windows"]["24"]["mid"])

        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1",
            api_key="secret",
            model="deepseek-v4-flash:cloud",
            thinking_mode="disabled",
        )
        policy = VergexLlmPolicy(
            STATIC_PROFILE,
            provider,
            config=VergexLlmConfig(
                atr_stop_multiple=0.25,
                reward_risk=1.5,
                range_lookback=24,
            ),
            max_provider_calls=1,
        )
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response(
                "open_long", {"symbol": "ETHUSDT", "leverage": 3}
            ),
        ) as post:
            action = policy.decide(snapshot, account, market)[0]

        self.assertLess(action.stop_loss, 95.0)
        self.assertEqual(102.0, action.take_profit)
        self.assertGreaterEqual(
            (action.take_profit - 96.0) / (96.0 - action.stop_loss), 1.5
        )
        functions = {
            tool["function"]["name"]: tool["function"]
            for tool in post.call_args.kwargs["json"]["tools"]
        }
        self.assertEqual(
            ["ETHUSDT"],
            functions["open_long"]["parameters"]["properties"]["symbol"]["enum"],
        )

    def test_excluded_symbol_is_an_invalid_llm_response(self):
        snapshot = market_snapshot(excluded=True)
        market = RollingMarketState(
            decision_delay_minutes=AI500_PROFILE.decision_delay_minutes,
            decision_timeframe=AI500_PROFILE.decision_timeframe,
        )
        market.observe(snapshot, snapshot.market_time)
        provider = OllamaCloudProvider(
            api_base="https://ollama.com/v1", api_key="secret", model="model"
        )
        policy = VergexLlmPolicy(AI500_PROFILE, provider, max_provider_calls=1)
        with patch(
            "alpha_backtest_lab.nofx.llm.requests.post",
            return_value=Response("open_long", {"symbol": "BTCUSDT", "leverage": 2}),
        ):
            actions = policy.decide(
                snapshot, PortfolioAccount().snapshot(snapshot.market_time), market
            )

        self.assertEqual((), actions)
        self.assertEqual(1, policy.stats()["invalid_responses"])


def market_snapshot(*, excluded: bool = False) -> VergexSnapshot:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    bars = tuple(
        Candle(
            symbol="BTCUSDT",
            timeframe="15m",
            timestamp=start + timedelta(minutes=15 * index),
            open=100 + index * 0.5,
            high=101.5 + index * 0.5,
            low=99 + index * 0.5,
            close=101 + index * 0.5,
            volume=100 + index,
            observed_at=start + timedelta(hours=5),
            source_request_id=1,
        )
        for index in range(20)
    )
    market_time = bars[-1].close_time
    symbol = VergexSymbolSnapshot(
        symbol="BTCUSDT",
        current_price=bars[-1].close,
        open_interest_latest=1000,
        open_interest_average=None,
        funding_rate=0.0001,
        timeframes={"15m": TimeframeSnapshot(timeframe="15m", candles=bars)},
        ai500_score=80,
        min_order_notional=5,
        min_order_quantity=0.001,
    )
    return VergexSnapshot(
        request_id=1,
        captured_at=market_time,
        market_time=market_time,
        agent_name="ai500",
        account={"captured_equity": "16"},
        performance={"captured_return": "999"},
        positions=(),
        open_orders=(),
        symbols={"BTCUSDT": symbol},
        excluded_symbols=frozenset({"BTCUSDT"}) if excluded else frozenset(),
        system_prompt_sha256="a" * 64,
        strategy_rule_sha256="b" * 64,
        tools_schema_sha256="c" * 64,
    )


def static_market_snapshot() -> VergexSnapshot:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    observed_at = start + timedelta(days=20)
    closes = (96.0, 100.0, 104.0, 108.0, 104.0, 100.0)

    def series(timeframe: str, minutes: int) -> tuple[Candle, ...]:
        return tuple(
            Candle(
                symbol="ETHUSDT",
                timeframe=timeframe,
                timestamp=start + timedelta(minutes=minutes * index),
                open=closes[index % len(closes)] - 0.2,
                high=closes[index % len(closes)] + 1.0,
                low=closes[index % len(closes)] - 1.0,
                close=closes[index % len(closes)],
                volume=100 + index,
                observed_at=observed_at,
                source_request_id=4,
            )
            for index in range(60)
        )

    fifteen = list(series("15m", 15))
    fifteen[-1] = replace(
        fifteen[-1], open=96.0, high=97.0, low=92.0, close=96.5
    )
    eth = VergexSymbolSnapshot(
        symbol="ETHUSDT",
        current_price=96.0,
        open_interest_latest=1000,
        open_interest_average=None,
        funding_rate=0.0001,
        timeframes={
            "15m": TimeframeSnapshot("15m", tuple(fifteen)),
            "1h": TimeframeSnapshot("1h", series("1h", 60)),
            "4h": TimeframeSnapshot("4h", series("4h", 240)),
        },
        min_order_notional=5,
        min_order_quantity=0.001,
    )
    btc = replace(eth, symbol="BTCUSDT", timeframes={})
    return VergexSnapshot(
        request_id=4,
        captured_at=observed_at,
        market_time=observed_at,
        agent_name="static",
        account={},
        performance={},
        positions=(),
        open_orders=(),
        symbols={"ETHUSDT": eth, "BTCUSDT": btc},
        excluded_symbols=frozenset(),
        system_prompt_sha256="a" * 64,
        strategy_rule_sha256="b" * 64,
        tools_schema_sha256="c" * 64,
    )


if __name__ == "__main__":
    unittest.main()
