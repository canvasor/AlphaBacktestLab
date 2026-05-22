import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request
from alpha_backtest_lab.proxy.responses import build_generic_chat_completion
from alpha_backtest_lab.proxy.store import ProxyStore


class AlphaProxyStoreTest(unittest.TestCase):
    def test_save_capture_writes_proxy_and_replay_compatible_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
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

            store = ProxyStore(str(db_path))
            try:
                capture = store.save_capture(
                    parsed=parsed,
                    raw_request=body,
                    raw_response=response,
                    endpoint="/v1/chat/completions",
                    mode="capture",
                    upstream_model=None,
                    latency_ms=25,
                    error=None,
                )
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

                fts_row = conn.execute("SELECT decision_id FROM prompts_fts").fetchone()
                self.assertEqual(fts_row["decision_id"], capture.decision_id)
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
