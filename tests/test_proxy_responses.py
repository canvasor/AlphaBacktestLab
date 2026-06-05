import json
import re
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
        content = response["choices"][0]["message"]["content"]
        self.assertIsInstance(content, str)
        self.assertIn("信号模糊，暂无明显趋势", content)
        self.assertNotIn("Captured market snapshot", content)
        self.assertNotIn("proxy", content.lower())
        self.assertNotIn("capture", content.lower())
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
        self.assertEqual(payload["actions"][0]["reasoning"], "信号模糊，暂无明显趋势，空仓等待明确触发。")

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
        self.assertEqual(args["reasoning"], "信号模糊，暂无明显趋势，空仓等待明确触发。")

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

    def test_builds_nofx_hold_decision_for_current_positions(self):
        request_body = {
            "model": "deepseek-v4-flash",
            "messages": [
                {
                    "role": "system",
                    "content": "Must use XML tags <reasoning> and <decision> to separate chain of thought and decision JSON.",
                },
                {
                    "role": "user",
                    "content": (
                        "## Current Positions\n"
                        "1. ZECUSDT SHORT | Entry 619.2900 Current 618.7200 | Qty 0.0800\n\n"
                        "=== ZECUSDT Market Data ===\n"
                        "current_price = 620.3200\n\n"
                        "=== HYPEUSDT Market Data ===\n"
                        "current_price = 30.1200\n"
                    ),
                },
            ],
        }
        parsed = parse_chat_completion_request(request_body, platform_hint="nofx", agent_hint="kronos")

        response = build_generic_chat_completion(parsed, request_body)
        content = response["choices"][0]["message"]["content"]
        decisions = self._extract_decision_payload(content)

        self.assertEqual(response["choices"][0]["finish_reason"], "stop")
        self.assertIn("<reasoning>", content)
        self.assertIn("<decision>", content)
        self.assertIn("当前持仓信号未失效", content)
        self.assertNotIn("proxy", content.lower())
        self.assertNotIn("capture mode", content.lower())
        self.assertEqual(decisions, [{"symbol": "ZECUSDT", "action": "hold"}])

    def test_builds_nofx_wait_decisions_when_no_positions_are_open(self):
        request_body = {
            "model": "deepseek-v4-flash",
            "messages": [
                {
                    "role": "system",
                    "content": "Must use XML tags <reasoning> and <decision> to separate chain of thought and decision JSON.",
                },
                {
                    "role": "user",
                    "content": (
                        "Account: Equity 94.41 | Balance 68.74 | Positions 0\n\n"
                        "=== ZECUSDT Market Data ===\n"
                        "current_price = 620.3200\n\n"
                        "=== HYPEUSDT Market Data ===\n"
                        "current_price = 30.1200\n"
                    ),
                },
            ],
        }
        parsed = parse_chat_completion_request(request_body, platform_hint="nofx", agent_hint="kronos")

        response = build_generic_chat_completion(parsed, request_body)
        decisions = self._extract_decision_payload(response["choices"][0]["message"]["content"])

        self.assertIn("信号模糊，暂无明显趋势", response["choices"][0]["message"]["content"])
        self.assertNotIn("proxy", response["choices"][0]["message"]["content"].lower())
        self.assertNotIn("capture mode", response["choices"][0]["message"]["content"].lower())
        self.assertEqual(decisions, [
            {"symbol": "HYPEUSDT", "action": "wait"},
            {"symbol": "ZECUSDT", "action": "wait"},
        ])

    def test_builds_nofx_wait_decisions_for_stock_usdc_symbols(self):
        request_body = {
            "model": "deepseek-v4-flash",
            "messages": [
                {
                    "role": "system",
                    "content": "Must use XML tags <reasoning> and <decision> to separate reasoning and decision JSON.",
                },
                {
                    "role": "user",
                    "content": (
                        "## Market Data\n\n"
                        "### SNDKUSDC\n\n"
                        "#### SNDKUSDC (1h)\n"
                        "| Time | Open | High | Low | Close | Volume |\n\n"
                        "### NVDAUSDC\n\n"
                        "#### NVDAUSDC (15m)\n"
                        "| Time | Open | High | Low | Close | Volume |\n"
                    ),
                },
            ],
        }
        parsed = parse_chat_completion_request(request_body, platform_hint="nofx", agent_hint="stocks")

        response = build_generic_chat_completion(parsed, request_body)
        decisions = self._extract_decision_payload(response["choices"][0]["message"]["content"])

        self.assertEqual(decisions, [
            {"symbol": "NVDAUSDC", "action": "wait"},
            {"symbol": "SNDKUSDC", "action": "wait"},
        ])
        self.assertNotIn("UNKNOWN", response["choices"][0]["message"]["content"])

    def test_builds_nofx_stock_watch_tool_calls_when_tools_are_required(self):
        request_body = {
            "model": "deepseek-v4-flash",
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "watch",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "symbol": {"type": "string"},
                                "reasoning": {"type": "string"},
                                "confidence": {"type": "integer"},
                            },
                            "required": ["symbol"],
                        },
                    },
                }
            ],
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "## Market Data\n\n"
                        "### SNDKUSDC\n\n"
                        "#### SNDKUSDC (1h)\n"
                        "| Time | Open | High | Low | Close | Volume |\n\n"
                        "### NVDAUSDC\n\n"
                        "#### NVDAUSDC (15m)\n"
                        "| Time | Open | High | Low | Close | Volume |\n"
                    ),
                }
            ],
        }
        parsed = parse_chat_completion_request(request_body, platform_hint="nofx", agent_hint="stocks")

        response = build_generic_chat_completion(parsed, request_body)
        message = response["choices"][0]["message"]
        tool_symbols = [json.loads(call["function"]["arguments"])["symbol"] for call in message["tool_calls"]]

        self.assertEqual(response["choices"][0]["finish_reason"], "function_call")
        self.assertIsNone(message["content"])
        self.assertEqual(message["function_call"]["name"], "watch")
        self.assertEqual(tool_symbols, ["NVDAUSDC", "SNDKUSDC"])

    def _extract_decision_payload(self, content: str):
        match = re.search(r"<decision>\s*```json\s*(.*?)\s*```\s*</decision>", content, re.DOTALL)
        self.assertIsNotNone(match, content)
        return json.loads(match.group(1))


if __name__ == "__main__":
    unittest.main()
