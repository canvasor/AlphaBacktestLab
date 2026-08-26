from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.analyze_vergex_watch_reasons import analyze_watch_reasons


class VergexWatchAnalysisTest(unittest.TestCase):
    def test_classifies_candidate_section_and_validates_cached_action(self):
        report = sample_report()
        report["run"]["decision_sampling"]["mode"] = (
            "static_candidate_v2_stratified_development"
        )
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.sqlite"
            create_cache(
                cache_path,
                [
                    cached_response(
                        "watch",
                        "ETHUSDT",
                        "**ETHUSDT**: Near midpoint, not at the range edge. Watch.",
                    )
                ],
            )

            result = analyze_watch_reasons(report, cache_path)

        self.assertEqual(0, result["analysis"]["llm_calls"])
        self.assertEqual(
            "static_candidate_v2_stratified_development",
            result["analysis"]["sampling_mode"],
        )
        self.assertEqual(1, result["summary"]["watch_decisions"])
        self.assertEqual(
            {"edge_mismatch": 1}, result["summary"]["watch_primary_reasons"]
        )
        self.assertEqual("edge_mismatch", result["records"][0]["primary_reason"])
        self.assertTrue(result["records"][0]["candidate_symbol_matched"])

    def test_rejects_cache_and_report_count_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.sqlite"
            create_cache(cache_path, [])

            with self.assertRaisesRegex(ValueError, "counts must match"):
                analyze_watch_reasons(sample_report(), cache_path)

    def test_open_action_is_not_counted_as_watch_reason(self):
        report = sample_report()
        report["policies"]["llm"]["decision_samples"][0]["actions"] = [
            "open_long"
        ]
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.sqlite"
            create_cache(
                cache_path,
                [cached_response("open_long", "ETHUSDT", "valid setup")],
            )

            result = analyze_watch_reasons(report, cache_path)

        self.assertEqual(0, result["summary"]["watch_decisions"])
        self.assertEqual({}, result["summary"]["watch_primary_reasons"])
        self.assertEqual("opened_position", result["records"][0]["primary_reason"])


def sample_report() -> dict:
    return {
        "run": {
            "window": {
                "kind": "development_research",
                "deployment_eligible": False,
            },
            "decision_sampling": {
                "mode": "static_candidate_stratified_development",
                "selected": [
                    {
                        "request_id": 7,
                        "market_time": "2026-01-01T00:00:00+00:00",
                        "symbol": "ETHUSDT",
                        "side": "long",
                    }
                ],
            },
        },
        "policies": {
            "llm": {
                "decision_samples": [
                    {
                        "request_id": 7,
                        "market_time": "2026-01-01T00:00:00+00:00",
                        "actions": ["watch"],
                    }
                ]
            }
        },
    }


def cached_response(action: str, symbol: str, content: str) -> str:
    return json.dumps(
        {
            "choices": [
                {
                    "message": {
                        "content": content,
                        "tool_calls": [
                            {
                                "function": {
                                    "name": action,
                                    "arguments": {"symbol": symbol},
                                }
                            }
                        ],
                    }
                }
            ]
        }
    )


def create_cache(path: Path, contents: list[str]) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE llm_replay_cache (
                cache_key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO llm_replay_cache VALUES (?, ?, '{}', ?)",
            [
                (str(index), content, f"2026-01-01T00:00:{index:02d}+00:00")
                for index, content in enumerate(contents)
            ],
        )
        connection.commit()
    finally:
        connection.close()
