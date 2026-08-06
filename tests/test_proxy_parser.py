import json
import unittest

from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request


class AlphaProxyParserTest(unittest.TestCase):
    def test_extracts_nofx_time_header_as_market_timestamp(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
                "messages": [
                    {"role": "user", "content": "Time: 2026-07-17 12:56:43 UTC | Period: #2"}
                ],
            },
            platform_hint="nofx",
            agent_hint="kronos",
        )

        self.assertEqual("2026-07-17T12:56:43Z", parsed.market_timestamp)

    def test_keeps_model_separate_from_agent_and_extracts_market_prompt_metadata(self):
        body = {
            "model": "deepseek-v4-flash",
            "metadata": {"agent_name": "Kronos"},
            "messages": [
                {"role": "system", "content": "System rules\nAgent: PromptOnly"},
                {"role": "developer", "content": "Developer guardrail"},
                {
                    "role": "user",
                    "content": (
                        "Analyze the following market data and provide trading recommendations:\n\n"
                        "# Trading Context\n\n"
                        "**Timestamp**: 2026-05-01 04:01:04 UTC\n\n"
                        "## Market Data\n\n"
                        "### SOLUSDT\n\n"
                        "#### SOLUSDT (15m)\n"
                        "| Time | Open | High | Low | Close | Volume |\n"
                        "| 05-01 04:00 | 83 | 84 | 82 | 83.9 | 100 |\n\n"
                        "#### BNBUSDT (1h)\n"
                        "| Time | Open | High | Low | Close | Volume |\n"
                        "| 05-01 04:00 | 618 | 619 | 617 | 618.3 | 7 |\n\n"
                        "## Your Task\n"
                        "Analyze the market data."
                    ),
                },
            ],
        }

        parsed = parse_chat_completion_request(body)

        self.assertEqual(parsed.requested_model, "deepseek-v4-flash")
        self.assertEqual(parsed.platform_name, "UNKNOWN")
        self.assertEqual(parsed.agent_name, "Kronos")
        self.assertEqual(parsed.prompt_agent_name, "PromptOnly")
        self.assertIn("System rules", parsed.system_prompt)
        self.assertIn("Developer guardrail", parsed.system_prompt)
        self.assertIn("Trading Context", parsed.user_prompt)
        self.assertEqual(parsed.market_timestamp, "2026-05-01T04:01:04Z")
        self.assertEqual(parsed.symbols, ["BNBUSDT", "SOLUSDT"])
        self.assertEqual(len(parsed.prompt_hash), 64)
        json.dumps(parsed.snapshot, ensure_ascii=False)

    def test_defaults_missing_model_to_unknown_agent(self):
        parsed = parse_chat_completion_request({"messages": [{"role": "user", "content": "hello"}]})

        self.assertEqual(parsed.requested_model, "UNKNOWN")
        self.assertEqual(parsed.platform_name, "UNKNOWN")
        self.assertEqual(parsed.agent_name, "UNKNOWN")
        self.assertEqual(parsed.user_prompt, "hello")

    def test_uses_platform_and_agent_hints_when_body_does_not_include_them(self):
        parsed = parse_chat_completion_request(
            {"model": "gpt-5.5", "messages": [{"role": "user", "content": "hello"}]},
            platform_hint="vergex",
            agent_hint="nexus",
        )

        self.assertEqual(parsed.requested_model, "gpt-5.5")
        self.assertEqual(parsed.platform_name, "Vergex")
        self.assertEqual(parsed.agent_name, "Nexus")

    def test_falls_back_to_prompt_agent_without_using_model_as_agent(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
                "messages": [{"role": "system", "content": "Agent: Kronos"}],
            }
        )

        self.assertEqual(parsed.requested_model, "deepseek-v4-flash")
        self.assertEqual(parsed.agent_name, "Kronos")

    def test_canonicalizes_known_platform_and_agent_names_from_body(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
                "platform": "nofx",
                "agent_name": "kronos",
                "messages": [{"role": "user", "content": "hello"}],
            }
        )

        self.assertEqual(parsed.platform_name, "Nofx")
        self.assertEqual(parsed.agent_name, "Kronos")

    def test_extracts_symbols_from_nofx_market_data_sections(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "## Current Positions\n"
                            "1. ZECUSDT SHORT | Entry 619.2900 Current 618.7200\n\n"
                            "=== ZECUSDT Market Data ===\n"
                            "current_price = 620.3200\n\n"
                            "=== HYPEUSDT Market Data ===\n"
                            "current_price = 30.1200\n"
                        ),
                    }
                ],
            },
            platform_hint="nofx",
            agent_hint="kronos",
        )

        self.assertEqual(parsed.platform_name, "Nofx")
        self.assertEqual(parsed.agent_name, "Kronos")
        self.assertEqual(parsed.symbols, ["HYPEUSDT", "ZECUSDT"])

    def test_extracts_usdc_stock_symbols_from_market_data_sections(self):
        parsed = parse_chat_completion_request(
            {
                "model": "deepseek-v4-flash",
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
            },
            platform_hint="nofx",
            agent_hint="stocks",
        )

        self.assertEqual(parsed.platform_name, "Nofx")
        self.assertEqual(parsed.agent_name, "stocks")
        self.assertEqual(parsed.symbols, ["NVDAUSDC", "SNDKUSDC"])


if __name__ == "__main__":
    unittest.main()
