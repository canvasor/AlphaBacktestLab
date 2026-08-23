from __future__ import annotations

import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.vergex.strategy import (
    Ai500StrategyConfig,
    HighOiStrategyConfig,
    HugeIncreaseStrategyConfig,
    NexusStrategyConfig,
    StaticRangeStrategyConfig,
)
from alpha_backtest_lab.vergex.walkforward import (
    ablation_configs,
    build_walkforward_split,
    execution_scenarios,
    strategy_candidates,
)
from alpha_backtest_lab.vergex.profiles import get_agent_profile


class VergexWalkForwardTest(unittest.TestCase):
    def test_static_profile_uses_captured_range_timeframes(self):
        profile = get_agent_profile("static")

        self.assertEqual("15m", profile.decision_timeframe)
        self.assertEqual(("15m", "1h", "4h"), profile.required_timeframes)
        self.assertFalse(profile.long_only)

    def test_windows_apply_embargo_and_leave_final_oos(self):
        split = build_walkforward_split(
            datetime(2026, 5, 23, tzinfo=UTC),
            datetime(2026, 8, 4, tzinfo=UTC),
            train_days=21,
            validation_days=8,
            folds=4,
            oos_days=8,
            embargo_hours=80,
        )

        self.assertEqual(4, len(split.windows))
        for window in split.windows:
            self.assertEqual(80 * 3600, (window.validation_start - window.train_end).total_seconds())
            self.assertLessEqual(window.train_start, window.train_end)
            self.assertLessEqual(window.validation_end, split.development_end)
        self.assertEqual(80 * 3600, (split.oos_start - split.development_end).total_seconds())

    def test_candidate_ablation_and_stress_grids_are_explicit(self):
        ai = strategy_candidates("ai500")
        nexus = strategy_candidates("Nexus")
        hugeincrease = strategy_candidates("hugeincrease")
        highoi = strategy_candidates("highoi")
        static = strategy_candidates("static")

        self.assertEqual(3, len(ai))
        self.assertEqual(3, len(nexus))
        self.assertEqual(3, len(hugeincrease))
        self.assertEqual(3, len(highoi))
        self.assertEqual(3, len(static))
        self.assertIsInstance(ai["balanced"], Ai500StrategyConfig)
        self.assertIsInstance(nexus["atr_1_0"], NexusStrategyConfig)
        self.assertIsInstance(hugeincrease["balanced"], HugeIncreaseStrategyConfig)
        self.assertIsInstance(highoi["balanced"], HighOiStrategyConfig)
        self.assertIsInstance(static["balanced"], StaticRangeStrategyConfig)
        self.assertFalse(ablation_configs(ai["balanced"])["without_rsi"].use_rsi)
        self.assertFalse(
            ablation_configs(nexus["atr_1_0"])["without_ema_slope"].require_ema_rising
        )
        self.assertFalse(
            ablation_configs(hugeincrease["balanced"])["without_trend"].use_trend
        )
        self.assertFalse(
            ablation_configs(highoi["balanced"])["without_signal_flow"].use_signal_flow
        )
        self.assertFalse(
            ablation_configs(static["balanced"])["without_range_regime"].require_range_regime
        )
        self.assertEqual(2, execution_scenarios()["cost_2x_delay_2"].execution_delay_bars)


if __name__ == "__main__":
    unittest.main()
