from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, replace
from datetime import timedelta, timezone
from typing import Any, Iterable, Protocol

import requests

from .account import AccountConfig, AccountSnapshot, OrderIntent, SimulatedAccount
from .compact_prompt import CompactPromptBuilder, CompactPromptConfig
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

COMPACT_SYSTEM_PROMPT = """You are a NOFX counterfactual trading policy evaluated on unseen data.

The user message is authoritative for decision time, simulated account state, positions, candidate
symbols, and market features. Ignore any account values or limits remembered from other prompts.
All `tf` and `r15` data are completed candles; only `px` is intrabar. Never infer omitted candles.

Trading rules:
- Open only when 15m and 30m trends align and 1h/4h do not materially oppose the trade.
- Confirm with EMA20/EMA50, EMA slope, MACD, RSI14, ATR14, and volume ratio. Avoid chasing an
  exhausted move. If evidence is mixed, return wait.
- Opening confidence must be at least 84. Maximum leverage is 1x for BTC/ETH and 2x for altcoins.
- The deterministic account risk manager, not you, calculates position size, stop loss, take profit,
  and risk at the future fill from completed-candle ATR and actual equity.
- Never open while a position or pending order exists.
- Manage the displayed simulated position only. Use hold when it remains valid and the matching
  close action when its thesis is invalidated.

Output the decision FIRST, before any explanation, using exactly:
<decision>[{"symbol":"...","action":"wait|hold|open_long|open_short|close_long|close_short"}]</decision>
For an open action include only numeric confidence and leverage. Do not output position_size_usd,
stop_loss, take_profit, or risk_usd. Always use a displayed candidate symbol, including wait/hold. Return at
most one open action. After the decision, optionally add one short <reasoning> paragraph under 120
tokens. Do not emit analysis before <decision>."""

COMPACT_COUNTERFACTUAL_SUFFIX = """Compact prompt contract:
- The user message contains bounded JSON features recomputed only from completed candles.
- `px` is the only intrabar value and is the decision-time current price.
- Use `tf` for multi-timeframe trend/indicator checks and `r15` for recent 15m price context.
- Never assume omitted raw candles or captured-account values.
- Emit the complete <decision> block before any explanation."""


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


class RollingFeatureCache:
    def __init__(self) -> None:
        self.rebuilds = 0
        self._cache: dict[
            tuple[str, str],
            tuple[tuple[int, object, tuple[float, float, float, float, float]], tuple[BarFeatures, ...]],
        ] = {}

    def feature_sets(self, market: RollingMarketState) -> dict[tuple[str, str], tuple[BarFeatures, ...]]:
        dataset = market.to_dataset()
        feature_sets: dict[tuple[str, str], tuple[BarFeatures, ...]] = {}
        for key, candles in dataset.candles.items():
            if not candles:
                continue
            signature = (len(candles), candles[-1].timestamp, candles[-1].price_tuple())
            cached = self._cache.get(key)
            if cached is None or cached[0] != signature:
                cached = (signature, build_features(candles))
                self._cache[key] = cached
                self.rebuilds += 1
            feature_sets[key] = cached[1]
        return feature_sets


class CodePolicy:
    name = "code"

    def __init__(
        self,
        config: StrategyConfig | None = None,
        *,
        feature_cache: RollingFeatureCache | None = None,
    ) -> None:
        self.config = config or StrategyConfig()
        self.strategy = NofxTrendStrategy(self.config)
        self._counters: Counter[str] = Counter()
        self.feature_cache = feature_cache or RollingFeatureCache()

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
        rebuilds_before = self.feature_cache.rebuilds
        feature_sets = self.feature_cache.feature_sets(market)
        self._counters["feature_series_rebuilt"] += self.feature_cache.rebuilds - rebuilds_before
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

    def __init__(
        self,
        provider: ReplayProvider,
        max_provider_calls: int = 200,
        *,
        prompt_mode: str = "full",
        max_estimated_prompt_tokens: int | None = None,
        compact_prompt_config: CompactPromptConfig | None = None,
    ) -> None:
        if max_provider_calls < 0:
            raise ValueError("max_provider_calls cannot be negative")
        if prompt_mode not in {"full", "compact"}:
            raise ValueError("prompt_mode must be 'full' or 'compact'")
        if max_estimated_prompt_tokens is not None and max_estimated_prompt_tokens < 1:
            raise ValueError("max_estimated_prompt_tokens must be positive")
        self.provider = provider
        self.max_provider_calls = max_provider_calls
        self.prompt_mode = prompt_mode
        self.managed_risk = prompt_mode == "compact"
        self.max_estimated_prompt_tokens = max_estimated_prompt_tokens
        self.compact_prompt_builder = CompactPromptBuilder(compact_prompt_config)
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
        self._decision_samples: list[dict[str, object]] = []

    def decide(
        self,
        request: NofxRequest,
        snapshot: NofxSnapshot,
        account: AccountSnapshot,
        market: RollingMarketState,
    ) -> PolicyOutcome:
        self._counters["decision_requests"] += 1
        try:
            system_prompt = (
                COMPACT_SYSTEM_PROMPT if self.prompt_mode == "compact" else request.system_prompt
            )
            injected = (
                self.compact_prompt_builder.render(snapshot, account, market)
                if self.prompt_mode == "compact"
                else inject_account_state(request.user_prompt, account)
            )
            suffix = (
                self.provider.strategy_suffix
                if isinstance(self.provider, OpenAICompatibleProvider)
                else ""
            )
            estimated_tokens = self.compact_prompt_builder.estimate_tokens(
                system_prompt, injected, suffix
            )
            self._counters["prompt_chars_total"] += len(system_prompt) + len(injected) + len(suffix)
            self._counters["estimated_prompt_tokens_total"] += estimated_tokens
            self._counters["max_estimated_prompt_tokens"] = max(
                self._counters["max_estimated_prompt_tokens"], estimated_tokens
            )
            if (
                self.max_estimated_prompt_tokens is not None
                and estimated_tokens > self.max_estimated_prompt_tokens
            ):
                raise ProviderCallBudgetExceeded(
                    "estimated prompt token budget exceeded: "
                    f"{estimated_tokens} > {self.max_estimated_prompt_tokens}"
                )
            prompt_hash = hashlib.sha256(
                f"counterfactual-v3\0{self.prompt_mode}\0{system_prompt}\0{injected}".encode(
                    "utf-8"
                )
            ).hexdigest()
            counterfactual_request = replace(
                request,
                system_prompt=system_prompt,
                user_prompt=injected,
                prompt_hash=prompt_hash,
            )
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
            finish_reason = result.usage.get("finish_reason")
            if finish_reason:
                self._counters[f"finish_reason_{finish_reason}"] += 1
            for key, value in result.usage.items():
                if isinstance(value, (int, float)):
                    self._usage[key] += value
            raw = parse_decisions(result.content)
            decisions, validation_errors = validate_decisions(
                raw,
                snapshot,
                account,
                managed_risk=self.managed_risk,
            )
            if validation_errors:
                raise LlmDecisionError("; ".join(validation_errors))
            orders: list[OrderIntent] = []
            for decision in decisions:
                if decision.action in {"open_long", "open_short", "close_long", "close_short"}:
                    latest = (
                        self.compact_prompt_builder.latest_feature(decision.symbol, "15m")
                        if self.managed_risk and decision.action.startswith("open_")
                        else None
                    )
                    orders.append(
                        decision_to_order(
                            decision,
                            request.created_at,
                            managed_risk=self.managed_risk,
                            atr=latest.atr14 if latest else None,
                        )
                    )
            self._counters["valid_responses"] += 1
            if len(self._decision_samples) < 100:
                self._decision_samples.append(
                    {
                        "request_id": request.id,
                        "created_at": request.created_at.isoformat(),
                        "decisions": [
                            {"symbol": decision.symbol, "action": decision.action}
                            for decision in decisions
                        ],
                    }
                )
            for decision in decisions:
                self._actions[decision.action] += 1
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
            "decision_samples": self._decision_samples,
            "max_provider_calls": self.max_provider_calls,
            "prompt_mode": self.prompt_mode,
            "max_estimated_prompt_tokens_limit": self.max_estimated_prompt_tokens,
            "risk_management": (
                "deterministic_account" if self.managed_risk else "model_supplied"
            ),
        }
        decisions = self._counters["decision_requests"]
        if decisions:
            result["average_prompt_chars"] = round(
                self._counters["prompt_chars_total"] / decisions, 2
            )
            result["average_estimated_prompt_tokens"] = round(
                self._counters["estimated_prompt_tokens_total"] / decisions, 2
            )
        if self.prompt_mode == "compact":
            result["compact_prompt"] = self.compact_prompt_builder.stats()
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
    account_configs: dict[str, AccountConfig] | None = None,
    max_bars_per_series: int = 512,
    max_decision_requests: int | None = None,
    decision_cadence: str = "new-15m",
) -> CounterfactualResult:
    if not policies:
        raise ValueError("at least one policy is required")
    if max_decision_requests is not None and max_decision_requests < 1:
        raise ValueError("max_decision_requests must be positive")
    if decision_cadence not in {"new-15m", "utc-daily"}:
        raise ValueError("decision_cadence must be 'new-15m' or 'utc-daily'")
    market = RollingMarketState(max_bars_per_series=max_bars_per_series)
    account_configs = account_configs or {}
    unknown_configs = set(account_configs) - set(policies)
    if unknown_configs:
        raise ValueError(f"account configs have no matching policies: {sorted(unknown_configs)}")
    accounts = {
        name: SimulatedAccount(account_configs.get(name, account_config))
        for name in policies
    }
    counters: Counter[str] = Counter()
    parse_errors: list[dict[str, object]] = []
    stopped_reason = None
    stopped_at_request_id = None
    last_at = None
    decision_request_ids_hash = hashlib.sha256()

    last_decision_day = None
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
        decision_day = None
        if decision_cadence == "utc-daily":
            observed_at = request.created_at
            decision_day = (
                observed_at.astimezone(timezone.utc).date()
                if observed_at.tzinfo is not None
                else observed_at.date()
            )
            if decision_day == last_decision_day:
                counters["decision_cadence_skips"] += 1
                continue
        if (
            max_decision_requests is not None
            and counters["decision_requests"] >= max_decision_requests
        ):
            counters["decision_limit_reached"] = 1
            break
        counters["decision_requests"] += 1
        if decision_day is not None:
            last_decision_day = decision_day
        counters["last_decision_request_id"] = request.id
        decision_request_ids_hash.update(f"{request.id}\n".encode("ascii"))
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
            "max_decision_requests": max_decision_requests,
            "decision_cadence": decision_cadence,
            "decision_request_ids_hash_algorithm": "sha256-request-id-lines-v1",
            "decision_request_ids_sha256": decision_request_ids_hash.hexdigest(),
        },
        stopped_reason=stopped_reason,
        stopped_at_request_id=stopped_at_request_id,
    )
