from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.capture import CapturedRequestSource


SCHEMA = """
CREATE TABLE proxy_llm_requests (
    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL, agent_id TEXT NOT NULL,
    platform_name TEXT NOT NULL, agent_name TEXT NOT NULL, decision_id TEXT NOT NULL,
    requested_model TEXT NOT NULL, upstream_model TEXT, prompt_agent_name TEXT,
    mode TEXT NOT NULL, endpoint TEXT NOT NULL, market_timestamp TEXT,
    symbols_json TEXT NOT NULL, snapshot_json TEXT NOT NULL, system_prompt TEXT,
    user_prompt TEXT, prompt_hash TEXT NOT NULL, raw_request_json TEXT NOT NULL,
    raw_response_json TEXT, response_kind TEXT, latency_ms INTEGER, error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_proxy_llm_agent_time
ON proxy_llm_requests(platform_name, agent_name, created_at);
"""


def insert_request(
    connection: sqlite3.Connection,
    request_id: int,
    created_at: str,
    *,
    system_prompt: str = "system",
) -> None:
    connection.execute(
        """
        INSERT INTO proxy_llm_requests(
            id,request_id,agent_id,platform_name,agent_name,decision_id,requested_model,
            mode,endpoint,symbols_json,snapshot_json,system_prompt,user_prompt,prompt_hash,
            raw_request_json,raw_response_json,created_at
        ) VALUES(?,?,?,'Vergex','ai500',?,'model','capture','/endpoint','[]','{}',
                 ?,'prompt',?,'{}','{}',?)
        """,
        (
            request_id,
            str(request_id),
            "agent",
            str(request_id),
            system_prompt,
            str(request_id),
            created_at,
        ),
    )


class CapturedRequestSourceTest(unittest.TestCase):
    def test_keyset_and_daily_sampling_do_not_load_every_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript(SCHEMA)
            insert_request(connection, 1, "2026-01-01T00:00:00+00:00")
            insert_request(connection, 2, "2026-01-01T01:00:00+00:00")
            insert_request(connection, 3, "2026-01-02T00:00:00+00:00")
            connection.commit()
            connection.close()

            source = CapturedRequestSource(
                path, platform_name="Vergex", agent_name="ai500", batch_size=1
            )
            self.assertEqual([1, 2, 3], [item.id for item in source.iter_requests()])
            self.assertEqual(
                [2, 3],
                [
                    item.id
                    for item in source.iter_requests(
                        after=("2026-01-01T00:00:00+00:00", 1)
                    )
                ],
            )
            self.assertEqual([1, 3], [item.id for item in source.iter_daily_samples()])
            self.assertEqual(3, source.coverage()["request_count"])
            self.assertEqual(
                {
                    "request_count": 2,
                    "first_request_id": 2,
                    "last_request_id": 3,
                    "first_created_at": "2026-01-01T01:00:00+00:00",
                    "last_created_at": "2026-01-02T00:00:00+00:00",
                },
                source.range_coverage(start="2026-01-01T01:00:00+00:00"),
            )
            self.assertEqual(path.stat().st_size, source.database_identity()["size_bytes"])

            versions = list(source.iter_request_versions())
            self.assertEqual([1, 2, 3], [item.id for item in versions])
            self.assertEqual(64, len(versions[0].system_prompt_sha256))

    def test_body_batch_hard_limit_is_enforced(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 8"):
            CapturedRequestSource(
                "missing.sqlite", platform_name="Vergex", agent_name="ai500", batch_size=9
            )


if __name__ == "__main__":
    unittest.main()
