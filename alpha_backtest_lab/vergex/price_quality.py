"""Versioned, causal handling of overview-price warnings in finite replay."""
from collections import Counter
from dataclasses import replace

LEGACY = "legacy"
PRICE_QUALITY_V1 = "price-quality-v1"


class PriceQualityState:
    def __init__(self):
        self.blocked = set()
        self.last_request = {}
        self.last_quote = {}
        self.last_execution_bar = {}
        self.counters = Counter()

    def observe(self, snapshot, update, execution_timeframe):
        warned = {s for s, market in snapshot.symbols.items() if market.metadata.get("price_warning")}
        for symbol in snapshot.symbols:
            self.last_request[symbol] = snapshot.market_time
            if symbol in warned:
                self.blocked.add(symbol)
                self.counters["warning_observations"] += 1
            else:
                if symbol in self.blocked:
                    self.counters["recoveries"] += 1
                self.blocked.discard(symbol)
                self.last_quote[symbol] = snapshot.market_time
        for bar in update.completed_bars:
            if bar.timeframe == execution_timeframe:
                old = self.last_execution_bar.get(bar.symbol)
                if old is None or bar.close_time > old:
                    self.last_execution_bar[bar.symbol] = bar.close_time
        # WARNING is about the current overview quote, not prior closed OHLC.
        marks = {s: price for s, price in update.mark_prices.items() if s not in warned}
        self.counters["degraded_marks_ignored"] += len(update.mark_prices) - len(marks)
        return marks

    def apply_after_history(self, snapshot, accounts):
        # All newly observed completed bars precede or end at this observation.
        # Cancel only orders still pending after those historical fills/protections.
        for name, account in accounts.items():
            for order in list(account.pending_orders.values()):
                if order.action.symbol in self.blocked and order.action.name in {"open_long", "open_short", "add_position"}:
                    del account.pending_orders[order.order_id]
                    account._event(
                        snapshot.market_time, "price_quality_order_cancelled",
                        order_id=order.order_id, symbol=order.action.symbol,
                        action=order.action.name, request_id=snapshot.request_id,
                        reason="degraded_overview_price", policy=PRICE_QUALITY_V1,
                    )
                    self.counters[f"{name}_pending_entries_cancelled"] += 1
        return replace(snapshot, excluded_symbols=frozenset(set(snapshot.excluded_symbols) | self.blocked))

    def report(self):
        return {
            "version": PRICE_QUALITY_V1,
            "counters": dict(self.counters),
            "blocked_symbols_at_end": sorted(self.blocked),
            "last_request_at": {s: t.isoformat() for s, t in sorted(self.last_request.items())},
            "last_reliable_quote_at": {s: t.isoformat() for s, t in sorted(self.last_quote.items())},
            "last_execution_bar_close_at": {s: t.isoformat() for s, t in sorted(self.last_execution_bar.items())},
            "closed_ohlc_policy": "parsed completed bars remain usable; quote warning does not retroactively invalidate OHLC",
            "fallback_policy": "kline_close_fallback snapshots still rejected",
            "gap_exit_policy": "unchanged last-visible-price data_gap_exit, still unverifiable",
        }
