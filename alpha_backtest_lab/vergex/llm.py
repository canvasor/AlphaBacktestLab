from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Callable

import requests

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import RollingMarketState
from alpha_backtest_lab.nofx.indicators import build_features
from alpha_backtest_lab.nofx.llm import (
    LlmDecisionError,
    LlmProviderCallBudgetExceeded,
    OllamaCloudProvider,
)

from .account import PortfolioSnapshot
from .actions import (
    VergexAction,
    VergexActionError,
    parse_action_response,
    validate_action_context,
)
from .compact_prompt import (
    COMPACT_PROMPT_VERSION,
    CompactPromptConfig,
    VergexCompactPromptBuilder,
)
from .models import AgentProfile, VergexDecisionFocus, VergexSnapshot
from .profiles import STATIC_AUTHORIZED_SYMBOLS


VERGEX_LLM_PROTOCOL_V2 = "vergex-llm-tools-v2"
VERGEX_LLM_PROTOCOL_VERSION = "vergex-llm-tools-v3"
VERGEX_LLM_PROTOCOL_VERSIONS = (
    VERGEX_LLM_PROTOCOL_V2,
    VERGEX_LLM_PROTOCOL_VERSION,
)
VERGEX_LLM_STRATEGY_V1 = "vergex-llm-strategy-v1"
VERGEX_LLM_STRATEGY_V2 = "vergex-llm-strategy-v2"
VERGEX_LLM_STRATEGY_V3 = "vergex-llm-strategy-v3"
STATIC_FOCUS_PAYLOAD_VERSION = "vergex-static-focus-v1"
STATIC_FOCUS_REQUIRED_SOURCE_VERSION = "static-range-candidate-probe-v2"
VERGEX_LLM_STRATEGY_VERSIONS = (
    VERGEX_LLM_STRATEGY_V1,
    VERGEX_LLM_STRATEGY_V2,
    VERGEX_LLM_STRATEGY_V3,
)


@dataclass(frozen=True)
class VergexLlmConfig:
    strategy_version: str = VERGEX_LLM_STRATEGY_V1
    atr_stop_multiple: float = 1.0
    reward_risk: float = 2.0
    risk_fraction: float = 0.005
    risk_sizing_buffer: float = 0.95
    max_notional_fraction: float = 0.5
    range_lookback: int | None = None
    max_actions_per_decision: int = 3
    tool_protocol_version: str = VERGEX_LLM_PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if self.strategy_version not in VERGEX_LLM_STRATEGY_VERSIONS:
            raise ValueError(f"unsupported Vergex LLM strategy: {self.strategy_version}")
        if self.tool_protocol_version not in VERGEX_LLM_PROTOCOL_VERSIONS:
            raise ValueError(
                f"unsupported Vergex LLM tool protocol: {self.tool_protocol_version}"
            )
        if (
            self.strategy_version == VERGEX_LLM_STRATEGY_V3
            and self.tool_protocol_version != VERGEX_LLM_PROTOCOL_VERSION
        ):
            raise ValueError("Vergex LLM strategy v3 requires tool protocol v3")
        if self.range_lookback is not None and self.range_lookback < 12:
            raise ValueError("range_lookback must be at least 12")


class VergexLlmPolicy:
    name = "llm"

    def __init__(
        self,
        profile: AgentProfile,
        provider: OllamaCloudProvider,
        *,
        config: VergexLlmConfig | None = None,
        max_provider_calls: int = 200,
        max_estimated_prompt_tokens: int = 10_000,
        compact_prompt_config: CompactPromptConfig | None = None,
        halt_on_provider_budget_exhausted: bool = False,
        focus_resolver: Callable[[datetime], VergexDecisionFocus | None] | None = None,
    ) -> None:
        if max_provider_calls < 0:
            raise ValueError("max_provider_calls cannot be negative")
        if max_estimated_prompt_tokens < 1:
            raise ValueError("max_estimated_prompt_tokens must be positive")
        self.profile = profile
        self.provider = provider
        self.config_value = config or VergexLlmConfig()
        focused = self.config_value.strategy_version == VERGEX_LLM_STRATEGY_V3
        if focused and (profile.agent_name != "static" or focus_resolver is None):
            raise ValueError(
                f"{VERGEX_LLM_STRATEGY_V3} requires Static candidate focus"
            )
        if not focused and focus_resolver is not None:
            raise ValueError("candidate focus is only valid for Vergex LLM strategy v3")
        self.focus_resolver = focus_resolver
        self.max_provider_calls = max_provider_calls
        self.max_estimated_prompt_tokens = max_estimated_prompt_tokens
        self.halt_on_provider_budget_exhausted = halt_on_provider_budget_exhausted
        self.prompt_builder = VergexCompactPromptBuilder(compact_prompt_config)
        configured_limit = provider.max_network_calls
        provider.max_network_calls = (
            max_provider_calls
            if configured_limit is None
            else min(configured_limit, max_provider_calls)
        )
        self._counters: Counter[str] = Counter()
        self._usage: Counter[str] = Counter()
        self._actions: Counter[str] = Counter()
        self._errors: list[dict[str, object]] = []
        self._samples: list[dict[str, object]] = []

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]:
        self._counters["decision_requests"] += 1
        try:
            focus = self._decision_focus(snapshot)
            payload = self.prompt_builder.payload(
                snapshot, account, market, self.profile
            )
            if focus is not None:
                payload = _focused_payload(payload, account, focus)
                self._counters["focused_decisions"] += 1
            if (
                self.config_value.strategy_version == VERGEX_LLM_STRATEGY_V2
                and not account.positions
                and not account.pending_orders
                and not _v2_market_ready(payload, self.profile)
            ):
                self._counters["warmup_skips"] += 1
                return ()
            self._counters["provider_eligible_decisions"] += 1
            system_prompt = compact_system_prompt(
                self.profile, self.config_value.strategy_version
            )
            user_prompt = self.prompt_builder.render_payload(payload)
            if focus is not None:
                candidate_symbols = {focus.symbol}
            else:
                candidate_symbols = set(snapshot.symbols) - set(snapshot.excluded_symbols)
                if self.profile.agent_name == "static":
                    candidate_symbols &= STATIC_AUTHORIZED_SYMBOLS
            if self.config_value.tool_protocol_version == VERGEX_LLM_PROTOCOL_V2:
                tools = action_tools(self.profile)
            else:
                position_symbols = {position.symbol for position in account.positions}
                tools = action_tools(
                    self.profile,
                    candidate_symbols=candidate_symbols,
                    position_symbols=position_symbols,
                    allow_open=not account.positions and not account.pending_orders,
                    open_side=focus.side if focus is not None else None,
                )
            estimated = self.prompt_builder.estimate_tokens(system_prompt, user_prompt, tools)
            self._counters["estimated_prompt_tokens_total"] += estimated
            self._counters["prompt_chars_total"] += len(system_prompt) + len(user_prompt)
            self._counters["max_estimated_prompt_tokens"] = max(
                self._counters["max_estimated_prompt_tokens"], estimated
            )
            if estimated > self.max_estimated_prompt_tokens:
                raise LlmDecisionError(
                    "estimated prompt token budget exceeded: "
                    f"{estimated} > {self.max_estimated_prompt_tokens}"
                )
            raw_request = json.dumps(
                {"tools": tools}, ensure_ascii=True, separators=(",", ":"), sort_keys=True
            )
            prompt_hash = hashlib.sha256(
                (
                    f"{self.config_value.tool_protocol_version}\0{system_prompt}\0"
                    f"{user_prompt}\0{raw_request}"
                ).encode("utf-8")
            ).hexdigest()
            request = CapturedRequest(
                id=snapshot.request_id,
                created_at=snapshot.captured_at,
                request_id=f"vergex-llm-{snapshot.request_id}",
                decision_id=f"vergex-llm-{snapshot.request_id}",
                platform_name="Vergex",
                agent_name=self.profile.agent_name,
                requested_model=self.provider.model,
                endpoint="/api/chat",
                mode="counterfactual",
                market_timestamp=snapshot.market_time.isoformat(),
                prompt_hash=prompt_hash,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                raw_request_json=raw_request,
            )
            cached = self.provider.is_cached(request)
            if self.provider.network_calls >= self.max_provider_calls and not cached:
                raise LlmProviderCallBudgetExceeded(
                    f"provider call budget exhausted after {self.max_provider_calls} HTTP attempts"
                )
            result = self.provider.complete(request)
            self._counters["cache_hits" if result.cached else "provider_results"] += 1
            finish_reason = result.usage.get("finish_reason")
            if finish_reason:
                self._counters[f"finish_reason_{finish_reason}"] += 1
            for key, value in result.usage.items():
                if isinstance(value, (int, float)):
                    self._usage[key] += value
            actions = parse_action_response(result.content, managed_risk=True)
            action_limit = max(
                self.config_value.max_actions_per_decision,
                len(snapshot.symbols) + len(account.positions) + len(account.pending_orders),
            )
            if len(actions) > action_limit:
                raise VergexActionError("too_many_actions", str(len(actions)))
            if sum(action.name.startswith("open_") for action in actions) > 1:
                raise VergexActionError("too_many_opens", "at most one open action is allowed")
            managed: list[VergexAction] = []
            for action in actions:
                validate_action_context(
                    action,
                    candidate_symbols=candidate_symbols,
                    positions={
                        position.position_id: (position.symbol, position.side)
                        for position in account.positions
                    },
                    pending_order_ids={order.order_id for order in account.pending_orders},
                    max_position_leverage=self.profile.max_position_leverage,
                    long_only=self.profile.long_only,
                )
                managed.append(
                    _managed_open(action, snapshot, account, market, self.profile, self.config_value)
                    if action.name.startswith("open_")
                    else action
                )
            self._counters["valid_responses"] += 1
            for action in managed:
                self._actions[action.name] += 1
            if len(self._samples) < 100:
                sample: dict[str, object] = {
                    "request_id": snapshot.request_id,
                    "market_time": snapshot.market_time.isoformat(),
                    "actions": [action.name for action in managed],
                }
                if focus is not None:
                    sample.update(
                        {
                            "focus_symbol": focus.symbol,
                            "focus_side": focus.side,
                            "action_symbols": [action.symbol for action in managed],
                        }
                    )
                self._samples.append(sample)
            return tuple(managed)
        except LlmProviderCallBudgetExceeded as exc:
            self._counters["provider_budget_exhausted"] += 1
            self._record_error(snapshot, exc)
            if self.halt_on_provider_budget_exhausted:
                raise
            return ()
        except (LlmDecisionError, VergexActionError, requests.RequestException) as exc:
            self._counters["invalid_responses"] += 1
            self._record_error(snapshot, exc)
            return ()

    def stats(self) -> dict[str, Any]:
        provider_eligible = self._counters["provider_eligible_decisions"]
        result: dict[str, Any] = {
            **dict(self._counters),
            "provider": self.provider.name,
            "provider_calls": self.provider.network_calls,
            "logical_provider_requests": self.provider.logical_calls,
            "max_provider_calls": self.max_provider_calls,
            "max_estimated_prompt_tokens_limit": self.max_estimated_prompt_tokens,
            "actions": dict(sorted(self._actions.items())),
            "usage": dict(self._usage),
            "errors": self._errors,
            "decision_samples": self._samples,
            "compact_prompt": self.prompt_builder.stats(),
            "risk_management": (
                "deterministic_range_atr"
                if self.profile.agent_name == "static"
                else "deterministic_account_atr"
            ),
        }
        if provider_eligible:
            result["average_estimated_prompt_tokens"] = round(
                self._counters["estimated_prompt_tokens_total"] / provider_eligible,
                2,
            )
            result["average_prompt_chars"] = round(
                self._counters["prompt_chars_total"] / provider_eligible, 2
            )
        return result

    def _decision_focus(
        self, snapshot: VergexSnapshot
    ) -> VergexDecisionFocus | None:
        if self.focus_resolver is None:
            return None
        focus = self.focus_resolver(snapshot.market_time)
        if focus is None:
            raise LlmDecisionError("Static v3 candidate focus is missing")
        if (
            focus.request_id != snapshot.request_id
            or focus.market_time != snapshot.market_time
            or focus.symbol not in snapshot.symbols
            or focus.symbol in snapshot.excluded_symbols
            or focus.symbol not in STATIC_AUTHORIZED_SYMBOLS
            or focus.side not in {"long", "short"}
            or focus.source_version != STATIC_FOCUS_REQUIRED_SOURCE_VERSION
            or not math.isfinite(focus.edge_depth)
            or focus.edge_depth < 0
        ):
            raise LlmDecisionError("Static v3 candidate focus does not match current request")
        return focus

    def config(self) -> dict[str, Any]:
        result = {
            "prompt_version": COMPACT_PROMPT_VERSION,
            "strategy_version": self.config_value.strategy_version,
            "no_call_warmup": self.config_value.strategy_version
            == VERGEX_LLM_STRATEGY_V2,
            "tool_protocol_version": self.config_value.tool_protocol_version,
            "atr_stop_multiple": self.config_value.atr_stop_multiple,
            "reward_risk": self.config_value.reward_risk,
            "risk_fraction": self.config_value.risk_fraction,
            "risk_sizing_buffer": self.config_value.risk_sizing_buffer,
            "max_notional_fraction": self.config_value.max_notional_fraction,
        }
        if self.config_value.tool_protocol_version == VERGEX_LLM_PROTOCOL_VERSION:
            result.update(
                {
                    "research_focus_version": (
                        STATIC_FOCUS_PAYLOAD_VERSION
                        if self.config_value.strategy_version
                        == VERGEX_LLM_STRATEGY_V3
                        else None
                    ),
                    "research_focus_source_version": (
                        STATIC_FOCUS_REQUIRED_SOURCE_VERSION
                        if self.config_value.strategy_version
                        == VERGEX_LLM_STRATEGY_V3
                        else None
                    ),
                    "range_lookback": self.config_value.range_lookback,
                }
            )
        return result

    def state_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "config": self.config(),
            "max_provider_calls": self.max_provider_calls,
            "max_estimated_prompt_tokens": self.max_estimated_prompt_tokens,
            "halt_on_provider_budget_exhausted": self.halt_on_provider_budget_exhausted,
            "counters": dict(self._counters),
            "usage": dict(self._usage),
            "actions": dict(self._actions),
            "errors": list(self._errors),
            "samples": list(self._samples),
            "prompt_builder": self.prompt_builder.state_dict(),
            "provider": {
                "name": self.provider.name,
                "model": self.provider.model,
                "logical_calls": self.provider.logical_calls,
                "network_calls": self.provider.network_calls,
            },
        }

    def load_state_dict(self, value: dict[str, Any]) -> None:
        provider = value.get("provider")
        if (
            value.get("schema_version") != 1
            or value.get("config") != self.config()
            or value.get("max_provider_calls") != self.max_provider_calls
            or value.get("max_estimated_prompt_tokens")
            != self.max_estimated_prompt_tokens
            or value.get("halt_on_provider_budget_exhausted")
            is not self.halt_on_provider_budget_exhausted
            or not isinstance(provider, dict)
            or provider.get("name") != self.provider.name
            or provider.get("model") != self.provider.model
        ):
            raise ValueError("Vergex LLM policy state does not match runtime config")
        self._counters = _counter_state(value, "counters")
        self._usage = _counter_state(value, "usage")
        self._actions = _counter_state(value, "actions")
        errors = value.get("errors")
        samples = value.get("samples")
        if not isinstance(errors, list) or not isinstance(samples, list):
            raise ValueError("Vergex LLM policy samples must be lists")
        self._errors = [dict(item) for item in errors if isinstance(item, dict)][:20]
        self._samples = [dict(item) for item in samples if isinstance(item, dict)][:100]
        prompt_builder = value.get("prompt_builder")
        if not isinstance(prompt_builder, dict):
            raise ValueError("Vergex compact prompt state is missing")
        self.prompt_builder.load_state_dict(prompt_builder)
        logical_calls = provider.get("logical_calls")
        network_calls = provider.get("network_calls")
        if (
            isinstance(logical_calls, bool)
            or not isinstance(logical_calls, int)
            or logical_calls < 0
            or isinstance(network_calls, bool)
            or not isinstance(network_calls, int)
            or network_calls < 0
            or network_calls > self.max_provider_calls
        ):
            raise ValueError("Vergex LLM provider counter state is invalid")
        self.provider.logical_calls = logical_calls
        self.provider.network_calls = network_calls

    def _record_error(self, snapshot: VergexSnapshot, exc: Exception) -> None:
        code = exc.code if isinstance(exc, VergexActionError) else type(exc).__name__
        self._counters[f"error_code_{code}"] += 1
        if len(self._errors) < 20:
            self._errors.append(
                {
                    "request_id": snapshot.request_id,
                    "market_time": snapshot.market_time.isoformat(),
                    "error": str(exc),
                }
            )


def _focused_payload(
    payload: dict[str, Any],
    account: PortfolioSnapshot,
    focus: VergexDecisionFocus,
) -> dict[str, Any]:
    symbols = payload.get("symbols")
    focused = symbols.get(focus.symbol) if isinstance(symbols, dict) else None
    if not isinstance(focused, dict) or focused.get("eligible") is not True:
        raise LlmDecisionError("Static v3 focus symbol is not prompt-eligible")
    managed_symbols = {position.symbol for position in account.positions}
    managed_symbols.update(
        str(order.action.symbol)
        for order in account.pending_orders
        if order.action.symbol is not None
    )
    included = {focus.symbol, *managed_symbols}
    filtered: dict[str, Any] = {}
    for symbol in sorted(included):
        value = symbols.get(symbol)
        if not isinstance(value, dict):
            continue
        item = dict(value)
        item["eligible"] = symbol == focus.symbol
        filtered[symbol] = item
    return {
        **payload,
        "research_focus": {
            "v": STATIC_FOCUS_PAYLOAD_VERSION,
            "symbol": focus.symbol,
            "side": focus.side,
            "evidence": list(focus.evidence),
            "edge_depth": focus.edge_depth,
            "source_version": focus.source_version,
        },
        "symbols": filtered,
    }


def compact_system_prompt(
    profile: AgentProfile,
    strategy_version: str = VERGEX_LLM_STRATEGY_V1,
) -> str:
    if strategy_version not in VERGEX_LLM_STRATEGY_VERSIONS:
        raise ValueError(f"unsupported Vergex LLM strategy: {strategy_version}")
    if strategy_version == VERGEX_LLM_STRATEGY_V3:
        return _v3_system_prompt(profile)
    if strategy_version == VERGEX_LLM_STRATEGY_V2:
        return _v2_system_prompt(profile)
    if profile.agent_name == "ai500":
        strategy = (
            "Trade exhaustion reversals only when at least two independent signals agree across "
            "15m, 1h and 4h: RSI extreme/reversal, high-volume rejection wick, Bollinger re-entry, "
            "or positioning/netflow divergence. Long and short are allowed."
        )
    elif profile.agent_name == "Nexus":
        strategy = (
            "Trade long-only trend continuation. Require a bullish completed candle, price above "
            "a rising EMA20, and no material 15m/1h trend conflict. Never open short."
        )
    elif profile.agent_name == "hugeincrease":
        strategy = (
            "First classify the 1h market as trend or range. In a trend, trade only a 15m pullback "
            "in the 1h direction after 5m momentum resumes; never chase an extended move or fade "
            "the trend. In a range, trade only a confirmed reversal at a range edge and never at "
            "the midpoint. Apply every rule symmetrically to long and short. Candidate presence is "
            "an upstream filter, not proof that price must continue rising."
        )
    elif profile.agent_name == "highoi":
        strategy = (
            "Trade only completed-candle trend pullbacks: establish the 1h trend, require a 15m "
            "pullback that holds the trend, then require 5m momentum to resume. `signal_flow` is "
            "the captured Netflow Top value in USD and is a directional upstream filter: positive "
            "flow permits only a long and negative flow permits only a short. Missing, weak or "
            "price-conflicting flow means watch. Open-interest changes, when present, are optional "
            "confirmation and must never override price trend. Apply the price rules symmetrically."
        )
    elif profile.agent_name == "static":
        strategy = (
            "Trade range-edge reversals only in ETH, BNB, SOL, HYPE and ZEC quote pairs marked "
            "eligible. Use `range.windows` to confirm a stable 12-48 bar 1h range; require tangled "
            "1h/4h EMA20 and EMA50 plus flat EMA slope, and prefer contracting `range.atr_ratio`. "
            "A long is permitted only in the lower 25% of a valid range after at least two of: "
            "15m lower rejection wick or bullish engulfing, RSI below 35 turning up, negative MACD "
            "becoming less negative, or positive captured netflow. A short mirrors these rules in "
            "the upper 25%, using RSI above 65 turning down, weakening positive MACD, an upper "
            "rejection, or rising OI while price stalls. Never enter near the midpoint or after a "
            "completed 1h range break; missing or conflicting range evidence means watch. Return "
            "exactly one tool call per decision. When watching, choose only the single most "
            "relevant eligible symbol instead of emitting one watch call for every symbol."
        )
    else:
        raise ValueError(f"unsupported Vergex LLM profile: {profile.agent_name}")
    return (
        "You are a Vergex counterfactual trading policy evaluated on frozen unseen data. "
        "The user JSON is authoritative for time, simulated account, positions, orders and market. "
        "Use only eligible symbols and completed-candle indicators. "
        f"{strategy} "
        "When evidence is weak call watch. When a displayed position remains valid call hold; "
        "otherwise call close_position with its exact id. For an entry call exactly one open tool. "
        "Only `symbols` entries with `eligible:true` are entry/watch candidates; an account order "
        "does not make its symbol eligible. If a pending-order symbol is omitted from `symbols`, "
        "do not call a symbol action for it. "
        "Position size, stop and target are set by deterministic risk controls after your decision. "
        "Return tool calls only and never invent symbols, position ids or order ids."
    )


def _v2_system_prompt(profile: AgentProfile) -> str:
    if profile.agent_name == "ai500":
        strategy = (
            "Use a symmetric regime-first trend policy, applying identical mirrored rules to longs "
            "and shorts. An entry is eligible only when 15m, 1h and 4h `tf` objects are all present "
            "with EMA20, EMA50, EMA slope, MACD and RSI. For a long, require both 4h and 1h closes "
            "above EMA20, EMA20 above EMA50, positive 1h EMA slope, then require 15m close above "
            "EMA20, positive MACD and RSI from 45 through 70. For a short, mirror every comparison: "
            "both higher-timeframe closes below EMA20, EMA20 below EMA50, negative 1h EMA slope, "
            "then 15m close below EMA20, negative MACD and RSI from 30 through 55. Treat missing, "
            "borderline or conflicting evidence as no entry. Use score, funding, open interest and "
            "netflow only as tie-breakers after the complete price-trend setup passes; never let them "
            "override it. Do not trade exhaustion reversals or counter-trend mean reversion."
        )
    elif profile.agent_name == "Nexus":
        strategy = (
            "Use a long-only regime-first trend policy. An entry is eligible only when 5m, 15m and "
            "1h `tf` objects are all present with EMA20, EMA50, EMA slope, MACD and RSI. Require the "
            "1h and 15m closes above EMA20, EMA20 above EMA50 and positive EMA slope, followed by a "
            "5m close above EMA20 with positive MACD and RSI from 45 through 70. Treat missing, "
            "borderline or conflicting evidence as no entry. Never open short or counter-trend."
        )
    else:
        raise ValueError(
            f"{VERGEX_LLM_STRATEGY_V2} is not defined for {profile.agent_name}"
        )
    return (
        "You are a Vergex counterfactual trading policy evaluated on development or frozen unseen "
        "data. The user JSON is authoritative for time, simulated account, positions, orders and "
        "market. Use only eligible symbols and completed-candle indicators. "
        f"{strategy} "
        "If any position or pending order is displayed, do not open another position. Hold an "
        "existing position while its 1h regime still agrees with its side; close it only after the "
        "1h close crosses EMA20 against the side or the required 1h indicators become unavailable. "
        "When only a pending order is displayed, call watch and wait for execution or expiry. When "
        "flat with no pending order, rank all eligible symbols and open at most one strongest "
        "complete setup; otherwise call watch for one displayed eligible symbol. Return exactly one "
        "tool call. Position size, stop and target are set by deterministic risk controls after your "
        "decision. Never invent symbols, position ids or order ids."
    )


def _v3_system_prompt(profile: AgentProfile) -> str:
    if profile.agent_name != "static":
        raise ValueError(
            f"{VERGEX_LLM_STRATEGY_V3} is not defined for {profile.agent_name}"
        )
    return (
        "You are a Vergex Static counterfactual policy evaluated only in isolated development "
        "research. The user JSON is authoritative for time, simulated account, positions, orders "
        "and completed-candle market data. `research_focus` is a deterministic current-and-past "
        "market hypothesis, not proof of a trade. When the account is flat with no pending order, "
        "evaluate only `research_focus.symbol` and only its proposed `research_focus.side`. Verify "
        "the hypothesis independently from that symbol's `range`, `tf`, `recent`, netflow and OI "
        "data. Do not rank another symbol and do not reverse the proposed side. Open only when the "
        "full Static range-edge rules pass: stable 12-48 bar 1h ranges without a completed break; "
        "tangled, flat 1h and 4h EMA20/EMA50; price in the proposed lower or upper 25 percent edge; "
        "and at least two matching reversal confirmations from 15m candle structure, RSI turn, "
        "MACD improvement, netflow or OI-price stall. ATR contraction is preferred, not required. "
        "If any condition is missing, borderline or conflicting, call watch for the focused symbol. "
        "If a position or pending order exists, manage it before the research hypothesis: do not "
        "open another position, hold while the range thesis remains valid, and close only when the "
        "range thesis breaks. Return exactly one tool call. Position size, stop and target are set "
        "by deterministic risk controls. Never invent symbols, position ids or order ids."
    )


def _v2_market_ready(payload: dict[str, Any], profile: AgentProfile) -> bool:
    required_fields = ("ema20", "ema50", "ema_slope_pct", "macd", "rsi14")
    symbols = payload.get("symbols", {})
    if not isinstance(symbols, dict):
        return False
    for value in symbols.values():
        if not isinstance(value, dict) or value.get("eligible") is not True:
            continue
        frames = value.get("tf")
        if not isinstance(frames, dict):
            continue
        if all(
            isinstance(frames.get(timeframe), dict)
            and all(frames[timeframe].get(field) is not None for field in required_fields)
            for timeframe in profile.required_timeframes
        ):
            return True
    return False


def action_tools(
    profile: AgentProfile,
    *,
    candidate_symbols: set[str] | frozenset[str] | None = None,
    position_symbols: set[str] | frozenset[str] | None = None,
    allow_open: bool = True,
    open_side: str | None = None,
) -> list[dict[str, Any]]:
    if open_side not in {None, "long", "short"}:
        raise ValueError(f"unsupported open side: {open_side}")
    candidate_values = _normalized_symbols(candidate_symbols)
    managed_values = _normalized_symbols(
        None
        if candidate_symbols is None and position_symbols is None
        else set(candidate_symbols or ()) | set(position_symbols or ())
    )
    candidate_symbol = {
        "symbol": _symbol_schema(candidate_values, "Exact eligible symbol")
    }
    managed_symbol = {
        "symbol": _symbol_schema(
            managed_values, "Exact eligible or existing-position symbol"
        )
    }
    side = {"side": {"type": "string", "enum": ["LONG", "SHORT"]}}
    tools = [
        _tool("watch", "Do not trade this decision.", candidate_symbol, ["symbol"]),
        _tool(
            "hold",
            "Keep an existing position unchanged.",
            {**managed_symbol, **side},
            ["symbol", "side"],
        ),
    ]
    if allow_open and open_side != "short":
        tools.append(
            _tool(
                "open_long",
                "Open one managed-risk long position.",
                {
                    **candidate_symbol,
                    "leverage": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": int(profile.max_position_leverage),
                    },
                },
                ["symbol", "leverage"],
            )
        )
    if allow_open and not profile.long_only and open_side != "long":
        tools.append(
            _tool(
                "open_short",
                "Open one managed-risk short position.",
                {
                    **candidate_symbol,
                    "leverage": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": int(profile.max_position_leverage),
                    },
                },
                ["symbol", "leverage"],
            )
        )
    tools.append(
        _tool(
            "close_position",
            "Close an existing position completely.",
            {
                **managed_symbol,
                **side,
                "position_id": {"type": "string"},
            },
            ["symbol", "side", "position_id"],
        )
    )
    return tools


def _normalized_symbols(
    symbols: set[str] | frozenset[str] | None,
) -> list[str] | None:
    if symbols is None:
        return None
    return sorted({str(symbol).upper() for symbol in symbols})


def _symbol_schema(values: list[str] | None, description: str) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "description": description}
    if values:
        schema["enum"] = values
    return schema


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
                "required": required,
            },
        },
    }


def _managed_open(
    action: VergexAction,
    snapshot: VergexSnapshot,
    account: PortfolioSnapshot,
    market: RollingMarketState,
    profile: AgentProfile,
    config: VergexLlmConfig,
) -> VergexAction:
    source = snapshot.symbols.get(str(action.symbol))
    price = source.current_price if source else None
    features = build_features(
        market.to_dataset().series(str(action.symbol), profile.decision_timeframe)
    )
    atr = features[-1].atr14 if features else None
    if price is None or price <= 0 or atr is None or not math.isfinite(atr) or atr <= 0:
        raise VergexActionError("managed_risk_unavailable", str(action.symbol))
    distance = atr * config.atr_stop_multiple
    if profile.agent_name == "static":
        bars = market.to_dataset().series(str(action.symbol), "1h")
        lookback = config.range_lookback or 24
        if len(bars) < lookback:
            raise VergexActionError("managed_risk_unavailable", "static_range")
        recent = bars[-lookback:]
        range_low = min(candle.low for candle in recent)
        range_high = max(candle.high for candle in recent)
        midpoint = (range_low + range_high) / 2
        if action.name == "open_long":
            stop = range_low - distance
            target = midpoint
            risk_distance = price - stop
            reward_distance = target - price
        else:
            stop = range_high + distance
            target = midpoint
            risk_distance = stop - price
            reward_distance = price - target
        if (
            not range_low <= price <= range_high
            or risk_distance <= 0
            or reward_distance / risk_distance < config.reward_risk
        ):
            raise VergexActionError("managed_risk_unavailable", "static_range_rr")
    else:
        risk_distance = distance
        if action.name == "open_long":
            stop = price - distance
            target = price + distance * config.reward_risk
        else:
            stop = price + distance
            target = price - distance * config.reward_risk
    quantity = min(
        account.equity
        * config.risk_fraction
        * config.risk_sizing_buffer
        / risk_distance,
        account.equity * config.max_notional_fraction / price,
    )
    if target <= 0 or stop <= 0 or quantity <= 0 or not math.isfinite(quantity):
        raise VergexActionError("managed_risk_unavailable", "quantity")
    return replace(
        action,
        quantity=quantity,
        quantity_type="COINS",
        leverage=min(float(action.leverage or 1.0), profile.max_position_leverage),
        price=None,
        stop_loss=stop,
        take_profit=target,
        take_profit_fraction=1.0,
    )


def _counter_state(value: dict[str, Any], key: str) -> Counter[str]:
    raw = value.get(key)
    if not isinstance(raw, dict):
        raise ValueError(f"Vergex LLM policy {key} must be an object")
    parsed: dict[str, int | float] = {}
    for name, item in raw.items():
        if isinstance(item, bool) or not isinstance(item, (int, float)) or item < 0:
            raise ValueError(f"Vergex LLM policy {key} contains invalid counters")
        parsed[str(name)] = item
    return Counter(parsed)
