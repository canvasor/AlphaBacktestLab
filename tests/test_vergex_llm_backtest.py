from __future__ import annotations

import contextlib
import io
import unittest
from datetime import UTC, datetime, timedelta

from alpha_backtest_lab.market import Candle
from alpha_backtest_lab.nofx.indicators import BarFeatures
from alpha_backtest_lab.vergex.llm import VERGEX_LLM_STRATEGY_V3
from alpha_backtest_lab.vergex.sampling import STATIC_CANDIDATE_SELECTION_EXPANSION
from alpha_backtest_lab.vergex.gates import (
    evaluate_candidate_gate,
    single_candidate_selection,
)
from alpha_backtest_lab.vergex.sampling import (
    STATIC_CANDIDATE_PROBE_V2_VERSION,
    StaticCandidateDecisionSelector,
    StaticCandidateSample,
    _multi_window_edge,
    _v2_confirmations,
    _v2_range_regime,
    static_candidate_probe_config,
)
from scripts.run_vergex_llm_backtest import (
    TimeStratifiedDecisionSelector,
    _force_research_only_gate,
    _model_identity_gate,
    _prompt_data_gate_for_window,
    _resolve_window,
    _strategy_config,
    _validate_args,
    build_parser,
)
from alpha_backtest_lab.vergex.strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
)


class VergexLlmBacktestTest(unittest.TestCase):
    def test_default_output_budget_avoids_observed_static_truncation(self):
        args = build_parser().parse_args(
            ["--agent", "static", "--walkforward-report", "static.json"]
        )

        self.assertEqual(4096, args.max_output_tokens)

    def test_full_history_window_is_explicitly_research_only(self):
        frozen = {
            "split": {
                "development_start": "2026-05-01T00:00:00+00:00",
                "development_end": "2026-06-30T04:00:00+00:00",
                "oos_start": "2026-07-01T00:00:00+00:00",
                "oos_end": "2026-08-01T00:00:00+00:00",
            }
        }

        research = _resolve_window(frozen, research_full_history=True)
        development = _resolve_window(
            frozen,
            research_full_history=False,
            research_development_only=True,
        )
        oos = _resolve_window(frozen, research_full_history=False)
        gate = _force_research_only_gate(
            {"passed": True, "checks": {"positive_return": True}}
        )

        self.assertEqual("full_history_research", research["kind"])
        self.assertEqual(frozen["split"]["development_start"], research["start"])
        self.assertFalse(research["deployment_eligible"])
        self.assertEqual("development_research", development["kind"])
        self.assertEqual(frozen["split"]["development_end"], development["end"])
        self.assertFalse(development["deployment_eligible"])
        self.assertEqual("frozen_oos", oos["kind"])
        self.assertFalse(gate["passed"])
        self.assertFalse(gate["checks"]["frozen_oos_window"])
        self.assertTrue(gate["diagnostic_checks_without_window_passed"])

    def test_development_research_requires_embargo_boundary(self):
        with self.assertRaisesRegex(SystemExit, "no development_end"):
            _resolve_window(
                {
                    "split": {
                        "development_start": "2026-05-01T00:00:00+00:00",
                        "oos_start": "2026-07-01T00:00:00+00:00",
                        "oos_end": "2026-08-01T00:00:00+00:00",
                    }
                },
                research_full_history=False,
                research_development_only=True,
            )

    def test_research_windows_are_mutually_exclusive(self):
        parser = build_parser()
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(
                    [
                        "--agent",
                        "ai500",
                        "--walkforward-report",
                        "frozen.json",
                        "--research-full-history",
                        "--research-development-only",
                    ]
                )

    def test_stratified_research_requires_development_window(self):
        args = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-stratified",
            ]
        )

        with self.assertRaisesRegex(SystemExit, "requires"):
            _validate_args(args)

    def test_static_candidate_research_is_isolated_and_development_only(self):
        non_static = build_parser().parse_args(
            [
                "--agent",
                "ai500",
                "--walkforward-report",
                "ai500.json",
                "--research-development-only",
                "--research-static-candidates",
            ]
        )
        without_development = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-static-candidates",
            ]
        )
        v2_non_static = build_parser().parse_args(
            [
                "--agent",
                "highoi",
                "--walkforward-report",
                "highoi.json",
                "--research-development-only",
                "--research-static-candidates-v2",
            ]
        )

        with self.assertRaisesRegex(SystemExit, "agent static"):
            _validate_args(non_static)
        with self.assertRaisesRegex(SystemExit, "agent static"):
            _validate_args(v2_non_static)
        with self.assertRaisesRegex(SystemExit, "development-only"):
            _validate_args(without_development)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(
                    [
                        "--agent",
                        "static",
                        "--walkforward-report",
                        "static.json",
                        "--research-stratified",
                        "--research-static-candidates",
                    ]
                )
            with self.assertRaises(SystemExit):
                build_parser().parse_args(
                    [
                        "--agent",
                        "static",
                        "--walkforward-report",
                        "static.json",
                        "--research-static-candidates",
                        "--research-static-candidates-v2",
                    ]
                )

        focused = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-development-only",
                "--research-static-candidates-v2",
                "--llm-strategy-version",
                VERGEX_LLM_STRATEGY_V3,
            ]
        )
        _validate_args(focused)
        focused.research_model_comparison = True
        _validate_args(focused)
        missing_focus = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-development-only",
                "--llm-strategy-version",
                VERGEX_LLM_STRATEGY_V3,
            ]
        )
        with self.assertRaisesRegex(SystemExit, "candidate v2"):
            _validate_args(missing_focus)
        missing_focus.research_model_comparison = True
        with self.assertRaisesRegex(SystemExit, "model comparison requires"):
            _validate_args(missing_focus)

        expansion = build_parser().parse_args(
            [
                "--agent",
                "static",
                "--walkforward-report",
                "static.json",
                "--research-development-only",
                "--research-static-candidates-v2-expansion",
                "--llm-strategy-version",
                VERGEX_LLM_STRATEGY_V3,
                "--max-decisions",
                "50",
            ]
        )
        _validate_args(expansion)
        expansion.llm_strategy_version = "vergex-llm-strategy-v1"
        with self.assertRaisesRegex(SystemExit, "requires LLM strategy v3"):
            _validate_args(expansion)

    def test_static_candidate_probe_relaxes_only_diagnostic_entry_evidence(self):
        frozen = StaticRangeStrategyConfig(
            range_edge_fraction=0.2,
            rsi_low=30,
            rsi_high=70,
            wick_body_ratio=2.5,
            minimum_confirmations=2,
            require_atr_contraction=True,
        )

        probe = static_candidate_probe_config(frozen)

        self.assertEqual(0.25, probe.range_edge_fraction)
        self.assertEqual(2.0, probe.wick_body_ratio)
        self.assertEqual(30, probe.rsi_low)
        self.assertEqual(70, probe.rsi_high)
        self.assertEqual(2, probe.minimum_confirmations)
        self.assertTrue(probe.require_atr_contraction)
        self.assertEqual(2, frozen.minimum_confirmations)
        self.assertTrue(frozen.require_atr_contraction)

        v2 = static_candidate_probe_config(
            frozen, probe_version=STATIC_CANDIDATE_PROBE_V2_VERSION
        )
        self.assertEqual(0.25, v2.range_edge_fraction)
        self.assertEqual(35, v2.rsi_low)
        self.assertEqual(65, v2.rsi_high)
        self.assertEqual(2, v2.minimum_confirmations)
        self.assertFalse(v2.require_atr_contraction)

    def test_static_candidate_selector_is_bounded_and_uses_stratum_midpoints(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)
        candidates = (
            StaticCandidateSample(-1, 1, start + timedelta(minutes=1), "ETHUSDT", "long"),
            StaticCandidateSample(-1, 2, start + timedelta(minutes=4), "SOLUSDT", "short"),
            StaticCandidateSample(-1, 3, start + timedelta(minutes=14), "BNBUSDT", "long"),
            StaticCandidateSample(-1, 4, start + timedelta(minutes=19), "ZECUSDT", "short"),
        )
        selector = StaticCandidateDecisionSelector.from_candidates(
            candidates,
            start=start.isoformat(),
            end=(start + timedelta(minutes=20)).isoformat(),
            sample_count=2,
        )

        self.assertEqual([2, 3], [sample.request_id for sample in selector.samples])
        self.assertTrue(selector(start + timedelta(minutes=4)))
        focus = selector.focus_at(start + timedelta(minutes=4))
        self.assertIsNotNone(focus)
        self.assertEqual(2, focus.request_id)
        self.assertEqual("SOLUSDT", focus.symbol)
        self.assertEqual("static-range-candidate-probe-v1", focus.source_version)
        self.assertFalse(selector(start + timedelta(minutes=4)))
        self.assertIsNone(selector.focus_at(start + timedelta(minutes=1)))
        self.assertTrue(selector(start + timedelta(minutes=14)))
        report = selector.report()
        self.assertEqual(2, report["selected_decisions"])
        self.assertEqual(0, report["empty_strata"])
        self.assertEqual(2, report["matched_decisions"])
        self.assertEqual("static_candidate_stratified_development", report["mode"])
        self.assertNotIn("rsi_low", report["probe_parameters"])
        self.assertIn(
            "captured_institution_netflow",
            report["probe_parameters"]["evidence_sources"],
        )

        v2_selector = StaticCandidateDecisionSelector.from_candidates(
            candidates,
            start=start.isoformat(),
            end=(start + timedelta(minutes=20)).isoformat(),
            sample_count=2,
            probe_version=STATIC_CANDIDATE_PROBE_V2_VERSION,
        )
        v2_report = v2_selector.report()
        self.assertEqual(
            "static_candidate_v2_stratified_development", v2_report["mode"]
        )

        self.assertEqual(
            [12, 24, 48],
            v2_report["probe_parameters"]["range_edge_lookbacks_hours"],
        )

        weak_midpoint = StaticCandidateSample(
            -1,
            5,
            start + timedelta(minutes=5),
            "ETHUSDT",
            "long",
            ("aligned_edge_2of3", "ema_range_regime_1h_4h", "rsi_turn", "macd_improving"),
            0.05,
        )
        strong_edge = StaticCandidateSample(
            -1,
            6,
            start + timedelta(minutes=1),
            "SOLUSDT",
            "long",
            (
                "aligned_edge_3of3",
                "ema_range_regime_1h_4h",
                "candle_reversal",
                "rsi_turn",
                "macd_improving",
            ),
            0.1,
        )
        quality_selector = StaticCandidateDecisionSelector.from_candidates(
            (weak_midpoint, strong_edge),
            start=start.isoformat(),
            end=(start + timedelta(minutes=10)).isoformat(),
            sample_count=1,
            probe_version=STATIC_CANDIDATE_PROBE_V2_VERSION,
        )
        self.assertEqual([6], [sample.request_id for sample in quality_selector.samples])
        self.assertEqual(
            "strongest_candidate_per_stratum_then_midpoint_tiebreak",
            quality_selector.report()["selection"],
        )

    def test_static_candidate_expansion_uses_candidate_order_quantiles(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)
        candidates = tuple(
            StaticCandidateSample(
                -1,
                index + 1,
                start + timedelta(minutes=index),
                "ETHUSDT",
                "long",
            )
            for index in range(6)
        )
        selector = StaticCandidateDecisionSelector.from_candidates(
            candidates,
            start=start.isoformat(),
            end=(start + timedelta(minutes=10)).isoformat(),
            sample_count=4,
            probe_version=STATIC_CANDIDATE_PROBE_V2_VERSION,
            selection_mode=STATIC_CANDIDATE_SELECTION_EXPANSION,
        )

        self.assertEqual([1, 3, 4, 6], [sample.request_id for sample in selector.samples])
        self.assertEqual([0, 1, 2, 3], [sample.stratum for sample in selector.samples])
        report = selector.report()
        self.assertEqual(4, report["selected_decisions"])
        self.assertEqual(0, report["empty_strata"])
        self.assertEqual(
            "static_candidate_v2_quantile_expansion_development", report["mode"]
        )
        self.assertEqual("candidate_order_quantile_midpoints", report["selection"])
        with self.assertRaisesRegex(ValueError, "requires probe v2"):
            StaticCandidateDecisionSelector.from_candidates(
                candidates,
                start=start.isoformat(),
                end=(start + timedelta(minutes=10)).isoformat(),
                sample_count=4,
                selection_mode=STATIC_CANDIDATE_SELECTION_EXPANSION,
            )

    def test_static_candidate_v2_requires_aligned_edges_without_range_break(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)
        hourly = tuple(
            Candle(
                symbol="SOLUSDT",
                timeframe="1h",
                timestamp=start + timedelta(hours=index),
                open=50,
                high=100,
                low=0,
                close=50,
                volume=1,
                observed_at=start + timedelta(hours=index + 1),
                source_request_id=index,
            )
            for index in range(48)
        )

        long_edge = _multi_window_edge(hourly, 10, 0.25)
        short_edge = _multi_window_edge(hourly, 90, 0.25)
        self.assertIsNotNone(long_edge)
        self.assertIsNotNone(short_edge)
        self.assertEqual(("long", 3), (long_edge[0], long_edge[2]))
        self.assertEqual(("short", 3), (short_edge[0], short_edge[2]))
        self.assertAlmostEqual(0.15, long_edge[1])
        self.assertAlmostEqual(0.15, short_edge[1])
        self.assertIsNone(_multi_window_edge(hourly, 101, 0.25))
        self.assertIsNone(_multi_window_edge(hourly, 50, 0.25))

    def test_static_candidate_v2_checks_both_ema_regimes_and_confirmations(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)

        def features(
            *,
            open_: float = 100,
            high: float = 101,
            low: float = 99,
            close: float = 100,
            ema20: float = 100,
            ema20_previous: float = 99.95,
            ema50: float = 100.2,
            macd: float = -0.5,
            rsi: float = 30,
        ) -> BarFeatures:
            candle = Candle(
                symbol="SOLUSDT",
                timeframe="15m",
                timestamp=start,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=1,
                observed_at=start + timedelta(minutes=15),
                source_request_id=1,
            )
            return BarFeatures(
                candle=candle,
                ema20=ema20,
                ema20_previous=ema20_previous,
                ema50=ema50,
                macd=macd,
                rsi14=rsi,
                atr14=1,
                volume_sma20=1,
            )

        config = StaticRangeStrategyConfig(
            maximum_ema_gap_pct=0.5,
            maximum_ema_slope_pct=0.12,
            rsi_low=35,
            wick_body_ratio=2,
        )
        self.assertTrue(_v2_range_regime(100, features(), features(), config))
        self.assertFalse(
            _v2_range_regime(100, features(ema50=101), features(), config)
        )
        previous = features(open_=101, close=100, macd=-1, rsi=30)
        current = features(
            open_=100,
            high=101,
            low=96,
            close=101,
            macd=-0.5,
            rsi=32,
        )
        confirmations = _v2_confirmations(
            {"institution_netflow": {"1h": 10}},
            previous,
            current,
            "long",
            config,
        )
        self.assertEqual(
            ("candle_reversal", "rsi_turn", "macd_improving", "positive_netflow"),
            confirmations,
        )

    def test_time_stratified_selector_uses_midpoints_without_future_selection(self):
        start = datetime(2026, 5, 1, tzinfo=UTC)
        selector = TimeStratifiedDecisionSelector.from_window(
            start.isoformat(), (start + timedelta(minutes=40)).isoformat(), 4
        )
        selected = [
            at
            for minute in range(41)
            if selector(at := start + timedelta(minutes=minute))
        ]

        self.assertEqual(
            [5, 15, 25, 35],
            [int((at - start).total_seconds() / 60) for at in selected],
        )
        report = selector.report()
        self.assertEqual(4, report["selected_decisions"])
        self.assertEqual(0, report["missed_anchors"])
        self.assertEqual("time_stratified_development", report["mode"])

    def test_strategy_config_is_explicit_for_each_supported_agent(self):
        self.assertIsInstance(_strategy_config("ai500", {}), Ai500StrategyConfig)
        self.assertIsInstance(_strategy_config("Nexus", {}), NexusStrategyConfig)
        self.assertIsInstance(
            _strategy_config("hugeincrease", {}), HugeIncreaseStrategyConfig
        )
        self.assertIsInstance(_strategy_config("highoi", {}), HighOiStrategyConfig)
        self.assertIsInstance(_strategy_config("static", {}), StaticRangeStrategyConfig)
        with self.assertRaisesRegex(ValueError, "unsupported Vergex LLM agent"):
            _strategy_config("unsupported", {})

    def test_research_data_gate_uses_observed_window(self):
        frozen = {"passed": True, "checks": {"requests_present": True}}
        data = {
            "versions": {
                "selected": {"requests_seen": 100, "requests_accepted": 97},
                "ignored": {"requests_seen": 100, "requests_accepted": 100},
            }
        }

        research = _prompt_data_gate_for_window(
            data,
            frozen_versions=("selected",),
            frozen_gate=frozen,
            deployment_eligible=False,
        )
        oos = _prompt_data_gate_for_window(
            data,
            frozen_versions=("selected",),
            frozen_gate=frozen,
            deployment_eligible=True,
        )

        self.assertFalse(research["passed"])
        self.assertEqual(0.97, research["parse_ratio"])
        self.assertIs(frozen, oos)

    def test_llm_runner_has_no_compare_mode(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(
                    [
                        "--agent",
                        "ai500",
                        "--walkforward-report",
                        "frozen.json",
                        "--mode",
                        "compare",
                    ]
                )

    def test_model_gate_allows_only_deepseek_v4_flash_family(self):
        self.assertTrue(_model_identity_gate("deepseek-v4-flash:cloud")["passed"])
        self.assertTrue(_model_identity_gate("deepseek-v4-flash")["passed"])
        self.assertFalse(_model_identity_gate("glm-5.3-flash:cloud")["passed"])
        self.assertFalse(_model_identity_gate("claude-opus-4.6")["passed"])

    def test_selection_counts_missing_llm_responses_as_invalid(self):
        accounts = {
            "llm": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": None,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                }
            }
        }
        policies = {
            "llm": {
                "decision_requests": 100,
                "valid_responses": 97,
                "invalid_responses": 1,
            }
        }

        gate = evaluate_candidate_gate(
            candidate="llm",
            account=accounts["llm"],
            policy=policies["llm"],
            prompt_data_gate={"passed": False},
        )
        selection = single_candidate_selection("llm", gate)

        self.assertFalse(selection["gate"]["checks"]["llm_validity"])
        self.assertFalse(selection["gate"]["checks"]["prompt_market_data"])
        self.assertFalse(selection["deployment_allowed"])

    def test_llm_validity_excludes_explicit_no_call_warmup(self):
        metrics = {
            "trade_count": 30,
            "total_return_pct": 1,
            "profit_factor": 1.2,
            "net_pnl": 100,
            "max_drawdown_pct": 1,
            "stress_2x_cost_return_pct": 0.5,
        }
        gate = evaluate_candidate_gate(
            candidate="llm",
            account={"metrics": metrics},
            policy={
                "decision_requests": 450,
                "warmup_skips": 350,
                "provider_eligible_decisions": 100,
                "valid_responses": 98,
            },
            prompt_data_gate=prompt_data_gate(),
        )

        self.assertTrue(gate["checks"]["llm_validity"])

    def test_positive_no_loss_sample_passes_pf_but_not_trade_gate(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 1,
                    "total_return_pct": 1,
                    "profit_factor": None,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )

        self.assertTrue(gate["checks"]["profit_factor"])
        self.assertFalse(gate["checks"]["minimum_trades"])
        self.assertFalse(gate["passed"])

    def test_prompt_market_data_gate_is_fail_closed_by_default(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }

        blocked_gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate={"passed": False},
        )
        allowed_gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
        )
        blocked = single_candidate_selection("code", blocked_gate)
        allowed = single_candidate_selection("code", allowed_gate)

        self.assertFalse(blocked["deployment_allowed"])
        self.assertFalse(blocked["gate"]["checks"]["prompt_market_data"])
        self.assertTrue(allowed["deployment_allowed"])
        self.assertFalse(allowed["market_data_policy"]["external_audit_required"])

    def test_external_market_is_diagnostic_and_does_not_backfill(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "ETHUSDT"}],
            }
        }

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=external_audit(),
        )

        self.assertTrue(gate["passed"])
        self.assertFalse(gate["market_data"]["external_backfill"])
        self.assertEqual(
            ["ETHUSDT"], gate["external_market_diagnostic"]["missing_symbols"]
        )

    def test_partial_report_allows_an_account_using_only_verified_symbols(self):
        accounts = {
            "code": {
                "metrics": {
                    "trade_count": 30,
                    "total_return_pct": 1,
                    "profit_factor": 1.2,
                    "net_pnl": 100,
                    "max_drawdown_pct": 1,
                    "stress_2x_cost_return_pct": 0.5,
                },
                "trades": [{"symbol": "BTCUSDT"}],
            }
        }
        report = external_audit()
        report["gate"] = {"passed": False, "integrity_passed": True}

        gate = evaluate_candidate_gate(
            candidate="code",
            account=accounts["code"],
            policy={},
            prompt_data_gate=prompt_data_gate(),
            external_audit=report,
        )

        self.assertTrue(gate["passed"])
        self.assertFalse(
            gate["external_market_diagnostic"]["report_all_symbols_passed"]
        )


def external_audit() -> dict[str, object]:
    return {
        "gate": {"passed": True},
        "audit": {
            "by_symbol": {"BTCUSDT": {"gate": {"passed": True}}},
        },
    }


def prompt_data_gate() -> dict[str, object]:
    return {
        "passed": True,
        "checks": {"requests_present": True, "parse_ratio": True},
        "parse_ratio": 1.0,
    }


if __name__ == "__main__":
    unittest.main()
