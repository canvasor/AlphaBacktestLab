import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request
from alpha_backtest_lab.proxy.responses import build_generic_chat_completion
from alpha_backtest_lab.proxy.store import ProxyStore


def _capture_fixture():
    body = {
        "model": "deepseek-v4-flash",
        "platform": "vergex",
        "agent_name": "Kronos",
        "messages": [
            {"role": "system", "content": "system prompt"},
            {
                "role": "user",
                "content": (
                    "**Timestamp**: 2026-05-01 04:01:04 UTC\n\n"
                    "### ETHUSDT\n\n"
                    "#### ETHUSDT (15m)\n"
                    "| Time | Open | High | Low | Close | Volume |\n"
                ),
            },
        ],
    }
    parsed = parse_chat_completion_request(body)
    response = build_generic_chat_completion(parsed, body)
    return body, parsed, response


def _save_capture(store, body, parsed, response, **overrides):
    values = {
        "parsed": parsed,
        "raw_request": body,
        "raw_response": response,
        "endpoint": "/v1/chat/completions",
        "mode": "capture",
        "upstream_model": None,
        "latency_ms": 25,
        "error": None,
    }
    values.update(overrides)
    return store.save_capture(**values)


class AlphaProxyStoreTest(unittest.TestCase):
    def test_save_capture_writes_proxy_and_replay_compatible_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            body, parsed, response = _capture_fixture()

            store = ProxyStore(str(db_path))
            try:
                capture = _save_capture(store, body, parsed, response)
            finally:
                store.close()

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                proxy_row = conn.execute("SELECT * FROM proxy_llm_requests").fetchone()
                self.assertEqual(proxy_row["platform_name"], "Vergex")
                self.assertEqual(proxy_row["agent_name"], "Kronos")
                self.assertEqual(proxy_row["requested_model"], "deepseek-v4-flash")
                self.assertEqual(json.loads(proxy_row["symbols_json"]), ["ETHUSDT"])

                agent_row = conn.execute("SELECT * FROM agents WHERE platform_name = 'Vergex' AND agent_name = 'Kronos'").fetchone()
                self.assertIsNotNone(agent_row)

                decision_row = conn.execute("SELECT * FROM decisions").fetchone()
                self.assertEqual(decision_row["decision_id"], capture.decision_id)
                self.assertEqual(decision_row["agent_name"], "Kronos")
                self.assertEqual(decision_row["model_name"], "deepseek-v4-flash")
                self.assertEqual(decision_row["status"], "success")

                prompt_row = conn.execute("SELECT * FROM prompts").fetchone()
                self.assertEqual(prompt_row["decision_id"], capture.decision_id)
                self.assertIn("system prompt", prompt_row["system_prompt"])
                self.assertIn("ETHUSDT", prompt_row["user_prompt"])

                fts_count = conn.execute("SELECT count(*) FROM prompts_fts").fetchone()[0]
                self.assertEqual(0, fts_count)
            finally:
                conn.close()

    def test_save_capture_does_not_update_fts_on_request_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            body, parsed, response = _capture_fixture()
            store = ProxyStore(str(db_path))
            try:
                capture = _save_capture(store, body, parsed, response)
                store.conn.execute("DELETE FROM prompts_fts")
                store.conn.execute(
                    """
                    INSERT INTO prompts_fts(agent_id, decision_id, system_prompt, user_prompt)
                    VALUES (?, ?, ?, ?)
                    """,
                    (capture.agent_id, capture.decision_id, "legacy system", "legacy user"),
                )
                store.conn.commit()

                _save_capture(store, body, parsed, response)
                row = store.conn.execute(
                    "SELECT system_prompt, user_prompt FROM prompts_fts"
                ).fetchone()
                self.assertEqual(("legacy system", "legacy user"), tuple(row))
            finally:
                store.close()

    def test_save_capture_preserves_explicit_created_at(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            body, parsed, response = _capture_fixture()
            original_time = "2026-08-16T07:00:00+00:00"
            store = ProxyStore(str(db_path))
            try:
                _save_capture(
                    store,
                    body,
                    parsed,
                    response,
                    created_at=original_time,
                )
            finally:
                store.close()

            conn = sqlite3.connect(db_path)
            try:
                capture_time = conn.execute(
                    "SELECT created_at FROM proxy_llm_requests"
                ).fetchone()[0]
                prompt_time = conn.execute("SELECT fetched_at FROM prompts").fetchone()[0]
                self.assertEqual(original_time, capture_time)
                self.assertEqual(original_time, prompt_time)
            finally:
                conn.close()

    def test_failed_capture_is_rolled_back_when_store_closes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            body, parsed, response = _capture_fixture()
            store = ProxyStore(str(db_path))
            with patch.object(
                store,
                "_upsert_replay_rows",
                side_effect=RuntimeError("boom"),
            ):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    _save_capture(store, body, parsed, response)
            store.close()

            conn = sqlite3.connect(db_path)
            try:
                count = conn.execute("SELECT count(*) FROM proxy_llm_requests").fetchone()[0]
                self.assertEqual(0, count)
            finally:
                conn.close()

    def test_save_http_request_redacts_auth_and_stores_response(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            store = ProxyStore(str(db_path))
            try:
                store.save_http_request(
                    method="GET",
                    path="/healthz",
                    status_code=200,
                    request_headers={"Authorization": "Bearer secret", "X-Api-Key": "secret", "User-Agent": "vergex"},
                    request_body=None,
                    response_body={"ok": True},
                    mode="capture",
                    platform_name=None,
                    agent_name=None,
                    requested_model=None,
                    response_kind="health",
                    latency_ms=3,
                    error=None,
                )
            finally:
                store.close()

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                row = conn.execute("SELECT * FROM proxy_http_requests").fetchone()
                self.assertEqual(row["method"], "GET")
                self.assertEqual(row["path"], "/healthz")
                self.assertEqual(row["status_code"], 200)
                headers = json.loads(row["request_headers_json"])
                self.assertEqual(headers["Authorization"], "[redacted]")
                self.assertEqual(headers["X-Api-Key"], "[redacted]")
                self.assertEqual(headers["User-Agent"], "vergex")
                self.assertTrue(json.loads(row["response_body_json"])["ok"])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
