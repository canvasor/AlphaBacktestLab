from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Protocol

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import RollingMarketState

from .account import PortfolioAccount, PortfolioConfig, PortfolioSnapshot
from .actions import VergexAction, VergexActionError, validate_action_context
from .models import AgentProfile, VergexSnapshot
from .parser import VergexPromptError, parse_vergex_prompt
from .price_quality import LEGACY, PRICE_QUALITY_V1, PriceQualityState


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
    system_prompt_sha256: str | None
    system_prompt_sha256_allowlist: tuple[str, ...]
    accounts: dict[str, PortfolioAccount]
    policy_stats: dict[str, dict[str, Any]]
    data_stats: dict[str, Any]
    timeline_sha256: str

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, Any]:
        return {
            "agent": self.agent_name,
            "system_prompt_sha256": self.system_prompt_sha256,
            "system_prompt_sha256_allowlist": list(self.system_prompt_sha256_allowlist),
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
    account_config: PortfolioConfig | dict[str, PortfolioConfig],
    system_prompt_sha256: str | None = None,
    allowed_system_prompt_sha256: Iterable[str] | None = None,
    max_bars_per_series: int = 512,
    max_decisions: int | None = None,
    decision_selector: Callable[[datetime], bool] | None = None,
    drain_after_decision_limit: bool = False,
    price_quality_policy: str = LEGACY,
) -> VergexCounterfactualResult:
    if price_quality_policy not in {LEGACY, PRICE_QUALITY_V1}:
        raise ValueError("unsupported price quality policy")
    quality = PriceQualityState() if price_quality_policy == PRICE_QUALITY_V1 else None
    if not policies:
        raise ValueError("at least one policy is required")
    if (system_prompt_sha256 is None) == (allowed_system_prompt_sha256 is None):
        raise ValueError(
            "provide exactly one of system_prompt_sha256 or allowed_system_prompt_sha256"
        )
    allowed_versions = (
        frozenset({system_prompt_sha256})
        if system_prompt_sha256 is not None
        else frozenset(allowed_system_prompt_sha256 or ())
    )
    if not allowed_versions or any(not version for version in allowed_versions):
        raise ValueError("system prompt allowlist must contain non-empty hashes")
    if isinstance(account_config, dict):
        if set(account_config) != set(policies):
            raise ValueError("account_config keys must exactly match policy keys")
        account_configs = account_config
    else:
        account_configs = {name: account_config for name in policies}
    market = RollingMarketState(
        max_bars_per_series=max_bars_per_series,
        decision_delay_minutes=profile.decision_delay_minutes,
        decision_timeframe=profile.decision_timeframe,
    )
    execution_timeframes = {config.execution_timeframe for config in account_configs.values()}
    if quality and len(execution_timeframes) != 1:
        raise ValueError("price-quality-v1 requires a shared execution timeframe")
    execution_timeframe = next(iter(execution_timeframes))
    accounts = {name: PortfolioAccount(account_configs[name]) for name in policies}
    counters: Counter[str] = Counter()
    errors: list[dict[str, object]] = []
    parse_error_counts: Counter[str] = Counter()
    source_exhausted = False
    version_stats: dict[str, dict[str, Any]] = {}
    timeline = hashlib.sha256()
    first_request_id: int | None = None
    last_request_id: int | None = None
    first_market_time: datetime | None = None
    last_market_time: datetime | None = None
    decision_limit_recorded = False
    for request in requests:
        counters["requests_seen"] += 1
        request_version = hashlib.sha256(request.system_prompt.encode("utf-8")).hexdigest()
        version_record = version_stats.setdefault(
            request_version,
            {
                "requests_seen": 0,
                "parse_errors": 0,
                "requests_accepted": 0,
                "first_request_id": request.id,
                "last_request_id": request.id,
                "first_created_at": request.created_at.isoformat(),
                "last_created_at": request.created_at.isoformat(),
                "first_market_at": None,
                "last_market_at": None,
            },
        )
        version_record["requests_seen"] += 1
        version_record["last_request_id"] = request.id
        version_record["last_created_at"] = request.created_at.isoformat()
        try:
            snapshot = parse_vergex_prompt(request)
        except VergexPromptError as exc:
            counters["parse_errors"] += 1
            parse_error_counts[exc.code] += 1
            version_record["parse_errors"] += 1
            if len(errors) < 50:
                errors.append({"request_id": request.id, "code": exc.code, "error": str(exc)})
            continue
        if snapshot.system_prompt_sha256 not in allowed_versions:
            counters["version_skipped"] += 1
            continue
        counters["requests_parsed"] += 1
        counters["price_warning_symbols"] += sum(bool(s.metadata.get("price_warning")) for s in snapshot.symbols.values())
        version_record["requests_accepted"] += 1
        version_record["first_market_at"] = (
            version_record["first_market_at"] or snapshot.market_time.isoformat()
        )
        version_record["last_market_at"] = snapshot.market_time.isoformat()
        if first_request_id is None:
            first_request_id = request.id
        last_request_id = request.id
        if first_market_time is None:
            first_market_time = snapshot.market_time
        last_market_time = snapshot.market_time
        timeline.update(
            (
                f"{request.id}\0{snapshot.market_time.isoformat()}\0"
                f"{snapshot.system_prompt_sha256}\0{snapshot.prompt_version}\n"
            ).encode("utf-8")
        )
        update = market.observe(snapshot, snapshot.market_time)
        counters["completed_bars_observed"] += len(update.completed_bars)
        marks = quality.observe(snapshot, update, execution_timeframe) if quality else update.mark_prices
        for account in accounts.values():
            account.advance(
                completed_bars=update.completed_bars,
                mark_prices=marks,
                preserve_price_chronology=quality is not None,
                as_of=snapshot.market_time,
            )
        if quality:
            snapshot = quality.apply_after_history(snapshot, accounts)
        if not update.decision_due:
            counters["no_new_decision_bar"] += 1
            continue
        counters["decision_bars_observed"] += 1
        if max_decisions is not None and counters["decision_requests"] >= max_decisions:
            if not decision_limit_recorded:
                counters["decision_limit_reached"] += 1
                decision_limit_recorded = True
            if not drain_after_decision_limit:
                break
            counters["decision_bars_after_limit"] += 1
            continue
        if decision_selector is not None and not decision_selector(snapshot.market_time):
            counters["decision_bars_sampled_out"] += 1
            continue
        counters["decision_requests"] += 1
        for name, policy in policies.items():
            account = accounts[name]
            account_snapshot = account.snapshot(snapshot.market_time)
            actions = policy.decide(snapshot, account_snapshot, market)
            decision_id = _decision_id(
                profile.agent_name,
                snapshot.system_prompt_sha256,
                request.id,
                name,
                account_snapshot,
            )
            for sequence, action in enumerate(actions):
                if action.name in {"open_long", "open_short", "add_position"} and action.symbol in snapshot.excluded_symbols:
                    counters["action_rejected_excluded_symbol"] += 1
                    continue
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
    else:
        source_exhausted = True
    if last_market_time is not None:
        for account in accounts.values():
            account.finalize(last_market_time)
    data_stats = {
        **dict(counters),
        "errors": errors,
        "parse_error_counts": dict(sorted(parse_error_counts.items())),
        "price_quality": quality.report() if quality else {"version": LEGACY},
        "source_exhausted": source_exhausted,
        "first_request_id": first_request_id,
        "last_request_id": last_request_id,
        "first_market_at": first_market_time.isoformat() if first_market_time else None,
        "last_market_at": last_market_time.isoformat() if last_market_time else None,
        "market_duplicate_candles": market.duplicate_candles,
        "market_conflicting_candles": market.conflicting_candles,
        "max_bars_per_series": max_bars_per_series,
        "versions": dict(sorted(version_stats.items())),
    }
    return VergexCounterfactualResult(
        agent_name=profile.agent_name,
        system_prompt_sha256=(next(iter(allowed_versions)) if len(allowed_versions) == 1 else None),
        system_prompt_sha256_allowlist=tuple(sorted(allowed_versions)),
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
