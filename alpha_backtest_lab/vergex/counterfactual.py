from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Iterable, Protocol

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import RollingMarketState

from .account import PortfolioAccount, PortfolioConfig, PortfolioSnapshot
from .actions import VergexAction, VergexActionError, validate_action_context
from .models import AgentProfile, VergexSnapshot
from .parser import VergexPromptError, parse_vergex_prompt


class CounterfactualPolicy(Protocol):
    name: str

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        ...

    def stats(self) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class VergexCounterfactualResult:
    agent_name: str
    system_prompt_sha256: str
    accounts: dict[str, PortfolioAccount]
    policy_stats: dict[str, dict[str, Any]]
    data_stats: dict[str, Any]
    timeline_sha256: str

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, Any]:
        return {
            "agent": self.agent_name,
            "system_prompt_sha256": self.system_prompt_sha256,
            "timeline_sha256": self.timeline_sha256,
            "data": self.data_stats,
            "policies": self.policy_stats,
            "accounts": {
                name: account.to_dict(include_equity_curve) for name, account in self.accounts.items()
            },
        }


def run_vergex_counterfactual(
    requests: Iterable[CapturedRequest],
    *,
    profile: AgentProfile,
    policies: dict[str, CounterfactualPolicy],
    account_config: PortfolioConfig,
    system_prompt_sha256: str,
    max_bars_per_series: int = 512,
    max_decisions: int | None = None,
) -> VergexCounterfactualResult:
    if not policies:
        raise ValueError("at least one policy is required")
    market = RollingMarketState(
        max_bars_per_series=max_bars_per_series,
        decision_delay_minutes=profile.decision_delay_minutes,
        decision_timeframe=profile.decision_timeframe,
    )
    accounts = {name: PortfolioAccount(account_config) for name in policies}
    counters: Counter[str] = Counter()
    errors: list[dict[str, object]] = []
    timeline = hashlib.sha256()
    first_market_time: datetime | None = None
    last_market_time: datetime | None = None
    for request in requests:
        counters["requests_seen"] += 1
        try:
            snapshot = parse_vergex_prompt(request)
        except VergexPromptError as exc:
            counters["parse_errors"] += 1
            if len(errors) < 50:
                errors.append({"request_id": request.id, "code": exc.code, "error": str(exc)})
            continue
        if snapshot.system_prompt_sha256 != system_prompt_sha256:
            counters["version_skipped"] += 1
            continue
        counters["requests_parsed"] += 1
        if first_market_time is None:
            first_market_time = snapshot.market_time
        last_market_time = snapshot.market_time
        timeline.update(
            f"{request.id}\0{snapshot.market_time.isoformat()}\0{snapshot.prompt_version}\n".encode(
                "utf-8"
            )
        )
        update = market.observe(snapshot, snapshot.market_time)
        counters["completed_bars_observed"] += len(update.completed_bars)
        for account in accounts.values():
            account.advance(
                completed_bars=update.completed_bars,
                mark_prices=update.mark_prices,
                as_of=snapshot.market_time,
            )
        if not update.decision_due:
            counters["no_new_decision_bar"] += 1
            continue
        if max_decisions is not None and counters["decision_requests"] >= max_decisions:
            counters["decision_limit_reached"] += 1
            break
        counters["decision_requests"] += 1
        for name, policy in policies.items():
            account = accounts[name]
            account_snapshot = account.snapshot(snapshot.market_time)
            actions = policy.decide(snapshot, account_snapshot, market)
            decision_id = _decision_id(
                profile.agent_name,
                system_prompt_sha256,
                request.id,
                name,
                account_snapshot,
            )
            for sequence, action in enumerate(actions):
                try:
                    validate_action_context(
                        action,
                        candidate_symbols=set(snapshot.symbols),
                        positions=account.position_identities(),
                        pending_order_ids=set(account.pending_orders),
                        max_position_leverage=profile.max_position_leverage,
                        long_only=profile.long_only,
                    )
                except VergexActionError as exc:
                    counters[f"action_rejected_{exc.code}"] += 1
                    continue
                market_snapshot = snapshot.symbols.get(str(action.symbol))
                account.submit(
                    action,
                    decision_at=snapshot.market_time,
                    decision_id=decision_id,
                    sequence=sequence,
                    min_order_notional=(market_snapshot.min_order_notional or 0.0)
                    if market_snapshot
                    else 0.0,
                    min_order_quantity=(market_snapshot.min_order_quantity or 0.0)
                    if market_snapshot
                    else 0.0,
                )
    if last_market_time is not None:
        for account in accounts.values():
            account.finalize(last_market_time)
    data_stats = {
        **dict(counters),
        "errors": errors,
        "first_market_at": first_market_time.isoformat() if first_market_time else None,
        "last_market_at": last_market_time.isoformat() if last_market_time else None,
        "market_duplicate_candles": market.duplicate_candles,
        "market_conflicting_candles": market.conflicting_candles,
        "max_bars_per_series": max_bars_per_series,
    }
    return VergexCounterfactualResult(
        agent_name=profile.agent_name,
        system_prompt_sha256=system_prompt_sha256,
        accounts=accounts,
        policy_stats={name: policy.stats() for name, policy in policies.items()},
        data_stats=data_stats,
        timeline_sha256=timeline.hexdigest(),
    )


def _decision_id(
    agent: str,
    version: str,
    request_id: int,
    policy_name: str,
    account: PortfolioSnapshot,
) -> str:
    state = {
        "balance": account.balance,
        "positions": [
            {
                "id": position.position_id,
                "symbol": position.symbol,
                "side": position.side,
                "quantity": position.quantity,
                "stop": position.stop_loss,
                "target": position.take_profit,
            }
            for position in account.positions
        ],
        "orders": [order.order_id for order in account.pending_orders],
    }
    canonical = json.dumps(state, sort_keys=True, separators=(",", ":"))
    raw = f"{agent}\0{version}\0{request_id}\0{policy_name}\0{canonical}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
