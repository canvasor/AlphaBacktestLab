from __future__ import annotations

import importlib.util
import json
import sqlite3
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path

from alpha_backtest_lab.proxy.store import ProxyStore


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "export_vergex_agents.py"
SPEC = importlib.util.spec_from_file_location("export_vergex_agents", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
EXPORTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EXPORTER)


class ExportVergexAgentsTests(unittest.TestCase):
    def test_exports_only_ai500_and_hugeincrease_with_all_related_tables(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.sqlite"
            output = root / "selected.sqlite"
            progress = root / "progress.json"
            self._build_source(source)

            manifest = EXPORTER.export_database(
                source=source,
                output=output,
                progress_path=progress,
                body_batch_size=2,
                key_batch_size=2,
                min_free_bytes=0,
            )

            self.assertTrue(output.is_file())
            self.assertFalse(Path(str(output) + ".partial").exists())
            self.assertEqual(manifest["status"], "complete")
            self.assertEqual(manifest["validation"]["quick_check"], "ok")
            self.assertEqual(json.loads(progress.read_text())["status"], "complete")

            conn = sqlite3.connect(output)
            try:
                agents = conn.execute(
                    "SELECT platform_name, agent_name FROM agents ORDER BY agent_name"
                ).fetchall()
                self.assertEqual(
                    agents,
                    [("Vergex", "ai500"), ("Vergex", "hugeincrease")],
                )
                for table in (
                    "decisions",
                    "prompts",
                    "prompts_fts",
                    "proxy_llm_requests",
                    "proxy_http_requests",
                ):
                    self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 2)
                self.assertEqual(
                    conn.execute(
                        "SELECT agent_name FROM proxy_llm_requests ORDER BY id"
                    ).fetchall(),
                    [("ai500",), ("hugeincrease",)],
                )
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
            finally:
                conn.close()

            source_conn = sqlite3.connect(source)
            try:
                self.assertEqual(
                    source_conn.execute("SELECT COUNT(*) FROM proxy_llm_requests").fetchone()[0],
                    3,
                )
            finally:
                source_conn.close()

    def test_inspect_reports_selected_agent_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source.sqlite"
            self._build_source(source)

            result = EXPORTER.inspect_source(source)

            self.assertEqual(result["platform_name"], "Vergex")
            self.assertEqual(
                [row["agent_name"] for row in result["agents"]],
                ["ai500", "hugeincrease"],
            )
            self.assertEqual(result["proxy_llm_coverage"]["ai500"]["row_count"], 1)
            self.assertEqual(
                result["proxy_llm_coverage"]["hugeincrease"]["row_count"], 1
            )

    def test_detached_job_completes_and_reports_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.sqlite"
            output = root / "selected.sqlite"
            job_dir = root / "jobs"
            self._build_source(source)
            args = Namespace(
                name="test-export",
                source=str(source),
                output=str(output),
                batch_size=2,
                key_batch_size=2,
                min_free_gib=0.0,
                job_dir=str(job_dir),
            )

            self.assertEqual(EXPORTER.start_job(args), 0)
            deadline = time.monotonic() + 10
            progress_path = EXPORTER.job_paths("test-export", job_dir)["progress"]
            while time.monotonic() < deadline:
                progress = EXPORTER.read_json(progress_path)
                if progress and progress.get("status") == "complete":
                    break
                time.sleep(0.05)
            else:
                self.fail("detached export did not complete")

            self.assertEqual(EXPORTER.show_status("test-export", job_dir), 0)
            self.assertTrue(output.is_file())

    @staticmethod
    def _build_source(path: Path) -> None:
        store = ProxyStore(str(path))
        store.close()
        conn = sqlite3.connect(path)
        try:
            agents = (
                ("agent-ai500", "Vergex", "ai500"),
                ("agent-huge", "Vergex", "hugeincrease"),
                ("agent-static", "Vergex", "static"),
            )
            conn.executemany(
                """
                INSERT INTO agents(
                    agent_id, platform_name, agent_name, known_total_pages, created_at, updated_at
                ) VALUES (?, ?, ?, NULL, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """,
                agents,
            )
            for index, (agent_id, _platform, agent_name) in enumerate(agents, start=1):
                decision_id = f"decision-{index}"
                conn.execute(
                    """
                    INSERT INTO decisions(
                        agent_id, agent_name, decision_id, raw_json, fetched_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (agent_id, agent_name, decision_id, f'{{"row":{index}}}', "2026-01-01"),
                )
                conn.execute(
                    """
                    INSERT INTO prompts(
                        agent_id, decision_id, system_prompt, user_prompt, raw_json, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        agent_id,
                        decision_id,
                        f"system-{index}",
                        f"user-{index}",
                        f'{{"row":{index}}}',
                        "2026-01-01",
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO prompts_fts(
                        agent_id, decision_id, system_prompt, user_prompt
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (agent_id, decision_id, f"system-{index}", f"user-{index}"),
                )
                conn.execute(
                    """
                    INSERT INTO proxy_llm_requests(
                        id, request_id, agent_id, platform_name, agent_name, decision_id,
                        requested_model, mode, endpoint, symbols_json, snapshot_json,
                        system_prompt, user_prompt, prompt_hash, raw_request_json, created_at
                    ) VALUES (?, ?, ?, 'Vergex', ?, ?, 'model', 'capture', '/v1', '[]', '{}',
                              ?, ?, ?, '{}', ?)
                    """,
                    (
                        index,
                        f"request-{index}",
                        agent_id,
                        agent_name,
                        decision_id,
                        f"system-{index}",
                        f"user-{index}",
                        f"hash-{index}",
                        f"2026-01-0{index}T00:00:00+00:00",
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO proxy_http_requests(
                        id, method, path, status_code, mode, platform_name, agent_name,
                        request_headers_json, created_at
                    ) VALUES (?, 'POST', '/v1', 200, 'capture', 'Vergex', ?, '{}', ?)
                    """,
                    (index, agent_name, f"2026-01-0{index}T00:00:00+00:00"),
                )
            conn.commit()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
