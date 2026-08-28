from __future__ import annotations

import unittest
from datetime import UTC, datetime

from alpha_backtest_lab.vergex.candidate_quality import (
    CandidateQualityError,
    build_focus_candidate_report,
)


class VergexCandidateQualityTest(unittest.TestCase):
    def test_ranks_ai500_then_blocks_gap_dependent_hugeincrease(self):
        report = build_focus_candidate_report(
            ai500_development=ai500_development(),
            ai500_forward=ai500_forward(),
            hugeincrease_walkforward=hugeincrease_walkforward(),
            source_reports=source_reports(),
            generated_at=datetime(2026, 8, 28, tzinfo=UTC),
        )

        self.assertEqual(["ai500", "hugeincrease"], report["selection"]["ordered_agents"])
        ai500 = report["active_candidates"]["ai500"]
        self.assertEqual("waiting_for_new_snapshot_data", ai500["status"])
        self.assertTrue(ai500["development"]["trade_quality"]["passed"])
        self.assertEqual(0.98, ai500["development"]["llm_responses"]["validity_rate"])
        self.assertEqual(
            4,
            ai500["development"]["trade_diagnostics"]["positive_quartiles"],
        )
        self.assertTrue(ai500["development"]["robustness_gate"]["passed"])
        hugeincrease = report["active_candidates"]["hugeincrease"]
        self.assertEqual("blocked_by_unverifiable_exits", hugeincrease["status"])
        self.assertEqual(
            0.8,
            hugeincrease["walkforward"]["trade_quality"][
                "unverifiable_exit_ratio"
            ],
        )
        self.assertEqual(
            1.0,
            hugeincrease["frozen_oos"]["trade_quality"][
                "unverifiable_exit_ratio"
            ],
        )
        self.assertEqual(
            [False, False, False, False],
            [
                item["continuity_passed"]
                for item in hugeincrease["walkforward"]["fold_trade_quality"]
            ],
        )
        self.assertFalse(report["selection"]["deployment_allowed"])

    def test_forward_status_changes_after_new_requests(self):
        forward = ai500_forward()
        forward["data"]["requests_seen"] = 2
        forward["data"]["first_market_at"] = "2026-08-29T00:00:00+00:00"
        report = build_focus_candidate_report(
            ai500_development=ai500_development(),
            ai500_forward=forward,
            hugeincrease_walkforward=hugeincrease_walkforward(),
            source_reports=source_reports(),
        )
        self.assertEqual(
            "collecting_independent_forward_evidence",
            report["active_candidates"]["ai500"]["status"],
        )

    def test_rejects_inconsistent_exit_counts(self):
        hugeincrease = hugeincrease_walkforward()
        hugeincrease["aggregate_validation"]["baseline"]["exit_reasons"] = {
            "data_gap_exit": 11
        }
        with self.assertRaisesRegex(CandidateQualityError, "exceeds trade count"):
            build_focus_candidate_report(
                ai500_development=ai500_development(),
                ai500_forward=ai500_forward(),
                hugeincrease_walkforward=hugeincrease,
                source_reports=source_reports(),
            )


def source_reports() -> dict[str, str]:
    return {
        "ai500_development": "ai500-development.json",
        "ai500_forward": "ai500-forward.json",
        "hugeincrease_walkforward": "hugeincrease-walkforward.json",
    }


def ai500_development() -> dict[str, object]:
    trades = [
        {
            "entry_at": f"2026-06-{index + 1:02d}T00:00:00+00:00",
            "exit_reason": "data_gap_exit" if index == 9 else "stop_loss",
            "net_pnl": 1.0,
            "symbol": f"S{index % 3}USDT",
        }
        for index in range(10)
    ]
    return {
        "schema_version": 1,
        "run": {
            "agent": "ai500",
            "model": "deepseek-v4-flash:cloud",
            "window": {"kind": "development_research"},
        },
        "accounts": {
            "llm": {
                "metrics": {
                    "trade_count": 10,
                    "total_return_pct": 2.0,
                    "profit_factor": 1.2,
                    "max_drawdown_pct": 1.0,
                    "stress_2x_cost_return_pct": 1.0,
                },
                "trades": trades,
            }
        },
        "policies": {"llm": {"valid_responses": 98, "invalid_responses": 2}},
    }


def ai500_forward() -> dict[str, object]:
    return {
        "schema_version": 1,
        "run": {
            "agent": "ai500",
            "forward_start": "2026-08-21T14:10:04+00:00",
            "generated_at": "2026-08-28T00:00:00+00:00",
            "real_order_execution": False,
        },
        "data": {
            "requests_seen": 0,
            "first_market_at": None,
            "last_market_at": None,
        },
    }


def hugeincrease_walkforward() -> dict[str, object]:
    return {
        "schema_version": 1,
        "run": {
            "agent": "hugeincrease",
            "database_metadata_sha256": "abc",
        },
        "aggregate_validation": {
            "baseline": {
                "fold_count": 4,
                "trade_count": 10,
                "compounded_return_pct": 10.0,
                "profit_factor": 2.0,
                "worst_fold_drawdown_pct": 1.0,
                "positive_folds": 4,
                "exit_reasons": {
                    "data_gap_exit": 8,
                    "stop_loss": 1,
                    "take_profit": 1,
                },
            }
        },
        "folds": [
            {
                "window": {
                    "fold": index,
                    "validation_start": f"2026-06-{index:02d}T00:00:00+00:00",
                    "validation_end": f"2026-06-{index + 1:02d}T00:00:00+00:00",
                },
                "validation_scenarios": {
                    "baseline": {
                        "trade_count": 10,
                        "data_gap_exits": 8,
                        "total_return_pct": 1.0,
                        "profit_factor": 2.0,
                    }
                },
            }
            for index in range(1, 5)
        ],
        "oos": {
            "scenarios": {
                "baseline": {
                    "trade_count": 2,
                    "data_gap_exits": 2,
                    "total_return_pct": 1.0,
                    "profit_factor": 2.0,
                    "max_drawdown_pct": 0.5,
                    "stress_2x_cost_return_pct": 0.8,
                }
            }
        },
    }


if __name__ == "__main__":
    unittest.main()
