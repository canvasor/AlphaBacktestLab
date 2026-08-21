from __future__ import annotations

import hashlib
import unittest
from collections import Counter
from dataclasses import replace

from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.actions import VergexAction
from alpha_backtest_lab.vergex.forward import VergexForwardSession
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE

from tests.test_vergex_parser import prompt, request


class StatefulTestPolicy:
    def __init__(self, name: str, *, opens: bool = False) -> None:
        self.name = name
        self.opens = opens
        self.counters: Counter[str] = Counter()

    def decide(self, snapshot, account, market):
        self.counters["decision_requests"] += 1
        if not self.opens:
            self.counters["watch"] += 1
            return ()
        self.counters["open_long"] += 1
        return (
            VergexAction(
                name="open_long",
                call_id=f"{self.name}-open",
                symbol="BTCUSDT",
                quantity=1,
                quantity_type="COINS",
                leverage=1,
                stop_loss=9,
                take_profit=12,
            ),
        )

    def stats(self):
        values = dict(self.counters)
        if self.name == "llm":
            values.update(
                {
                    "valid_responses": self.counters["decision_requests"],
                    "provider_eligible_decisions": self.counters[
                        "decision_requests"
                    ],
                }
            )
        return values

    def state_dict(self):
        return {
            "schema_version": 1,
            "name": self.name,
            "opens": self.opens,
            "counters": dict(self.counters),
        }

    def load_state_dict(self, value):
        if (
            value.get("schema_version") != 1
            or value.get("name") != self.name
            or value.get("opens") != self.opens
        ):
            raise ValueError("test policy state mismatch")
        self.counters = Counter(value["counters"])


class VergexForwardSessionTest(unittest.TestCase):
    def test_restart_matches_uninterrupted_state_and_timeline(self):
        valid = request(prompt())
        invalid = replace(valid, id=8, request_id="r8", user_prompt="invalid")

        uninterrupted = session()
        uninterrupted.process_batch((valid, invalid))

        first = session()
        first.process_request(valid)
        restored = session()
        restored.load_state_dict(first.state_dict())
        restored.process_request(invalid)

        self.assertEqual(uninterrupted.state_dict(), restored.state_dict())
        self.assertEqual(1, restored.counters["parse_errors"])
        self.assertEqual((invalid.created_at.isoformat(), 8), restored.cursor)

    def test_code_and_llm_accounts_are_isolated(self):
        current = session(code_opens=True)

        current.process_request(request(prompt()))

        self.assertEqual(1, len(current.accounts["code"].pending_orders))
        self.assertEqual(0, len(current.accounts["llm"].pending_orders))
        report = current.report(generated_at=request(prompt()).created_at)
        self.assertTrue(report["run"]["separate_accounts"])
        self.assertFalse(report["run"]["real_order_execution"])
        self.assertFalse(report["selection"]["deployment_allowed"])

    def test_rejects_state_from_another_frozen_contract(self):
        original = session()
        state = original.state_dict()
        changed = session(contract_suffix="other")

        with self.assertRaisesRegex(ValueError, "contract"):
            changed.load_state_dict(state)

    def test_rejects_prompt_version_outside_frozen_contract(self):
        current = session()
        changed = replace(request(prompt()), system_prompt="changed")

        with self.assertRaisesRegex(ValueError, "prompt version"):
            current.process_request(changed)

        self.assertIsNone(current.cursor)


def session(
    *, code_opens: bool = False, contract_suffix: str = "frozen"
) -> VergexForwardSession:
    captured = request(prompt())
    return VergexForwardSession(
        profile=NEXUS_PROFILE,
        policies={
            "code": StatefulTestPolicy("code", opens=code_opens),
            "llm": StatefulTestPolicy("llm"),
        },
        account_config=PortfolioConfig(execution_timeframe="5m"),
        contract={
            "agent": "Nexus",
            "forward_start": "2026-01-01T00:00:00+00:00",
            "candidate_sha256": contract_suffix,
            "frozen_versions": [
                hashlib.sha256(captured.system_prompt.encode("utf-8")).hexdigest()
            ],
        },
    )


if __name__ == "__main__":
    unittest.main()
