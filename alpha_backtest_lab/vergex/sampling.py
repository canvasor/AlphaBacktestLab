from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import Candle, MarketDataset, RollingMarketState

from .models import AgentProfile, VergexSnapshot
from .parser import VergexPromptError, parse_vergex_prompt
from .profiles import STATIC_AUTHORIZED_SYMBOLS
from .strategy import StaticRangeStrategyConfig


STATIC_CANDIDATE_PROBE_VERSION = "static-range-candidate-probe-v1"


@dataclass(frozen=True)
class StaticCandidateSample:
    stratum: int
    request_id: int
    market_time: datetime
    symbol: str
    side: str
    evidence: tuple[str, ...] = ()
    edge_depth: float = 0.0


class StaticCandidateDecisionSelector:
    """Select at most one range-edge candidate per development-time stratum."""

    def __init__(
        self,
        samples: tuple[StaticCandidateSample, ...],
        *,
        requested_decisions: int,
        probe_config: StaticRangeStrategyConfig,
        source_scan: dict[str, int],
    ) -> None:
        self.samples = samples
        self.requested_decisions = requested_decisions
        self.probe_config = probe_config
        self.source_scan = source_scan
        self._selected_times = {sample.market_time for sample in samples}
        self._matched_times: set[datetime] = set()

    @classmethod
    def from_requests(
        cls,
        requests: Iterable[CapturedRequest],
        *,
        start: str,
        end: str,
        sample_count: int,
        allowed_system_prompt_sha256: tuple[str, ...],
        profile: AgentProfile,
        strategy_config: StaticRangeStrategyConfig,
        max_bars_per_series: int,
    ) -> "StaticCandidateDecisionSelector":
        if profile.agent_name != "static":
            raise ValueError("Static candidate sampling requires the static profile")
        allowed_versions = frozenset(allowed_system_prompt_sha256)
        if not allowed_versions:
            raise ValueError("Static candidate sampling requires frozen prompt versions")
        probe_config = static_candidate_probe_config(strategy_config)
        market = RollingMarketState(
            max_bars_per_series=max_bars_per_series,
            decision_delay_minutes=profile.decision_delay_minutes,
            decision_timeframe=profile.decision_timeframe,
        )
        counters: Counter[str] = Counter()

        def candidates() -> Iterable[StaticCandidateSample]:
            for request in requests:
                counters["requests_seen"] += 1
                try:
                    snapshot = parse_vergex_prompt(request)
                except VergexPromptError:
                    counters["parse_errors"] += 1
                    continue
                if snapshot.system_prompt_sha256 not in allowed_versions:
                    counters["version_skipped"] += 1
                    continue
                counters["requests_parsed"] += 1
                update = market.observe(snapshot, snapshot.market_time)
                counters["completed_bars_observed"] += len(update.completed_bars)
                if not update.decision_due:
                    continue
                counters["decision_bars_observed"] += 1
                candidate = _static_candidate(snapshot, market.to_dataset(), probe_config)
                if candidate is None:
                    continue
                symbol, side, evidence, edge_depth = candidate
                counters["candidate_decision_bars"] += 1
                yield StaticCandidateSample(
                    stratum=-1,
                    request_id=snapshot.request_id,
                    market_time=snapshot.market_time,
                    symbol=symbol,
                    side=side,
                    evidence=evidence,
                    edge_depth=edge_depth,
                )

        selector = cls.from_candidates(
            candidates(),
            start=start,
            end=end,
            sample_count=sample_count,
            probe_config=probe_config,
            source_scan=counters,
        )
        return selector

    @classmethod
    def from_candidates(
        cls,
        candidates: Iterable[StaticCandidateSample],
        *,
        start: str,
        end: str,
        sample_count: int,
        probe_config: StaticRangeStrategyConfig | None = None,
        source_scan: dict[str, int] | Counter[str] | None = None,
    ) -> "StaticCandidateDecisionSelector":
        start_at = datetime.fromisoformat(start)
        end_at = datetime.fromisoformat(end)
        if sample_count < 1 or end_at <= start_at:
            raise ValueError("candidate sampling requires a positive window and sample count")
        step = (end_at - start_at) / sample_count
        selected: list[tuple[float, StaticCandidateSample] | None] = [None] * sample_count
        for candidate in candidates:
            if candidate.market_time < start_at or candidate.market_time >= end_at:
                continue
            index = min(
                int((candidate.market_time - start_at) / step),
                sample_count - 1,
            )
            midpoint = start_at + step * index + step / 2
            ranked = (
                abs((candidate.market_time - midpoint).total_seconds()),
                candidate.request_id,
                candidate.symbol,
                candidate.side,
            )
            existing = selected[index]
            if existing is None or ranked < (
                existing[0],
                existing[1].request_id,
                existing[1].symbol,
                existing[1].side,
            ):
                selected[index] = (
                    ranked[0],
                    replace(candidate, stratum=index),
                )
        samples = tuple(item[1] for item in selected if item is not None)
        return cls(
            samples,
            requested_decisions=sample_count,
            probe_config=probe_config or StaticRangeStrategyConfig(),
            source_scan={str(key): int(value) for key, value in (source_scan or {}).items()},
        )

    def __call__(self, market_time: datetime) -> bool:
        if market_time not in self._selected_times or market_time in self._matched_times:
            return False
        self._matched_times.add(market_time)
        return True

    def report(self) -> dict[str, object]:
        return {
            "mode": "static_candidate_stratified_development",
            "probe_version": STATIC_CANDIDATE_PROBE_VERSION,
            "probe_scope": "market_only_no_account_or_orders",
            "selection": "closest_candidate_to_each_development_stratum_midpoint",
            "selection_lookahead": "development_stratum_only; research_only",
            "requested_decisions": self.requested_decisions,
            "selected_decisions": len(self.samples),
            "empty_strata": self.requested_decisions - len(self.samples),
            "matched_decisions": len(self._matched_times),
            "source_scan": dict(self.source_scan),
            "probe_parameters": {
                "range_lookback": self.probe_config.range_lookback,
                "range_edge_fraction": self.probe_config.range_edge_fraction,
                "wick_body_ratio": self.probe_config.wick_body_ratio,
                "atr_period": 14,
                "stop_atr_buffer": self.probe_config.stop_atr_buffer,
                "minimum_reward_risk": self.probe_config.minimum_reward_risk,
                "evidence_sources": [
                    "15m_rejection_or_engulfing",
                    "captured_institution_netflow",
                    "captured_open_interest_change",
                ],
            },
            "selected": [
                {
                    "stratum": sample.stratum,
                    "request_id": sample.request_id,
                    "market_time": sample.market_time.isoformat(),
                    "symbol": sample.symbol,
                    "side": sample.side,
                    "evidence": list(sample.evidence),
                    "edge_depth": sample.edge_depth,
                }
                for sample in self.samples
            ],
        }


def static_candidate_probe_config(
    frozen: StaticRangeStrategyConfig,
) -> StaticRangeStrategyConfig:
    """Relax only the range-edge and candle filters used by the cheap probe."""

    return replace(
        frozen,
        range_edge_fraction=max(frozen.range_edge_fraction, 0.25),
        wick_body_ratio=min(frozen.wick_body_ratio, 2.0),
    )


def _static_candidate(
    snapshot: VergexSnapshot,
    dataset: MarketDataset,
    config: StaticRangeStrategyConfig,
) -> tuple[str, str, tuple[str, ...], float] | None:
    candidates: list[tuple[int, float, str, str, tuple[str, ...]]] = []
    for symbol in sorted(snapshot.symbols):
        if symbol not in STATIC_AUTHORIZED_SYMBOLS or symbol in snapshot.excluded_symbols:
            continue
        source = snapshot.symbols[symbol]
        price = source.current_price
        fifteen = dataset.series(symbol, "15m")
        hourly = dataset.series(symbol, "1h")
        if price is None or len(fifteen) < 15 or len(hourly) < config.range_lookback:
            continue
        recent_hourly = hourly[-config.range_lookback :]
        range_low = min(candle.low for candle in recent_hourly)
        range_high = max(candle.high for candle in recent_hourly)
        width = range_high - range_low
        if width <= 0 or not range_low <= price <= range_high:
            continue
        lower_edge = range_low + width * config.range_edge_fraction
        upper_edge = range_high - width * config.range_edge_fraction
        if price <= lower_edge:
            side = "long"
            edge_depth = (lower_edge - price) / width
        elif price >= upper_edge:
            side = "short"
            edge_depth = (price - upper_edge) / width
        else:
            continue
        evidence = _cheap_reversal_evidence(source.metadata, fifteen[-2], fifteen[-1], side, config)
        if not evidence or not _approximate_range_rr(
            fifteen,
            price=price,
            range_low=range_low,
            range_high=range_high,
            side=side,
            config=config,
        ):
            continue
        candidates.append((len(evidence), edge_depth, symbol, side, evidence))
    if not candidates:
        return None
    _evidence_count, edge_depth, symbol, side, evidence = max(candidates)
    return symbol, side, evidence, edge_depth


def _cheap_reversal_evidence(
    metadata: dict[str, object],
    previous: Candle,
    current: Candle,
    side: str,
    config: StaticRangeStrategyConfig,
) -> tuple[str, ...]:
    prior_open = previous.open
    prior_close = previous.close
    candle_open = current.open
    candle_close = current.close
    candle_high = current.high
    candle_low = current.low
    body = max(abs(candle_close - candle_open), candle_close * 1e-9)
    evidence: list[str] = []
    if side == "long":
        bullish_engulf = (
            prior_close < prior_open
            and candle_close > candle_open
            and candle_open <= prior_close
            and candle_close >= prior_open
        )
        if (min(candle_open, candle_close) - candle_low) / body >= config.wick_body_ratio:
            evidence.append("lower_rejection")
        elif bullish_engulf:
            evidence.append("bullish_engulf")
        flows = metadata.get("institution_netflow")
        if isinstance(flows, dict) and any(
            isinstance(value, (int, float)) and value > 0 for value in flows.values()
        ):
            evidence.append("positive_netflow")
    else:
        bearish_engulf = (
            prior_close > prior_open
            and candle_close < candle_open
            and candle_open >= prior_close
            and candle_close <= prior_open
        )
        if (candle_high - max(candle_open, candle_close)) / body >= config.wick_body_ratio:
            evidence.append("upper_rejection")
        elif bearish_engulf:
            evidence.append("bearish_engulf")
        oi_changes = metadata.get("open_interest_changes_pct")
        if (
            isinstance(oi_changes, dict)
            and any(
                isinstance(value, (int, float)) and value > 0
                for value in oi_changes.values()
            )
            and candle_close <= prior_close
        ):
            evidence.append("rising_oi_price_stall")
    return tuple(evidence)


def _approximate_range_rr(
    fifteen: tuple[Candle, ...],
    *,
    price: float,
    range_low: float,
    range_high: float,
    side: str,
    config: StaticRangeStrategyConfig,
) -> bool:
    recent = fifteen[-15:]
    true_ranges = [
        max(
            current.high - current.low,
            abs(current.high - previous.close),
            abs(current.low - previous.close),
        )
        for previous, current in zip(recent, recent[1:])
    ]
    if not true_ranges:
        return False
    atr = sum(true_ranges) / len(true_ranges)
    midpoint = (range_low + range_high) / 2
    if side == "long":
        risk = price - (range_low - atr * config.stop_atr_buffer)
        reward = midpoint - price
    else:
        risk = range_high + atr * config.stop_atr_buffer - price
        reward = price - midpoint
    return risk > 0 and reward > 0 and reward / risk >= config.minimum_reward_risk
