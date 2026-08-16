from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.vergex.audit import audit_vergex_agents, build_capture_manifest, write_json_artifact
from tests.test_capture_source import SCHEMA, insert_request


class VergexAuditTest(unittest.TestCase):
    def test_daily_audit_versions_tools_without_storing_prompt_bodies(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript(SCHEMA)
            insert_request(connection, 1, "2026-01-01T00:00:00+00:00")
            insert_request(connection, 2, "2026-01-01T01:00:00+00:00")
            insert_request(connection, 3, "2026-01-02T00:00:00+00:00")
            tools = [{"type": "function", "function": {"name": "watch", "parameters": {}}}]
            body = json.dumps({"messages": [], "tools": tools})
            connection.execute("UPDATE proxy_llm_requests SET raw_request_json = ?", (body,))
            connection.commit()
            connection.close()

            report = audit_vergex_agents(path, agents=["ai500"], batch_size=1, git_commit="abc")

            agent = report["agents"]["ai500"]
            self.assertEqual(2, agent["sample_count"])
            self.assertEqual({"tools": 2}, agent["protocols"])
            self.assertTrue(all("user_prompt" not in sample for sample in agent["samples"]))
            manifest = build_capture_manifest(report)
            self.assertEqual([1, 3], manifest["agents"]["ai500"]["sample_request_ids"])
            self.assertEqual(64, len(manifest["manifest_sha256"]))

            full_report = audit_vergex_agents(
                path, agents=["ai500"], batch_size=1, sampling="all"
            )
            self.assertEqual(3, full_report["agents"]["ai500"]["sample_count"])

    def test_manifest_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "manifest.json"
            write_json_artifact(destination, {"ok": True}, refuse_overwrite=True)
            with self.assertRaises(FileExistsError):
                write_json_artifact(destination, {"ok": False}, refuse_overwrite=True)


if __name__ == "__main__":
    unittest.main()
