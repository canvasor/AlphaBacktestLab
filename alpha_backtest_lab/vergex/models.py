from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from alpha_backtest_lab.market import SymbolMarketSnapshot


@dataclass(frozen=True)
class FormingPeriod:
    symbol: str
    timeframe: str
    start: datetime
    end: datetime
    current_price: float


@dataclass(frozen=True)
class VergexSymbolSnapshot(SymbolMarketSnapshot):
    ai500_score: float | None = None
    min_order_notional: float | None = None
    min_order_quantity: float | None = None
    forming_periods: dict[str, FormingPeriod] = field(default_factory=dict)


@dataclass(frozen=True)
class VergexSnapshot:
    request_id: int
    captured_at: datetime
    market_time: datetime
    agent_name: str
    account: dict[str, float | str]
    performance: dict[str, float | str]
    positions: tuple[dict[str, str], ...]
    open_orders: tuple[dict[str, str], ...]
    symbols: dict[str, VergexSymbolSnapshot]
    excluded_symbols: frozenset[str]
    system_prompt_sha256: str
    strategy_rule_sha256: str
    tools_schema_sha256: str | None

    @property
    def prompt_version(self) -> str:
        tools = self.tools_schema_sha256[:12] if self.tools_schema_sha256 else "plain"
        return f"{self.system_prompt_sha256[:12]}:{tools}"


@dataclass(frozen=True)
class VergexDecisionFocus:
    request_id: int
    market_time: datetime
    symbol: str
    side: str
    evidence: tuple[str, ...]
    edge_depth: float
    source_version: str


@dataclass(frozen=True)
class AgentProfile:
    agent_name: str
    decision_timeframe: str
    required_timeframes: tuple[str, ...]
    max_position_leverage: float
    max_account_leverage: float
    decision_delay_minutes: int
    long_only: bool
    strategy_name: str
    metadata: dict[str, Any] = field(default_factory=dict)
