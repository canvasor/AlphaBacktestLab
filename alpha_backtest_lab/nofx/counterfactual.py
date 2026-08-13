from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Iterable, Protocol

import requests

from .account import AccountConfig, AccountSnapshot, OrderIntent, SimulatedAccount
from .indicators import BarFeatures, build_features
from .llm import (
    LlmDecisionError,
    LlmProviderCallBudgetExceeded,
    OpenAICompatibleProvider,
    ReplayProvider,
    decision_to_order,
    parse_decisions,
    validate_decisions,
)
from .models import NofxRequest, NofxSnapshot
from .parser import NofxPromptError, parse_nofx_prompt
from .prompt import AccountInjectionError, inject_account_state
from .strategy import NofxTrendStrategy, StrategyConfig
from .timeline import RollingMarketState


class ProviderCallBudgetExceeded(RuntimeError):
    pass


DEFAULT_COUNTERFACTUAL_SUFFIX = """Counterfactual backtest requirements:
- The account and positions in the user message are authoritative simulated state.
- Keep reasoning concise (at most 800 tokens).
- Always end with exactly one <decision> JSON array, even when every action is wait or hold.
- Every decision object must include a candidate symbol; never use an empty symbol.
- Before opening, verify reward/risk is at least 3.0 using the displayed current price."""


@dataclass(frozen=True)
class PolicyOutcome:
    orders: tuple[OrderIntent, ...] = ()


class CounterfactualPolicy(Protocol):
    name: str

    def decide(
        self,
        request: NofxRequest,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> PolicyOutcome:
        ...

    def stats(self) -> dict[str, Any]:
        ...


class CodePolicy:
    name = "code"

    def __init__(self, config: StrategyConfig | None = None) -> None:
        self.config = config or StrategyConfig()
        self.strategy = NofxTrendStrategy(self.config)
        self._counters: Counter[str] = Counter()
        self._feature_cache: dict[
            tuple[str, str],
            tuple[tuple[int, object, tuple[float, float, float, float, float]], tuple[BarFeatures, ...]],
        ] = {}

    def decide(
        self,
        request: NofxRequest,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> PolicyOutcome:
        del snapshot
        self._counters["decision_requests"] += 1
        if account.position is not None or account.pending_order is not None:
            self._counters["skipped_while_busy"] += 1
            return PolicyOutcome()
        dataset = market.to_dataset()
        feature_sets: dict[tuple[str, str], tuple[BarFeatures, ...]] = {}
        for key, candles in dataset.candles.items():
            if not candles:
                continue
            signature = (len(candles), candles[-1].timestamp, candles[-1].price_tuple())
            cached = self._feature_cache.get(key)
            if cached is None or cached[0] != signature:
                cached = (signature, build_features(candles))
                self._feature_cache[key] = cached
                self._counters["feature_series_rebuilt"] += 1
            feature_sets[key] = cached[1]
        signals = self.strategy.generate_signals_from_features(
            feature_sets,
            start=request.created_at,
            end=request.created_at + timedelta(microseconds=1),
        )
        if not signals:
            self._counters["wait"] += 1
            return PolicyOutcome()
        signal = max(signals, key=lambda item: (item.score, item.symbol))
        self._counters[f"open_{signal.side}"] += 1
        return PolicyOutcome(
            orders=(
                OrderIntent(
                    decision_at=request.created_at,
                    symbol=signal.symbol,
                    action=f"open_{signal.side}",
                    score=signal.score,
                    reason=signal.reason,
                    atr=signal.atr,
                    stop_distance_fraction=signal.stop_distance_fraction,
                    reward_risk=signal.reward_risk,
                    notional_fraction=signal.notional_fraction,
                ),
            )
        )

    def stats(self) -> dict[str, Any]:
        return dict(self._counters)


class LlmPolicy:
    name = "llm"

    def __init__(self, provider: ReplayProvider, max_provider_calls: int = 200) -> None:
        if max_provider_calls < 0:
            raise ValueError("max_provider_calls cannot be negative")
        self.provider = provider
        self.max_provider_calls = max_provider_calls
        if isinstance(provider, OpenAICompatibleProvider):
            configured_limit = provider.max_network_calls
            provider.max_network_calls = (
                max_provider_calls
                if configured_limit is None
                else min(configured_limit, max_provider_calls)
            )
        self._counters: Counter[str] = Counter()
        self._actions: Counter[str] = Counter()
        self._usage: Counter[str] = Counter()
        self._errors: list[dict[str, object]] = []

    def decide(
        self,
        request: NofxRequest,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> PolicyOutcome:
        del market
        self._counters["decision_requests"] += 1
        try:
            injected = inject_account_state(request.user_prompt, account)
            prompt_hash = hashlib.sha256(
                f"counterfactual-v1\0{request.system_prompt}\0{injected}".encode("utf-8")
            ).hexdigest()
            counterfactual_request = replace(request, user_prompt=injected, prompt_hash=prompt_hash)
            cached = isinstance(self.provider, OpenAICompatibleProvider) and self.provider.is_cached(
                counterfactual_request
            )
            if (
                isinstance(self.provider, OpenAICompatibleProvider)
                and self.provider.network_calls >= self.max_provider_calls
                and not cached
            ):
                raise ProviderCallBudgetExceeded(
                    f"provider call budget exhausted after {self.max_provider_calls} new calls"
                )
            result = self.provider.complete(counterfactual_request)
            self._counters["cache_hits" if result.cached else "provider_results"] += 1
            for key, value in result.usage.items():
                if isinstance(value, (int, float)):
                    self._usage[key] += value
            raw = parse_decisions(result.content)
            decisions, validation_errors = validate_decisions(raw, snapshot, account)
            if validation_errors:
                raise LlmDecisionError("; ".join(validation_errors))
            self._counters["valid_responses"] += 1
            orders: list[OrderIntent] = []
            for decision in decisions:
                self._actions[decision.action] += 1
                if decision.action in {"open_long", "open_short", "close_long", "close_short"}:
                    orders.append(decision_to_order(decision, request.created_at))
            return PolicyOutcome(orders=tuple(orders))
        except LlmProviderCallBudgetExceeded as exc:
            raise ProviderCallBudgetExceeded(str(exc)) from exc
        except ProviderCallBudgetExceeded:
            raise
        except (AccountInjectionError, LlmDecisionError, requests.RequestException) as exc:
            self._counters["invalid_responses"] += 1
            if len(self._errors) < 20:
                self._errors.append(
                    {
                        "request_id": request.id,
                        "created_at": request.created_at.isoformat(),
                        "error": str(exc),
                    }
                )
            return PolicyOutcome()

    def stats(self) -> dict[str, Any]:
        provider_calls = (
            self.provider.network_calls
            if isinstance(self.provider, OpenAICompatibleProvider)
            else self._counters["provider_results"]
        )
        result = {
            **dict(self._counters),
            "provider_calls": provider_calls,
            "provider": self.provider.name,
            "actions": dict(sorted(self._actions.items())),
            "usage": dict(self._usage),
            "errors": self._errors,
            "max_provider_calls": self.max_provider_calls,
        }
        if isinstance(self.provider, OpenAICompatibleProvider):
            result["logical_provider_requests"] = self.provider.logical_calls
        return result


@dataclass(frozen=True)
class CounterfactualResult:
    accounts: dict[str, SimulatedAccount]
    policy_stats: dict[str, dict[str, Any]]
    data_stats: dict[str, Any]
    stopped_reason: str | None
    stopped_at_request_id: int | None

    def to_dict(self, include_equity_curve: bool = False) -> dict[str, object]:
        return {
            "data": self.data_stats,
            "policies": self.policy_stats,
            "accounts": {
                name: account.to_dict(include_equity_curve)
                for name, account in self.accounts.items()
            },
            "stopped_reason": self.stopped_reason,
            "stopped_at_request_id": self.stopped_at_request_id,
        }


def run_counterfactual(
    requests_iter: Iterable[NofxRequest],
    policies: dict[str, CounterfactualPolicy],
    *,
    account_config: AccountConfig | None = None,
    max_bars_per_series: int = 512,
) -> CounterfactualResult:
    if not policies:
        raise ValueError("at least one policy is required")
    market = RollingMarketState(max_bars_per_series=max_bars_per_series)
    accounts = {name: SimulatedAccount(account_config) for name in policies}
    counters: Counter[str] = Counter()
    parse_errors: list[dict[str, object]] = []
    stopped_reason = None
    stopped_at_request_id = None
    last_at = None

    for request in requests_iter:
        counters["requests_seen"] += 1
        last_at = request.created_at
        try:
            snapshot = parse_nofx_prompt(request)
        except NofxPromptError as exc:
            counters["parse_errors"] += 1
            if len(parse_errors) < 20:
                parse_errors.append({"request_id": request.id, "error": str(exc)})
            continue
        counters["requests_parsed"] += 1
        update = market.observe(snapshot, request.created_at)
        account_snapshots = {
            name: account.advance(
                completed_bars=update.completed_bars,
                current_bars=update.current_bars,
                mark_prices=update.mark_prices,
                as_of=request.created_at,
            )
            for name, account in accounts.items()
        }
        if not update.decision_due:
            continue
        counters["decision_requests"] += 1
        outcomes: dict[str, PolicyOutcome] = {}
        try:
            for name, policy in policies.items():
                outcomes[name] = policy.decide(
                    request,
                    snapshot,
                    account_snapshots[name],
                    market,
                )
        except ProviderCallBudgetExceeded as exc:
            stopped_reason = str(exc)
            stopped_at_request_id = request.id
            break
        for name, outcome in outcomes.items():
            for order in outcome.orders:
                accounts[name].submit(order)

    if last_at is not None:
        for account in accounts.values():
            account.finalize(last_at)
    return CounterfactualResult(
        accounts=accounts,
        policy_stats={name: policy.stats() for name, policy in policies.items()},
        data_stats={
            **dict(counters),
            "parse_error_samples": parse_errors,
            "duplicate_candles": market.duplicate_candles,
            "conflicting_candles": market.conflicting_candles,
            "max_bars_per_series": max_bars_per_series,
        },
        stopped_reason=stopped_reason,
        stopped_at_request_id=stopped_at_request_id,
    )
