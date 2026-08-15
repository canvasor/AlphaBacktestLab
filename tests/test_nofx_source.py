from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.nofx.source import NofxRequestSource


class NofxRequestSourceTest(unittest.TestCase):
    def test_keyset_pagination_does_not_skip_equal_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript(
                """
                CREATE TABLE proxy_llm_requests (
                    id INTEGER PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    prompt_hash TEXT NOT NULL,
                    user_prompt TEXT,
                    system_prompt TEXT,
                    raw_response_json TEXT,
                    platform_name TEXT NOT NULL,
                    agent_name TEXT NOT NULL
                );
                CREATE INDEX idx_proxy_llm_agent_time
                    ON proxy_llm_requests(platform_name, agent_name, created_at);
                """
            )
            for request_id in range(1, 4):
                connection.execute(
                    """
                    INSERT INTO proxy_llm_requests(
                        id, created_at, request_id, prompt_hash, user_prompt,
                        platform_name, agent_name
                    ) VALUES (?, ?, ?, ?, ?, 'Nofx', 'Kronos')
                    """,
                    (request_id, "2026-01-01T00:00:00+00:00", str(request_id), str(request_id), "prompt"),
                )
            connection.commit()
            connection.close()

            source = NofxRequestSource(path, batch_size=1)
            requests = list(source.iter_requests())

            self.assertEqual([1, 2, 3], [request.id for request in requests])
            self.assertEqual("2026-01-01T00:00:00+00:00", source.timestamp_at_fraction(0.7))
            connection = sqlite3.connect(path)
            connection.execute(
                """
                INSERT INTO proxy_llm_requests(
                    id, created_at, request_id, prompt_hash, user_prompt,
                    platform_name, agent_name
                ) VALUES (4, '2026-01-02T00:00:00+00:00', '4', '4', 'prompt', 'Nofx', 'Kronos')
                """
            )
            connection.commit()
            connection.close()

            self.assertEqual(2, source.count_request_utc_days())
            self.assertEqual(
                1,
                source.count_request_utc_days(start="2026-01-02T00:00:00+00:00"),
            )
            self.assertEqual(
                1,
                source.count_request_utc_days(end="2026-01-02T00:00:00+00:00"),
            )


if __name__ == "__main__":
    unittest.main()
