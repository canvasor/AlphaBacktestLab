from __future__ import annotations

import json
import unittest

from alpha_backtest_lab.nofx.llm import (
    LlmDecisionError,
    extract_chat_content,
    parse_decisions,
    validate_decisions,
)
from tests.test_nofx_parser import SAMPLE_PROMPT, request_with_prompt
from alpha_backtest_lab.nofx.parser import parse_nofx_prompt


class NofxLlmTest(unittest.TestCase):
    def test_extracts_openai_content_and_decision_array(self):
        content = '<reasoning>wait</reasoning><decision>```json\n[{"symbol":"HYPEUSDT","action":"wait"}]\n```</decision>'
        payload = json.dumps({"choices": [{"message": {"content": content}}]})

        self.assertEqual(content, extract_chat_content(payload))
        self.assertEqual([{"symbol": "HYPEUSDT", "action": "wait"}], parse_decisions(content))

    def test_requires_decision_xml_block(self):
        with self.assertRaises(LlmDecisionError):
            parse_decisions('[{"symbol":"HYPEUSDT","action":"wait"}]')

    def test_rejects_open_with_insufficient_reward_risk(self):
        snapshot = parse_nofx_prompt(request_with_prompt(SAMPLE_PROMPT))
        decisions = [
            {
                "symbol": "HYPEUSDT",
                "action": "open_long",
                "confidence": 90,
                "leverage": 2,
                "position_size_usd": 9,
                "stop_loss": 58,
                "take_profit": 61,
                "risk_usd": 1,
            }
        ]

        valid, errors = validate_decisions(decisions, snapshot)

        self.assertEqual([], valid)
        self.assertTrue(any("reward/risk" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
