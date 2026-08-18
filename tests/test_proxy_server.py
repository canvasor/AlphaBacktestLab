import json
import sqlite3
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from alpha_backtest_lab.proxy.capture_spool import CaptureSpool
from alpha_backtest_lab.proxy.config import ProxyConfig
from alpha_backtest_lab.proxy.server import create_server
from alpha_backtest_lab.proxy.store import ProxyStore


def _read_sse_payloads(response):
    raw = response.read().decode("utf-8")
    payloads = []
    for block in raw.strip().split("\n\n"):
        for line in block.splitlines():
            if not line.startswith("data: "):
                continue
            data = line[len("data: "):]
            if data == "[DONE]":
                continue
            payloads.append(json.loads(data))
    return payloads


def _first_sse_delta_with(payloads, key):
    for payload in payloads:
        choices = payload.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if key in delta:
            return delta
    raise AssertionError(f"missing SSE delta key: {key}")


def _sse_finish_reasons(payloads):
    reasons = set()
    for payload in payloads:
        choices = payload.get("choices") or []
        if choices and choices[0].get("finish_reason"):
            reasons.add(choices[0]["finish_reason"])
    return reasons


class AlphaProxyServerTest(unittest.TestCase):
    def test_chat_completion_route_captures_prompt_and_returns_openai_response(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                body = json.dumps(
                    {
                        "model": "deepseek-v4-pro",
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": "system prompt"},
                            {"role": "user", "content": "**Timestamp**: 2026-05-01 04:16:04 UTC\n\n### ZECUSDT"},
                        ],
                    }
                )
                conn.request(
                    "POST",
                    "/vergex/nexus/v1/chat/completions",
                    body=body,
                    headers={"content-type": "application/json"},
                )
                response = conn.getresponse()
                response_payload = json.loads(response.read().decode("utf-8"))
                conn.close()

                self.assertEqual(response.status, 200)
                self.assertEqual(response_payload["model"], "deepseek-v4-pro")
                content = response_payload["choices"][0]["message"]["content"]
                self.assertEqual(json.loads(content)["actions"][0]["symbol"], "ZECUSDT")

                db = sqlite3.connect(db_path)
                try:
                    saved = db.execute(
                        "SELECT platform_name, agent_name, requested_model FROM proxy_llm_requests"
                    ).fetchone()
                    self.assertEqual(saved, ("Vergex", "Nexus", "deepseek-v4-pro"))
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_chat_completion_route_uses_route_identity_over_body_and_headers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                body = json.dumps(
                    {
                        "model": "gpt-5.5",
                        "platform": "nofx",
                        "agent_name": "Kronos",
                        "messages": [{"role": "user", "content": "### ETHUSDT"}],
                    }
                )
                conn.request(
                    "POST",
                    "/vergex/nexus/v1/chat/completions",
                    body=body,
                    headers={"content-type": "application/json", "x-platform-name": "nofx", "x-agent-name": "Kronos"},
                )
                response = conn.getresponse()
                response.read()
                conn.close()

                self.assertEqual(response.status, 200)
                db = sqlite3.connect(db_path)
                try:
                    saved = db.execute(
                        "SELECT platform_name, agent_name, requested_model FROM proxy_llm_requests"
                    ).fetchone()
                    self.assertEqual(saved, ("Vergex", "Nexus", "gpt-5.5"))
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_chat_completion_route_rejects_loose_legacy_and_scanned_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                body = json.dumps({"model": "gpt-5.5", "messages": [{"role": "user", "content": "### BTCUSDT"}]})
                for path in (
                    "/v1/chat/completions",
                    "/chat/completions",
                    "/nofx/kronos/chat/completions",
                    "/kronos/v1/chat/completions",
                    "/scan/anything/nofx/kronos/v1/chat/completions",
                    "/nofx/kronos/v1/chat/completions/extra",
                ):
                    with self.subTest(path=path):
                        conn = HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request(
                            "POST",
                            path,
                            body=body,
                            headers={"content-type": "application/json"},
                        )
                        response = conn.getresponse()
                        response.read()
                        conn.close()
                        self.assertEqual(response.status, 403)

                self.assertFalse(db_path.exists())
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_auth_protects_chat_health_and_exact_v1_models_only(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key="secret-token",
                require_auth=True,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]

                health = HTTPConnection("127.0.0.1", port, timeout=5)
                health.request("GET", "/healthz")
                health_response = health.getresponse()
                health_response.read()
                health.close()
                self.assertEqual(401, health_response.status)

                authorized_health = HTTPConnection("127.0.0.1", port, timeout=5)
                authorized_health.request("GET", "/healthz", headers={"authorization": "Bearer secret-token"})
                authorized_health_response = authorized_health.getresponse()
                authorized_health_response.read()
                authorized_health.close()
                self.assertEqual(200, authorized_health_response.status)

                models = HTTPConnection("127.0.0.1", port, timeout=5)
                models.request("GET", "/vergex/kronos/v1/models", headers={"authorization": "Bearer secret-token"})
                models_response = models.getresponse()
                models_payload = json.loads(models_response.read().decode("utf-8"))
                models.close()
                self.assertEqual(200, models_response.status)
                self.assertEqual(models_payload["object"], "list")

                root_models = HTTPConnection("127.0.0.1", port, timeout=5)
                root_models.request("GET", "/v1/models", headers={"authorization": "Bearer secret-token"})
                root_models_response = root_models.getresponse()
                root_models_response.read()
                root_models.close()
                self.assertEqual(403, root_models_response.status)

                legacy_models = HTTPConnection("127.0.0.1", port, timeout=5)
                legacy_models.request("GET", "/models", headers={"authorization": "Bearer secret-token"})
                legacy_models_response = legacy_models.getresponse()
                legacy_models_response.read()
                legacy_models.close()
                self.assertEqual(403, legacy_models_response.status)

                db = sqlite3.connect(db_path)
                db.row_factory = sqlite3.Row
                try:
                    model_audit = db.execute(
                        "SELECT path, platform_name, agent_name, response_kind FROM proxy_http_requests WHERE path = '/vergex/kronos/v1/models'"
                    ).fetchone()
                    self.assertEqual(model_audit["platform_name"], "Vergex")
                    self.assertEqual(model_audit["agent_name"], "Kronos")
                    self.assertEqual(model_audit["response_kind"], "models")
                finally:
                    db.close()

                post = HTTPConnection("127.0.0.1", port, timeout=5)
                post.request(
                    "POST",
                    "/vergex/kronos/v1/chat/completions",
                    body=json.dumps({"model": "deepseek-v4-flash", "messages": [{"role": "user", "content": "hello"}]}),
                    headers={"content-type": "application/json"},
                )
                post_response = post.getresponse()
                post_response.read()
                post.close()
                self.assertEqual(401, post_response.status)

                authorized = HTTPConnection("127.0.0.1", port, timeout=5)
                authorized.request(
                    "POST",
                    "/vergex/kronos/v1/chat/completions",
                    body=json.dumps({"model": "deepseek-v4-flash", "messages": [{"role": "user", "content": "### ETHUSDT"}]}),
                    headers={"content-type": "application/json", "authorization": "Bearer secret-token"},
                )
                authorized_response = authorized.getresponse()
                authorized_response.read()
                authorized.close()
                self.assertEqual(200, authorized_response.status)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_require_auth_without_key_rejects_every_request(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=True,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/healthz", headers={"x-api-key": ""})
                response = conn.getresponse()
                response.read()
                conn.close()
                self.assertEqual(401, response.status)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_debug_tool_request_falls_back_when_upstream_returns_no_tool_call(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="debug",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base="https://upstream.example/v1",
                upstream_model="real-model",
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                body = json.dumps(
                    {
                        "model": "deepseek-v4-flash",
                        "stream": True,
                        "messages": [
                            {"role": "user", "content": "**Timestamp**: 2026-05-01 04:16:04 UTC\n\n### ZECUSDT"},
                            {"role": "user", "content": "You MUST call trading tools now."},
                        ],
                        "tools": [
                            {
                                "type": "function",
                                "function": {
                                    "name": "watch",
                                    "parameters": {
                                        "type": "object",
                                        "properties": {"symbol": {"type": "string"}},
                                        "required": ["symbol"],
                                    },
                                },
                            }
                        ],
                    }
                )
                with patch(
                    "alpha_backtest_lab.proxy.server.forward_debug_request",
                    return_value=({"choices": [{"message": {"content": "text only"}}]}, 200),
                ):
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request(
                        "POST",
                        "/vergex/nexus/v1/chat/completions",
                        body=body,
                        headers={"content-type": "application/json"},
                    )
                    response = conn.getresponse()
                    stream_payloads = _read_sse_payloads(response)
                    conn.close()

                self.assertEqual(response.status, 200)
                self.assertIn("text/event-stream", response.getheader("content-type"))
                tool_delta = _first_sse_delta_with(stream_payloads, "tool_calls")
                self.assertEqual(tool_delta["tool_calls"][0]["function"]["name"], "watch")
                self.assertEqual(tool_delta["function_call"]["name"], "watch")
                arguments = json.loads(tool_delta["tool_calls"][0]["function"]["arguments"])
                self.assertEqual(arguments["symbol"], "ZECUSDT")
                self.assertTrue(_sse_finish_reasons(stream_payloads) & {"tool_calls", "function_call"})

                db = sqlite3.connect(db_path)
                db.row_factory = sqlite3.Row
                try:
                    saved = db.execute("SELECT response_kind, error FROM proxy_llm_requests").fetchone()
                    self.assertEqual(saved["response_kind"], "chat.completion")
                    self.assertEqual(saved["error"], "upstream returned no tool call")
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_debug_health_probe_returns_fixed_ok_without_upstream(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="debug",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base="https://upstream.example/v1",
                upstream_model="real-model",
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                body = json.dumps(
                    {
                        "model": "deepseek-v4-flash",
                        "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
                    }
                )
                with patch("alpha_backtest_lab.proxy.server.forward_debug_request") as forward:
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request(
                        "POST",
                        "/vergex/nexus/v1/chat/completions",
                        body=body,
                        headers={"content-type": "application/json"},
                    )
                    response = conn.getresponse()
                    response_payload = json.loads(response.read().decode("utf-8"))
                    conn.close()

                forward.assert_not_called()
                self.assertEqual(response.status, 200)
                self.assertEqual(response_payload["choices"][0]["message"]["content"], "OK")

                db = sqlite3.connect(db_path)
                db.row_factory = sqlite3.Row
                try:
                    saved = db.execute("SELECT upstream_model FROM proxy_llm_requests").fetchone()
                    self.assertIsNone(saved["upstream_model"])
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_debug_tool_response_from_upstream_gets_legacy_function_call(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="debug",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base="https://upstream.example/v1",
                upstream_model="real-model",
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                body = json.dumps(
                    {
                        "model": "deepseek-v4-flash",
                        "stream": True,
                        "messages": [{"role": "user", "content": "### ZECUSDT\nYou MUST call trading tools now."}],
                        "tools": [
                            {
                                "type": "function",
                                "function": {"name": "open_long", "parameters": {"type": "object"}},
                            }
                        ],
                    }
                )
                upstream_payload = {
                    "id": "chatcmpl-upstream",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "analysis text that should not be returned with tool calls",
                                "tool_calls": [
                                    {
                                        "id": "call_upstream_1",
                                        "type": "function",
                                        "function": {
                                            "name": "open_long",
                                            "arguments": "{\"symbol\":\"ZECUSDT\"}",
                                        },
                                    },
                                    {
                                        "id": "call_upstream_2",
                                        "type": "function",
                                        "function": {
                                            "name": "watch",
                                            "arguments": "{\"symbol\":\"HYPEUSDT\"",
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "length",
                        }
                    ],
                }
                with patch("alpha_backtest_lab.proxy.server.forward_debug_request", return_value=(upstream_payload, 200)):
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request(
                        "POST",
                        "/vergex/nexus/v1/chat/completions",
                        body=body,
                        headers={"content-type": "application/json"},
                    )
                    response = conn.getresponse()
                    stream_payloads = _read_sse_payloads(response)
                    conn.close()

                self.assertEqual(response.status, 200)
                self.assertIn("text/event-stream", response.getheader("content-type"))
                tool_delta = _first_sse_delta_with(stream_payloads, "tool_calls")
                self.assertNotIn("content", tool_delta)
                self.assertEqual(len(tool_delta["tool_calls"]), 1)
                self.assertEqual(tool_delta["tool_calls"][0]["function"]["name"], "open_long")
                self.assertEqual(tool_delta["function_call"]["name"], "open_long")
                self.assertEqual(
                    tool_delta["function_call"]["arguments"],
                    tool_delta["tool_calls"][0]["function"]["arguments"],
                )
                self.assertIn("tool_calls", _sse_finish_reasons(stream_payloads))

                db = sqlite3.connect(db_path)
                db.row_factory = sqlite3.Row
                try:
                    saved = db.execute("SELECT raw_response_json FROM proxy_llm_requests").fetchone()
                    saved_response = json.loads(saved["raw_response_json"])
                    saved_message = saved_response["choices"][0]["message"]
                    self.assertEqual(saved_message["function_call"]["name"], "open_long")
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_health_request_is_audited_with_response_payload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/healthz")
                response = conn.getresponse()
                response_payload = json.loads(response.read().decode("utf-8"))
                conn.close()

                self.assertEqual(response.status, 200)
                self.assertTrue(response_payload["ok"])

                db = sqlite3.connect(db_path)
                db.row_factory = sqlite3.Row
                try:
                    saved = db.execute("SELECT method, path, status_code, response_body_json FROM proxy_http_requests").fetchone()
                    self.assertEqual(saved["method"], "GET")
                    self.assertEqual(saved["path"], "/healthz")
                    self.assertEqual(saved["status_code"], 200)
                    self.assertTrue(json.loads(saved["response_body_json"])["ok"])
                finally:
                    db.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_chat_completion_route_rejects_oversized_body_before_parsing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            cfg.max_body_bytes = 64
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/vergex/nexus/v1/chat/completions",
                    body=json.dumps({"model": "gpt-5.5", "messages": [{"role": "user", "content": "x" * 128}]}),
                    headers={"content-type": "application/json"},
                )
                response = conn.getresponse()
                response.read()
                conn.close()

                self.assertEqual(response.status, 413)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_capture_chat_completion_applies_configured_delay(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
            )
            cfg.capture_delay_seconds_min = 15.0
            cfg.capture_delay_seconds_max = 30.0
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                body = json.dumps(
                    {
                        "model": "deepseek-v4-pro",
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "user", "content": "**Timestamp**: 2026-05-01 04:16:04 UTC\n\n### ZECUSDT"},
                        ],
                    }
                )
                with patch("alpha_backtest_lab.proxy.server.random.uniform", return_value=18.75) as uniform:
                    with patch("alpha_backtest_lab.proxy.server.time.sleep") as sleep:
                        conn = HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request(
                            "POST",
                            "/vergex/nexus/v1/chat/completions",
                            body=body,
                            headers={"content-type": "application/json"},
                        )
                        response = conn.getresponse()
                        response.read()
                        conn.close()

                self.assertEqual(response.status, 200)
                uniform.assert_called_once_with(15.0, 30.0)
                sleep.assert_called_once_with(18.75)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_capture_save_failure_spools_full_payload_and_returns_200(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "capture-spool"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
                capture_spool_dir=str(spool_dir),
            )
            request_body = {
                "model": "deepseek-v4-pro",
                "messages": [
                    {"role": "system", "content": "system prompt"},
                    {"role": "user", "content": "### ZECUSDT"},
                ],
            }
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(
                    ProxyStore,
                    "save_capture",
                    side_effect=sqlite3.OperationalError("database is locked"),
                ):
                    conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                    conn.request(
                        "POST",
                        "/vergex/nexus/v1/chat/completions",
                        body=json.dumps(request_body),
                        headers={"content-type": "application/json"},
                    )
                    response = conn.getresponse()
                    response_payload = json.loads(response.read().decode("utf-8"))
                    status = response.status
                    conn.close()

                self.assertEqual(200, status)
                pending = list((spool_dir / "pending").glob("*.json"))
                self.assertEqual(1, len(pending))
                record = json.loads(pending[0].read_text(encoding="utf-8"))
                self.assertEqual(request_body, record["capture"]["raw_request"])
                self.assertEqual(response_payload, record["capture"]["raw_response"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)

    def test_capture_and_spool_failure_still_returns_200_and_logs_critical(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            cfg = ProxyConfig(
                db_path=str(db_path),
                host="127.0.0.1",
                port=0,
                mode="capture",
                local_api_key=None,
                require_auth=False,
                upstream_api_key=None,
                upstream_api_base=None,
                upstream_model=None,
                timeout_seconds=10,
                capture_spool_dir=str(Path(tmpdir) / "capture-spool"),
            )
            request_body = {
                "model": "deepseek-v4-pro",
                "messages": [{"role": "user", "content": "### ZECUSDT"}],
            }
            httpd = create_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(
                    ProxyStore,
                    "save_capture",
                    side_effect=sqlite3.OperationalError("database is locked"),
                ), patch.object(
                    CaptureSpool,
                    "persist_capture",
                    side_effect=OSError("disk unavailable"),
                ), self.assertLogs("alpha_proxy.server", level="CRITICAL") as logs:
                    conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                    conn.request(
                        "POST",
                        "/vergex/nexus/v1/chat/completions",
                        body=json.dumps(request_body),
                        headers={"content-type": "application/json"},
                    )
                    response = conn.getresponse()
                    response.read()
                    status = response.status
                    conn.close()

                self.assertEqual(200, status)
                self.assertTrue(any("disk unavailable" in line for line in logs.output))
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
