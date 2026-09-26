"""Characterize frozen warning semantics without changing historical execution."""
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from alpha_backtest_lab.market import RollingMarketState
from alpha_backtest_lab.vergex.account import PortfolioConfig, PortfolioAccount, PortfolioPosition
from alpha_backtest_lab.vergex.actions import VergexAction
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt, VergexPromptError
from alpha_backtest_lab.vergex.profiles import NEXUS_PROFILE
from tests.test_vergex_account import bar, open_action
from tests.test_vergex_parser import prompt, request


def at(minute):
    return datetime(2026, 1, 1, 0, minute, tzinfo=UTC)


class SequencePolicy:
    name = "sequence"

    def __init__(self, decision):
        self.decision = decision
        self.observations = []

    def decide(self, snapshot, account, market):
        self.observations.append((account.as_of, len(account.positions), len(account.pending_orders)))
        return self.decision(len(self.observations), account)

    def stats(self):
        return {"decisions": len(self.observations)}


class WarningTimingTest(unittest.TestCase):
    def replay(self, decision, *, second_bar=None, third_bar=None, parse_failure=False, price_quality_policy="legacy"):
        req = request(prompt())
        clean = parse_vergex_prompt(req)
        warning = parse_vergex_prompt(request(prompt().replace(
            "- Current Price: 10.6", "- Current Price: 10.6 WARNING: stale/degraded; do NOT open/add"
        )))
        snapshots = [replace(clean, market_time=at(1)), replace(warning, market_time=at(11)),
                     replace(warning, market_time=at(21))]
        updates = [SimpleNamespace(completed_bars=(), mark_prices={"BTCUSDT": 100}, decision_due=True),
                   SimpleNamespace(completed_bars=(second_bar or bar(5, low=99.5),), mark_prices={"BTCUSDT": 100}, decision_due=True),
                   SimpleNamespace(completed_bars=(third_bar or bar(15, low=99.5),), mark_prices={"BTCUSDT": 100}, decision_due=True)]
        if parse_failure:
            snapshots[1] = VergexPromptError("stale_price_fallback", "non-live")
            # The next accepted snapshot may contain delayed completed bars.
            updates = [updates[0], SimpleNamespace(
                completed_bars=(bar(5, low=99.5), bar(15, low=99.5)),
                mark_prices={"BTCUSDT": 100}, decision_due=True)]
        policy = SequencePolicy(decision)
        requests = [replace(req, id=i, created_at=at(minute)) for i, minute in enumerate((1, 11, 21), 1)]
        with patch("alpha_backtest_lab.vergex.counterfactual.parse_vergex_prompt", side_effect=snapshots), \
             patch("alpha_backtest_lab.vergex.counterfactual.RollingMarketState.observe", side_effect=updates):
            result = run_vergex_counterfactual(
                requests, profile=NEXUS_PROFILE, policies={"code": policy},
                account_config=PortfolioConfig(execution_timeframe="5m", fee_bps=0, slippage_bps=0),
                system_prompt_sha256=clean.system_prompt_sha256,
                price_quality_policy=price_quality_policy,
            )
        return result, policy

    def test_warning_does_not_reverse_earlier_fill_and_close_still_executes(self):
        def decide(index, account):
            if index == 1:
                return (open_action(),)
            if index == 2:
                pos = account.positions[0]
                return (VergexAction(name="close_position", call_id="close", symbol=pos.symbol,
                                     side=pos.side, position_id=pos.position_id),)
            return ()
        result, policy = self.replay(decide)
        trade = result.accounts["code"].trades[0]
        self.assertEqual(at(5), trade.entry_at)
        self.assertEqual(at(15), trade.exit_at)
        self.assertEqual("model_close", trade.exit_reason)
        self.assertEqual((at(11), 1, 0), policy.observations[1])

    def test_legacy_pending_entry_can_fill_after_warning(self):
        action = replace(open_action(), price=99, stop_loss=90, take_profit=110)
        result, policy = self.replay(
            lambda index, account: (action,) if index == 1 else (), third_bar=bar(15, low=98),
        )
        self.assertEqual((at(11), 0, 1), policy.observations[1])
        self.assertEqual(at(15), result.accounts["code"].trades[0].entry_at)

    def test_explicit_cancellation_at_warning_prevents_future_entry(self):
        def decide(index, account):
            if index == 1:
                return (replace(open_action(), price=99, stop_loss=90, take_profit=110),)
            if index == 2:
                return (VergexAction(name="cancel_order", call_id="cancel", order_id=account.pending_orders[0].order_id),)
            return ()
        result, _ = self.replay(decide, third_bar=bar(15, low=98))
        self.assertEqual([], result.accounts["code"].trades)

    def test_add_blocked_but_reduce_remains_available(self):
        def decide(index, account):
            if index == 1:
                return (open_action(),)
            if index == 2:
                pos = account.positions[0]
                return (
                    VergexAction(name="add_position", call_id="add", symbol=pos.symbol, side=pos.side,
                                 quantity=10, leverage=2),
                    VergexAction(name="reduce_position", call_id="reduce", symbol=pos.symbol, side=pos.side,
                                 position_id=pos.position_id, quantity=50, quantity_type="PERCENT"),
                )
            return ()
        result, _ = self.replay(decide)
        self.assertEqual(1, result.data_stats["action_rejected_excluded_symbol"])
        trades = result.accounts["code"].trades
        self.assertEqual(["model_reduce", "end_of_data"], [t.exit_reason for t in trades])
        self.assertAlmostEqual(0.1, trades[0].quantity)
        self.assertAlmostEqual(0.1, trades[1].quantity)

    def test_stop_protection_remains_active_during_warning(self):
        result, _ = self.replay(lambda index, account: (open_action(),) if index == 1 else (),
                                third_bar=bar(15, low=98))
        self.assertEqual("stop_loss", result.accounts["code"].trades[0].exit_reason)
        # Intrabar protection is recorded at the completed candle close.
        self.assertEqual(at(20), result.accounts["code"].trades[0].exit_at)

    def test_rejected_fallback_snapshot_does_not_advance_or_call_policy(self):
        result, policy = self.replay(lambda index, account: (open_action(),) if index == 1 else (),
                                     parse_failure=True)
        self.assertEqual([at(1), at(21)], [row[0] for row in policy.observations])
        self.assertEqual({"stale_price_fallback": 1}, result.data_stats["parse_error_counts"])
        self.assertEqual(at(5), result.accounts["code"].trades[0].entry_at)

    def test_legacy_warning_mark_updates_equity_and_freshness(self):
        warning = parse_vergex_prompt(request(prompt().replace(
            "- Current Price: 10.6", "- Current Price: 10.7 WARNING: stale/degraded"
        )))
        market = RollingMarketState(max_bars_per_series=512, decision_delay_minutes=0, decision_timeframe="5m")
        account = PortfolioAccount(PortfolioConfig(max_position_data_gap_minutes=5))
        account.positions["p"] = PortfolioPosition(
            position_id="p", symbol="BTCUSDT", side="long", opened_at=at(0),
            entry_price=10.6, quantity=1, leverage=2, stop_loss=None,
            take_profit=None, take_profit_fraction=1, entry_fees=0, entry_slippage_cost=0,
        )
        for minute in (11, 21):
            snapshot = replace(warning, market_time=at(minute))
            update = market.observe(snapshot, at(minute))
            self.assertEqual(10.7, update.mark_prices["BTCUSDT"])
            # Isolate mark behavior from historical candle processing.
            current = account.advance(completed_bars=(), mark_prices=update.mark_prices, as_of=at(minute))
            self.assertAlmostEqual(0.1, current.unrealized_pnl)
            self.assertIn("p", account.positions)
            self.assertEqual(at(minute), account._last_market_at["BTCUSDT"])
