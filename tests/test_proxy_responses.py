import json
import unittest

from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request
from alpha_backtest_lab.proxy.responses import build_generic_chat_completion


class AlphaProxyResponsesTest(unittest.TestCase):
    def test_builds_openai_text_completion_shape(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
                "agent_name": "Kronos",
                "messages": [
                    {"role": "user", "content": "### ETHUSDT\n\n## Your Task\nAnalyze."},
                ],
            }
        )

        response = build_generic_chat_completion(parsed, {})

        self.assertEqual(response["object"], "chat.completion")
        self.assertEqual(response["model"], "deepseek-v4-flash")
        self.assertEqual(response["choices"][0]["message"]["role"], "assistant")
        self.assertIsInstance(response["choices"][0]["message"]["content"], str)
        self.assertIn("usage", response)

    def test_builds_json_object_completion_when_requested(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-pro",
                "agent_name": "Nexus",
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "user", "content": "### ZECUSDT\n\n## Your Task\nAnalyze."},
                ],
            }
        )

        response = build_generic_chat_completion(parsed, {"response_format": {"type": "json_object"}})
        content = response["choices"][0]["message"]["content"]
        payload = json.loads(content)

        self.assertEqual(payload["actions"][0]["action"], 10)
        self.assertEqual(payload["actions"][0]["symbol"], "ZECUSDT")
        self.assertGreaterEqual(payload["actions"][0]["confidence"], 1)

    def test_builds_safe_watch_tool_call_when_tool_is_available(self):
        request_body = {
            "model": "gpt-5.5",
            "agent_name": "Kronos",
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "watch",
                        "parameters": {"type": "object"},
                    },
                }
            ],
            "messages": [{"role": "user", "content": "### SOLUSDT\nAnalyze."}],
        }
        parsed = parse_chat_completion_request(request_body)

        response = build_generic_chat_completion(parsed, request_body)
        message = response["choices"][0]["message"]

        self.assertEqual(response["choices"][0]["finish_reason"], "function_call")
        self.assertIsNone(message["content"])
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "watch")
        self.assertEqual(message["function_call"]["name"], "watch")
        self.assertEqual(message["function_call"]["arguments"], message["tool_calls"][0]["function"]["arguments"])
        args = json.loads(message["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(args["symbol"], "SOLUSDT")

    def test_builds_watch_tool_call_for_each_signal_symbol(self):
        request_body = {
            "model": "gpt-5.5",
            "agent_name": "Nexus",
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "watch",
                        "parameters": {"type": "object"},
                    },
                }
            ],
            "messages": [{"role": "user", "content": "### ZECUSDT\n\n### HYPEUSDT\nAnalyze."}],
        }
        parsed = parse_chat_completion_request(request_body)

        response = build_generic_chat_completion(parsed, request_body)
        tool_calls = response["choices"][0]["message"]["tool_calls"]
        symbols = [json.loads(call["function"]["arguments"])["symbol"] for call in tool_calls]

        self.assertEqual(sorted(symbols), ["HYPEUSDT", "ZECUSDT"])


if __name__ == "__main__":
    unittest.main()
