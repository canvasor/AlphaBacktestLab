from __future__ import annotations

import json
import unittest

from alpha_backtest_lab.vergex.actions import (
    VergexActionError,
    parse_action_response,
    validate_action_context,
)


def response(name: str, arguments: str, *, legacy: bool = False) -> dict:
    function = {"name": name, "arguments": arguments}
    message = {"function_call": function} if legacy else {
        "tool_calls": [{"id": "call_1", "type": "function", "function": function}]
    }
    return {"choices": [{"message": message}]}


class VergexActionsTest(unittest.TestCase):
    def test_parses_tool_and_legacy_function_calls(self):
        arguments = json.dumps(
            {
                "symbol": "btcusdt",
                "quantity": 10,
                "quantity_type": "percent",
                "leverage": 2,
                "stop_loss": 90,
            }
        )
        action = parse_action_response(response("open_long", arguments))[0]
        legacy = parse_action_response(response("open_long", arguments, legacy=True))[0]

        self.assertEqual("BTCUSDT", action.symbol)
        self.assertEqual("PERCENT", action.quantity_type)
        self.assertEqual("legacy_0", legacy.call_id)

    def test_rejects_duplicate_keys_and_unknown_arguments(self):
        with self.assertRaisesRegex(VergexActionError, "duplicate_json_key"):
            parse_action_response(response("watch", '{"symbol":"BTCUSDT","symbol":"ETHUSDT"}'))
        with self.assertRaisesRegex(VergexActionError, "unknown_argument"):
            parse_action_response(response("watch", '{"symbol":"BTCUSDT","secret":1}'))
        with self.assertRaisesRegex(VergexActionError, "PERCENT quantity"):
            parse_action_response(
                response(
                    "open_long",
                    '{"symbol":"BTCUSDT","quantity":101,"quantity_type":"PERCENT","leverage":2}',
                )
            )

    def test_context_fails_closed_for_non_candidate_and_wrong_position(self):
        action = parse_action_response(
            response("open_short", '{"symbol":"BTCUSDT","quantity":10,"leverage":2}')
        )[0]
        with self.assertRaisesRegex(VergexActionError, "long_only"):
            validate_action_context(
                action,
                candidate_symbols={"BTCUSDT"},
                positions={},
                pending_order_ids=set(),
                max_position_leverage=3,
                long_only=True,
            )


if __name__ == "__main__":
    unittest.main()
