from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from alpha_backtest_lab.vergex.postfreeze import resolve_postfreeze
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt, VergexPromptError
from alpha_backtest_lab.vergex.actions import VergexAction
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.account import PortfolioConfig
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE
from tests.test_vergex_parser import request, prompt
from tests.test_vergex_counterfactual import WatchPolicy


class PostfreezeTest(unittest.TestCase):
    def test_window_contract_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            report = Path(root) / "frozen.json"
            report.write_text("{}")
            manifest = Path(root) / "manifest.json"
            manifest.write_text(json.dumps({"schema_version": 1, "research_only": True,
                "agents": {"ai500": {"frozen_at": "2026-08-21T00:00:00+00:00",
                "walkforward_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                "versions": ["a" * 64]}}}))
            args = Namespace(post_freeze_start="2026-08-28T00:00:00Z",
                post_freeze_end="2026-09-13T00:00:00Z", post_freeze_manifest=str(manifest),
                walkforward_report=str(report), agent="ai500", db="unused.sqlite",
                output=str(Path(root) / "new.json"))
            frozen = {"split": {"oos_end": "2026-08-04T00:00:00+00:00"}}
            result = resolve_postfreeze(args, frozen)
            self.assertFalse(result["deployment_eligible"])
            self.assertTrue(result["end_exclusive"])
            for start, end in (("2026-08-20T00:00:00Z", args.post_freeze_end),
                               (args.post_freeze_start, args.post_freeze_start),
                               ("2026-08-28", args.post_freeze_end)):
                invalid = Namespace(**{**vars(args), "post_freeze_start":start, "post_freeze_end":end})
                with self.assertRaises(SystemExit):
                    resolve_postfreeze(invalid, frozen)
            for cache in (args.output, str(report), args.db):
                invalid = Namespace(**{**vars(args), "cache": cache})
                with self.assertRaises(SystemExit):
                    resolve_postfreeze(invalid, frozen)
            invalid = Namespace(**{**vars(args), "comparison_code_report": args.output})
            with self.assertRaises(SystemExit):
                resolve_postfreeze(invalid, frozen)
            Path(args.output).write_text("historical")
            with self.assertRaises(SystemExit):
                resolve_postfreeze(args, frozen)
            self.assertEqual("historical", Path(args.output).read_text())

    def test_warning_price_uses_overview_and_excludes_new_exposure(self):
        text = prompt().replace("- Current Price: 10.6", "- Current Price: 10.7 WARNING: price source may be stale/degraded — do NOT open/add")
        snapshot = parse_vergex_prompt(request(text))
        self.assertEqual(10.7, snapshot.symbols["BTCUSDT"].current_price)
        self.assertIn("BTCUSDT", snapshot.excluded_symbols)
        self.assertIn("WARNING:", snapshot.symbols["BTCUSDT"].metadata["price_warning"])

    def test_missing_overview_cannot_fall_back_to_forming_price(self):
        with self.assertRaises(VergexPromptError):
            parse_vergex_prompt(request(prompt().replace("- Current Price: 10.6", "")))

    def test_engine_rejects_open_and_add_even_if_policy_ignores_warning(self):
        class UnsafePolicy(WatchPolicy):
            def decide(self, snapshot, account, market):
                return tuple(VergexAction(call_id=name, name=name, symbol="BTCUSDT") for name in ("open_long", "add_position"))
        req = request(prompt().replace("- Current Price: 10.6", "- Current Price: 10.6 WARNING: stale/degraded"))
        result = run_vergex_counterfactual([req], profile=NEXUS_PROFILE,
            policies={"unsafe":UnsafePolicy()}, account_config=PortfolioConfig(execution_timeframe="5m"),
            system_prompt_sha256=hashlib.sha256(req.system_prompt.encode()).hexdigest())
        self.assertEqual(2, result.data_stats["action_rejected_excluded_symbol"])
        self.assertEqual(0, result.accounts["unsafe"].metrics()["trade_count"])

    def test_comparison_checks_postfreeze_contract_and_stays_research_only(self):
        from tests.test_vergex_comparison import candidate_report
        from scripts.compare_vergex_reports import compare_reports, ComparisonError
        code = candidate_report("code", total_return=1, gate_passed=False)
        llm = candidate_report("llm", total_return=2, gate_passed=False)
        window = {"kind":"post_freeze_research", "deployment_eligible":False, "start":"a", "end":"b"}
        code["run"]["window"] = dict(window)
        llm["run"]["window"] = dict(window)
        llm["run"]["engine"] = "vergex_llm_research_counterfactual_v1"
        self.assertFalse(compare_reports(code, llm)["selection"]["deployment_allowed"])
        llm["run"]["window"]["end"] = "c"
        with self.assertRaisesRegex(ComparisonError, "window"):
            compare_reports(code, llm)
