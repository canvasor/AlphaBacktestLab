from dataclasses import replace
from types import SimpleNamespace
import unittest

from alpha_backtest_lab.vergex.account import PortfolioAccount, PortfolioConfig, PortfolioPosition
from alpha_backtest_lab.vergex.price_quality import PriceQualityState, PRICE_QUALITY_V1
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt
from tests import test_vergex_warning_timing as timing
from tests.test_vergex_warning_timing import at
from tests.test_vergex_account import open_action, bar
from tests.test_vergex_parser import request, prompt


class PriceQualityTest(unittest.TestCase):
    def replay(self, decision, **kwargs):
        return timing.WarningTimingTest.replay(self, decision, price_quality_policy=PRICE_QUALITY_V1, **kwargs)

    def test_warning_cancels_only_remaining_entry_after_prior_history(self):
        action = replace(open_action(), price=99, stop_loss=90, take_profit=110)
        result, _ = self.replay(lambda index, account: (action,) if index == 1 else (), third_bar=bar(15, low=98))
        self.assertEqual([], result.accounts["code"].trades)
        events = [e for e in result.accounts["code"].events if e["event"] == "price_quality_order_cancelled"]
        self.assertEqual(1, len(events))
        self.assertEqual(PRICE_QUALITY_V1, events[0]["policy"])
        self.assertEqual(1, result.data_stats["price_quality"]["counters"]["code_pending_entries_cancelled"])

    def test_warning_cannot_retroactively_cancel_fill(self):
        result, policy = self.replay(lambda index, account: (open_action(),) if index == 1 else ())
        self.assertEqual(at(5), result.accounts["code"].trades[0].entry_at)
        self.assertEqual((at(11), 1, 0), policy.observations[1])

    def test_close_reduce_stop_and_new_add_rules_still_hold(self):
        # Reuse realistic account/execution assertions with the v1 fixture.
        timing.WarningTimingTest.test_warning_does_not_reverse_earlier_fill_and_close_still_executes(self)
        timing.WarningTimingTest.test_add_blocked_but_reduce_remains_available(self)
        timing.WarningTimingTest.test_stop_protection_remains_active_during_warning(self)

    def test_warning_not_missing_symbol_controls_recovery(self):
        clean = replace(parse_vergex_prompt(request(prompt())), market_time=at(1))
        source = clean.symbols["BTCUSDT"]
        warned = replace(clean, market_time=at(11), symbols={"BTCUSDT": replace(source, metadata={"price_warning": "WARNING"})})
        state = PriceQualityState()
        update = SimpleNamespace(completed_bars=(), mark_prices={"BTCUSDT": 100})
        self.assertEqual({"BTCUSDT": 100}, state.observe(clean, update, "5m"))
        self.assertEqual({}, state.observe(warned, update, "5m"))
        self.assertEqual(at(1), state.last_quote["BTCUSDT"])
        self.assertEqual(at(11), state.last_request["BTCUSDT"])
        state.observe(replace(clean, symbols={}, market_time=at(16)), SimpleNamespace(completed_bars=(), mark_prices={}), "5m")
        self.assertIn("BTCUSDT", state.blocked)
        state.observe(replace(clean, market_time=at(21)), update, "5m")
        self.assertNotIn("BTCUSDT", state.blocked)
        self.assertEqual(at(21), state.last_quote["BTCUSDT"])

    def test_degraded_quote_does_not_keep_position_artificially_fresh(self):
        account = PortfolioAccount(PortfolioConfig(max_position_data_gap_minutes=5))
        account.positions["p"] = PortfolioPosition(
            position_id="p", symbol="BTCUSDT", side="long", opened_at=at(0),
            entry_price=100, quantity=1, leverage=2, stop_loss=None,
            take_profit=None, take_profit_fraction=1, entry_fees=0, entry_slippage_cost=0,
        )
        warning = parse_vergex_prompt(request(prompt().replace("- Current Price: 10.6", "- Current Price: 10.7 WARNING: stale/degraded")))
        state = PriceQualityState()
        marks = state.observe(replace(warning, market_time=at(11)), SimpleNamespace(completed_bars=(), mark_prices={"BTCUSDT": 10.7}), "5m")
        account.advance(completed_bars=(), mark_prices=marks, as_of=at(11), preserve_price_chronology=True)
        self.assertFalse(account.positions)
        self.assertEqual("data_gap_exit", account.trades[0].exit_reason)

    def test_delayed_candle_does_not_regress_reliable_price_time(self):
        account = PortfolioAccount()
        account.advance(completed_bars=(), mark_prices={"BTCUSDT": 110}, as_of=at(11), preserve_price_chronology=True)
        account.advance(completed_bars=(bar(5),), mark_prices={}, as_of=at(16), preserve_price_chronology=True)
        self.assertEqual(at(11), account._last_market_at["BTCUSDT"])
        self.assertEqual(110, account._last_prices["BTCUSDT"])

    def test_normal_comparison_rejects_mixed_execution_contracts(self):
        from tests.test_vergex_comparison import candidate_report
        from scripts.compare_vergex_reports import compare_reports, ComparisonError
        code = candidate_report("code", total_return=1, gate_passed=False)
        llm = candidate_report("llm", total_return=2, gate_passed=False)
        code["run"]["price_quality_policy"] = PRICE_QUALITY_V1
        with self.assertRaisesRegex(ComparisonError, "execution contracts"):
            compare_reports(code, llm)

    def test_diagnostic_comparison_requires_identical_inputs(self):
        from copy import deepcopy
        from tests.test_vergex_comparison import candidate_report
        from scripts.compare_vergex_price_quality import compare
        old = candidate_report("code", total_return=1, gate_passed=False)
        new = deepcopy(old)
        new["run"]["price_quality_policy"] = PRICE_QUALITY_V1
        new["data"]["price_quality"] = {"version": PRICE_QUALITY_V1}
        self.assertTrue(compare(old, new)["same_input_contract_and_timeline"])
        new["timeline_sha256"] = "different"
        with self.assertRaisesRegex(ValueError, "timeline"):
            compare(old, new)
