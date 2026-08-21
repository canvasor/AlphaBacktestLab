from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime
from typing import Any, Iterable, Protocol

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import RollingMarketState

from .account import PortfolioAccount, PortfolioConfig, PortfolioSnapshot
from .actions import VergexAction, VergexActionError, validate_action_context
from .models import AgentProfile, VergexSnapshot
from .parser import VergexPromptError, parse_vergex_prompt


FORWARD_STATE_SCHEMA_VERSION = 1
FORWARD_REPORT_SCHEMA_VERSION = 1


class StatefulPolicy(Protocol):
    name: str

    def decide(
        self,
        snapshot: VergexSnapshot,
        account: PortfolioSnapshot,
        market: RollingMarketState,
    ) -> tuple[VergexAction, ...]: ...

    def stats(self) -> dict[str, Any]: ...

    def state_dict(self) -> dict[str, Any]: ...

    def load_state_dict(self, value: dict[str, Any]) -> None: ...


class VergexForwardSession:
    """Incrementally advance isolated shadow accounts over one captured timeline."""

    def __init__(
        self,
        *,
        profile: AgentProfile,
        policies: dict[str, StatefulPolicy],
        account_config: PortfolioConfig,
        contract: dict[str, Any],
        max_bars_per_series: int = 512,
    ) -> None:
        if set(policies) != {"code", "llm"}:
            raise ValueError("forward session requires isolated code and llm policies")
        if contract.get("agent") != profile.agent_name:
            raise ValueError("forward contract agent does not match profile")
        frozen_versions = contract.get("frozen_versions")
        if not isinstance(frozen_versions, list) or not frozen_versions:
            raise ValueError("forward contract requires frozen prompt versions")
        if not all(isinstance(value, str) and value for value in frozen_versions):
            raise ValueError("forward contract prompt versions are invalid")
        self.profile = profile
        self.policies = policies
        self.account_config = account_config
        self.contract = json.loads(_canonical_json(contract))
        self.market = RollingMarketState(
            max_bars_per_series=max_bars_per_series,
            decision_delay_minutes=profile.decision_delay_minutes,
            decision_timeframe=profile.decision_timeframe,
        )
        self.accounts = {
            name: PortfolioAccount(account_config) for name in self.policies
        }
        self.cursor: tuple[str, int] | None = None
        self.counters: Counter[str] = Counter()
        self.errors: list[dict[str, Any]] = []
        self.versions: Counter[str] = Counter()
        self.timeline_chain_sha256 = "0" * 64
        self.first_request_id: int | None = None
        self.last_request_id: int | None = None
        self.first_market_at: datetime | None = None
        self.last_market_at: datetime | None = None

    def process_batch(self, requests: Iterable[CapturedRequest]) -> int:
        processed = 0
        for request in requests:
            self.process_request(request)
            processed += 1
        return processed

    def process_request(self, request: CapturedRequest) -> None:
        cursor = (request.created_at.isoformat(), request.id)
        if self.cursor is not None and cursor <= self.cursor:
            raise ValueError("forward request cursor did not advance")
        self.counters["requests_seen"] += 1
        self.first_request_id = self.first_request_id or request.id
        self.last_request_id = request.id
        try:
            snapshot = parse_vergex_prompt(request)
        except VergexPromptError as exc:
            self.counters["parse_errors"] += 1
            if len(self.errors) < 100:
                self.errors.append(
                    {"request_id": request.id, "code": exc.code, "error": str(exc)}
                )
            self.cursor = cursor
            return

        if snapshot.system_prompt_sha256 not in self.contract["frozen_versions"]:
            raise ValueError(
                "forward prompt version is outside the frozen contract: "
                f"{snapshot.system_prompt_sha256}"
            )

        self.counters["requests_parsed"] += 1
        self.versions[snapshot.system_prompt_sha256] += 1
        self.first_market_at = self.first_market_at or snapshot.market_time
        self.last_market_at = snapshot.market_time
        self.timeline_chain_sha256 = _chain_digest(
            self.timeline_chain_sha256,
            (
                f"{request.id}\0{snapshot.market_time.isoformat()}\0"
                f"{snapshot.system_prompt_sha256}\0{snapshot.prompt_version}\n"
            ),
        )
        update = self.market.observe(snapshot, snapshot.market_time)
        self.counters["completed_bars_observed"] += len(update.completed_bars)
        for account in self.accounts.values():
            account.advance(
                completed_bars=update.completed_bars,
                mark_prices=update.mark_prices,
                as_of=snapshot.market_time,
            )
        active_symbols = set(snapshot.symbols)
        for account in self.accounts.values():
            active_symbols.update(position.symbol for position in account.positions.values())
            active_symbols.update(
                str(order.action.symbol)
                for order in account.pending_orders.values()
                if order.action.symbol
            )
        self.counters["market_series_pruned"] += self.market.retain_symbols(
            active_symbols
        )
        if not update.decision_due:
            self.counters["no_new_decision_bar"] += 1
            self.cursor = cursor
            return

        self.counters["decision_requests"] += 1
        for name in ("code", "llm"):
            policy = self.policies[name]
            account = self.accounts[name]
            account_snapshot = account.snapshot(snapshot.market_time)
            actions = policy.decide(snapshot, account_snapshot, self.market)
            decision_id = _decision_id(
                self.profile.agent_name,
                snapshot.system_prompt_sha256,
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
                        max_position_leverage=self.profile.max_position_leverage,
                        long_only=self.profile.long_only,
                    )
                except VergexActionError as exc:
                    self.counters[f"{name}_action_rejected_{exc.code}"] += 1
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
        self.cursor = cursor

    def state_dict(self) -> dict[str, Any]:
        return {
            "schema_version": FORWARD_STATE_SCHEMA_VERSION,
            "contract": self.contract,
            "cursor": (
                {"created_at": self.cursor[0], "id": self.cursor[1]}
                if self.cursor
                else None
            ),
            "session": {
                "counters": dict(self.counters),
                "errors": self.errors,
                "versions": dict(self.versions),
                "timeline_chain_sha256": self.timeline_chain_sha256,
                "first_request_id": self.first_request_id,
                "last_request_id": self.last_request_id,
                "first_market_at": self.first_market_at.isoformat()
                if self.first_market_at
                else None,
                "last_market_at": self.last_market_at.isoformat()
                if self.last_market_at
                else None,
            },
            "market": self.market.state_dict(),
            "accounts": {
                name: self.accounts[name].state_dict() for name in ("code", "llm")
            },
            "policies": {
                name: self.policies[name].state_dict() for name in ("code", "llm")
            },
        }

    def load_state_dict(self, value: dict[str, Any]) -> None:
        if value.get("schema_version") != FORWARD_STATE_SCHEMA_VERSION:
            raise ValueError("unsupported Vergex forward state")
        if value.get("contract") != self.contract:
            raise ValueError("Vergex forward state contract does not match runtime")
        cursor = value.get("cursor")
        if cursor is None:
            self.cursor = None
        elif isinstance(cursor, dict):
            self.cursor = (str(cursor["created_at"]), int(cursor["id"]))
        else:
            raise ValueError("Vergex forward cursor must be an object or null")
        session = value.get("session")
        accounts = value.get("accounts")
        policies = value.get("policies")
        market = value.get("market")
        if not all(isinstance(item, dict) for item in (session, accounts, policies, market)):
            raise ValueError("Vergex forward state sections are missing")
        if set(accounts) != {"code", "llm"} or set(policies) != {"code", "llm"}:
            raise ValueError("Vergex forward state account isolation failed")
        self.market = RollingMarketState.from_state_dict(market)
        self.accounts = {
            name: PortfolioAccount.from_state_dict(
                accounts[name], expected_config=self.account_config
            )
            for name in ("code", "llm")
        }
        for name in ("code", "llm"):
            self.policies[name].load_state_dict(policies[name])
        self.counters = _counter(session, "counters")
        self.versions = _counter(session, "versions")
        errors = session.get("errors")
        if not isinstance(errors, list):
            raise ValueError("Vergex forward errors must be a list")
        self.errors = [dict(item) for item in errors if isinstance(item, dict)][:100]
        digest = session.get("timeline_chain_sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("Vergex forward timeline digest is invalid")
        self.timeline_chain_sha256 = digest
        self.first_request_id = _optional_int(session.get("first_request_id"))
        self.last_request_id = _optional_int(session.get("last_request_id"))
        self.first_market_at = _optional_datetime(session.get("first_market_at"))
        self.last_market_at = _optional_datetime(session.get("last_market_at"))

    def report(self, *, generated_at: datetime) -> dict[str, Any]:
        prompt_gate = _prompt_data_gate(self.counters)
        policy_stats = {
            name: self.policies[name].stats() for name in ("code", "llm")
        }
        account_reports = {
            name: self.accounts[name].to_dict(include_equity_curve=False)
            for name in ("code", "llm")
        }
        observation_days = (
            (self.last_market_at - self.first_market_at).total_seconds() / 86400
            if self.first_market_at and self.last_market_at
            else 0.0
        )
        gates = {
            name: _forward_gate(
                candidate=name,
                account=account_reports[name],
                policy=policy_stats[name],
                prompt_data_gate=prompt_gate,
                observation_days=observation_days,
            )
            for name in ("code", "llm")
        }
        eligible = [name for name in ("code", "llm") if gates[name]["passed"]]
        winner = (
            max(
                eligible,
                key=lambda name: float(
                    account_reports[name]["metrics"]["total_return_pct"]
                ),
            )
            if eligible
            else None
        )
        return {
            "schema_version": FORWARD_REPORT_SCHEMA_VERSION,
            "run": {
                **self.contract,
                "engine": "vergex_forward_shadow_v1",
                "generated_at": generated_at.isoformat(),
                "mode": "forward_shadow",
                "separate_accounts": True,
                "real_order_execution": False,
            },
            "cursor": (
                {"created_at": self.cursor[0], "id": self.cursor[1]}
                if self.cursor
                else None
            ),
            "timeline_chain_sha256": self.timeline_chain_sha256,
            "data": {
                **dict(self.counters),
                "errors": self.errors,
                "versions": dict(sorted(self.versions.items())),
                "first_request_id": self.first_request_id,
                "last_request_id": self.last_request_id,
                "first_market_at": self.first_market_at.isoformat()
                if self.first_market_at
                else None,
                "last_market_at": self.last_market_at.isoformat()
                if self.last_market_at
                else None,
                "observation_days": round(observation_days, 8),
                "prompt_data_gate": prompt_gate,
                "source_db_mode": "read-only/query-only; keyset body batches <= 8",
            },
            "policies": policy_stats,
            "accounts": account_reports,
            "gates": gates,
            "selection": {
                "winner": winner,
                "eligible_candidates": eligible,
                "promotion_eligible": winner is not None,
                "deployment_allowed": False,
                "action": (
                    "manual_review_for_promotion"
                    if winner is not None
                    else "continue_forward_shadow"
                ),
            },
        }


def _prompt_data_gate(counters: Counter[str]) -> dict[str, Any]:
    seen = int(counters["requests_seen"])
    parsed = int(counters["requests_parsed"])
    ratio = parsed / seen if seen else 0.0
    checks = {"requests_present": seen > 0, "parse_ratio": ratio >= 0.98}
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "requests_seen": seen,
        "requests_parsed": parsed,
        "parse_ratio": ratio,
        "minimum_parse_ratio": 0.98,
    }


def _forward_gate(
    *,
    candidate: str,
    account: dict[str, Any],
    policy: dict[str, Any],
    prompt_data_gate: dict[str, Any],
    observation_days: float,
) -> dict[str, Any]:
    metrics = account["metrics"]
    profit_factor = metrics.get("profit_factor")
    checks = {
        "minimum_observation_days": observation_days >= 14,
        "minimum_trades": int(metrics["trade_count"]) >= 50,
        "positive_return": float(metrics["total_return_pct"]) > 0,
        "profit_factor": (
            profit_factor is None and float(metrics["net_pnl"]) > 0
        )
        or (profit_factor is not None and float(profit_factor) >= 1.1),
        "max_drawdown": float(metrics["max_drawdown_pct"]) <= 10,
        "cost_2x_positive": float(metrics["stress_2x_cost_return_pct"]) > 0,
        "prompt_market_data": prompt_data_gate["passed"] is True,
    }
    if candidate == "llm":
        valid = int(policy.get("valid_responses", 0))
        eligible = int(policy.get("provider_eligible_decisions", 0))
        checks["llm_validity"] = valid / eligible >= 0.98 if eligible else False
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "thresholds": {
            "minimum_observation_days": 14,
            "minimum_trades": 50,
            "minimum_profit_factor": 1.1,
            "maximum_drawdown_pct": 10,
            "minimum_llm_validity": 0.98 if candidate == "llm" else None,
        },
    }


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
    raw = (
        f"{agent}\0{version}\0{request_id}\0{policy_name}\0"
        f"{_canonical_json(state)}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _chain_digest(previous: str, material: str) -> str:
    return hashlib.sha256(f"{previous}\0{material}".encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _counter(value: dict[str, Any], key: str) -> Counter[str]:
    raw = value.get(key)
    if not isinstance(raw, dict):
        raise ValueError(f"Vergex forward {key} must be an object")
    result: Counter[str] = Counter()
    for name, item in raw.items():
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ValueError(f"Vergex forward {key} contains invalid counters")
        result[str(name)] = item
    return result


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Vergex forward optional integer is invalid")
    return value


def _optional_datetime(value: object) -> datetime | None:
    return datetime.fromisoformat(str(value)) if value is not None else None


__all__ = ["VergexForwardSession"]
