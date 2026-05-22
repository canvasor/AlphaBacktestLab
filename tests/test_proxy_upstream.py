import unittest
from unittest.mock import Mock

from alpha_backtest_lab.proxy.config import ProxyConfig
from alpha_backtest_lab.proxy.upstream import forward_debug_request


class AlphaProxyUpstreamTest(unittest.TestCase):
    def test_forward_debug_request_replaces_model_with_configured_upstream_model(self):
        session = Mock()
        upstream_response = Mock()
        upstream_response.status_code = 200
        upstream_response.headers = {"content-type": "application/json"}
        upstream_response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        session.post.return_value = upstream_response
        cfg = ProxyConfig(
            db_path=":memory:",
            host="127.0.0.1",
            port=30007,
            mode="debug",
            local_api_key=None,
            require_auth=False,
            upstream_api_key="sk-test",
            upstream_api_base="https://upstream.example/v1",
            upstream_model="real-model",
            timeout_seconds=12,
        )

        payload, status_code = forward_debug_request(
            request_body={"model": "deepseek-v4-flash", "agent_name": "Kronos", "messages": [{"role": "user", "content": "hello"}]},
            cfg=cfg,
            session=session,
        )

        self.assertEqual(status_code, 200)
        self.assertEqual(payload["choices"][0]["message"]["content"], "ok")
        called_url = session.post.call_args.kwargs["url"]
        called_json = session.post.call_args.kwargs["json"]
        called_headers = session.post.call_args.kwargs["headers"]
        self.assertEqual(called_url, "https://upstream.example/v1/chat/completions")
        self.assertEqual(called_json["model"], "real-model")
        self.assertEqual(called_headers["Authorization"], "Bearer sk-test")

    def test_forward_debug_request_disables_streaming_to_keep_json_response(self):
        session = Mock()
        upstream_response = Mock()
        upstream_response.status_code = 200
        upstream_response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        session.post.return_value = upstream_response
        cfg = ProxyConfig(
            db_path=":memory:",
            host="127.0.0.1",
            port=30007,
            mode="debug",
            local_api_key=None,
            require_auth=False,
            upstream_api_key=None,
            upstream_api_base="https://upstream.example/v1",
            upstream_model="real-model",
            timeout_seconds=12,
        )

        forward_debug_request(
            request_body={
                "model": "deepseek-v4-flash",
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": "hello"}],
            },
            cfg=cfg,
            session=session,
        )

        called_json = session.post.call_args.kwargs["json"]
        self.assertFalse(called_json["stream"])
        self.assertNotIn("stream_options", called_json)


if __name__ == "__main__":
    unittest.main()
