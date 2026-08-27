from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable

from alpha_backtest_lab.capture import CapturedRequest
from alpha_backtest_lab.market import Candle, MarketDataset, RollingMarketState
from alpha_backtest_lab.nofx.indicators import BarFeatures, build_features

from .models import AgentProfile, VergexDecisionFocus, VergexSnapshot
from .parser import VergexPromptError, parse_vergex_prompt
from .profiles import STATIC_AUTHORIZED_SYMBOLS
from .strategy import StaticRangeStrategyConfig


STATIC_CANDIDATE_PROBE_V1_VERSION = "static-range-candidate-probe-v1"
STATIC_CANDIDATE_PROBE_V2_VERSION = "static-range-candidate-probe-v2"
STATIC_CANDIDATE_PROBE_VERSION = STATIC_CANDIDATE_PROBE_V1_VERSION
STATIC_CANDIDATE_PROBE_VERSIONS = (
    STATIC_CANDIDATE_PROBE_V1_VERSION,
    STATIC_CANDIDATE_PROBE_V2_VERSION,
)
STATIC_CANDIDATE_SELECTION_STRATIFIED = "time-stratified"
STATIC_CANDIDATE_SELECTION_EXPANSION = "candidate-quantile-expansion"
STATIC_CANDIDATE_SELECTION_MODES = (
    STATIC_CANDIDATE_SELECTION_STRATIFIED,
    STATIC_CANDIDATE_SELECTION_EXPANSION,
)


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
        probe_version: str = STATIC_CANDIDATE_PROBE_V1_VERSION,
        selection_mode: str = STATIC_CANDIDATE_SELECTION_STRATIFIED,
    ) -> None:
        if probe_version not in STATIC_CANDIDATE_PROBE_VERSIONS:
            raise ValueError(f"unsupported Static candidate probe: {probe_version}")
        if selection_mode not in STATIC_CANDIDATE_SELECTION_MODES:
            raise ValueError(f"unsupported Static candidate selection: {selection_mode}")
        if (
            selection_mode == STATIC_CANDIDATE_SELECTION_EXPANSION
            and probe_version != STATIC_CANDIDATE_PROBE_V2_VERSION
        ):
            raise ValueError("Static candidate expansion requires probe v2")
        self.samples = samples
        self.requested_decisions = requested_decisions
        self.probe_config = probe_config
        self.source_scan = source_scan
        self.probe_version = probe_version
        self.selection_mode = selection_mode
        self._selected_times = {sample.market_time for sample in samples}
        self._samples_by_time = {sample.market_time: sample for sample in samples}
        if len(self._samples_by_time) != len(samples):
            raise ValueError("Static candidate samples must have unique market times")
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
        probe_version: str = STATIC_CANDIDATE_PROBE_V1_VERSION,
        selection_mode: str = STATIC_CANDIDATE_SELECTION_STRATIFIED,
    ) -> "StaticCandidateDecisionSelector":
        if profile.agent_name != "static":
            raise ValueError("Static candidate sampling requires the static profile")
        allowed_versions = frozenset(allowed_system_prompt_sha256)
        if not allowed_versions:
            raise ValueError("Static candidate sampling requires frozen prompt versions")
        if probe_version not in STATIC_CANDIDATE_PROBE_VERSIONS:
            raise ValueError(f"unsupported Static candidate probe: {probe_version}")
        probe_config = static_candidate_probe_config(
            strategy_config, probe_version=probe_version
        )
        candidate_probe = (
            _static_candidate_v2
            if probe_version == STATIC_CANDIDATE_PROBE_V2_VERSION
            else _static_candidate
        )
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
                candidate = candidate_probe(snapshot, market.to_dataset(), probe_config)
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
            probe_version=probe_version,
            selection_mode=selection_mode,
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
        probe_version: str = STATIC_CANDIDATE_PROBE_V1_VERSION,
        selection_mode: str = STATIC_CANDIDATE_SELECTION_STRATIFIED,
    ) -> "StaticCandidateDecisionSelector":
        start_at = datetime.fromisoformat(start)
        end_at = datetime.fromisoformat(end)
        if sample_count < 1 or end_at <= start_at:
            raise ValueError("candidate sampling requires a positive window and sample count")
        if selection_mode not in STATIC_CANDIDATE_SELECTION_MODES:
            raise ValueError(f"unsupported Static candidate selection: {selection_mode}")
        if selection_mode == STATIC_CANDIDATE_SELECTION_EXPANSION:
            eligible = sorted(
                (
                    candidate
                    for candidate in candidates
                    if start_at <= candidate.market_time < end_at
                ),
                key=lambda candidate: (
                    candidate.market_time,
                    candidate.request_id,
                    candidate.symbol,
                ),
            )
            selected_count = min(sample_count, len(eligible))
            samples = tuple(
                replace(
                    eligible[((2 * index + 1) * len(eligible)) // (2 * selected_count)],
                    stratum=index,
                )
                for index in range(selected_count)
            )
            return cls(
                samples,
                requested_decisions=sample_count,
                probe_config=probe_config or StaticRangeStrategyConfig(),
                source_scan={
                    str(key): int(value) for key, value in (source_scan or {}).items()
                },
                probe_version=probe_version,
                selection_mode=selection_mode,
            )

        step = (end_at - start_at) / sample_count
        selected: list[
            tuple[tuple[float | int | str, ...], StaticCandidateSample] | None
        ] = [None] * sample_count
        for candidate in candidates:
            if candidate.market_time < start_at or candidate.market_time >= end_at:
                continue
            index = min(
                int((candidate.market_time - start_at) / step),
                sample_count - 1,
            )
            midpoint = start_at + step * index + step / 2
            ranked = _candidate_rank(
                candidate,
                midpoint=midpoint,
                probe_version=probe_version,
            )
            existing = selected[index]
            if existing is None or ranked < existing[0]:
                selected[index] = (ranked, replace(candidate, stratum=index))
        samples = tuple(item[1] for item in selected if item is not None)
        return cls(
            samples,
            requested_decisions=sample_count,
            probe_config=probe_config or StaticRangeStrategyConfig(),
            source_scan={str(key): int(value) for key, value in (source_scan or {}).items()},
            probe_version=probe_version,
            selection_mode=selection_mode,
        )

    def __call__(self, market_time: datetime) -> bool:
        if market_time not in self._selected_times or market_time in self._matched_times:
            return False
        self._matched_times.add(market_time)
        return True

    def focus_at(self, market_time: datetime) -> VergexDecisionFocus | None:
        if market_time not in self._matched_times:
            return None
        sample = self._samples_by_time.get(market_time)
        if sample is None:
            return None
        return VergexDecisionFocus(
            request_id=sample.request_id,
            market_time=sample.market_time,
            symbol=sample.symbol,
            side=sample.side,
            evidence=sample.evidence,
            edge_depth=sample.edge_depth,
            source_version=self.probe_version,
        )

    def report(self) -> dict[str, object]:
        v2 = self.probe_version == STATIC_CANDIDATE_PROBE_V2_VERSION
        expansion = self.selection_mode == STATIC_CANDIDATE_SELECTION_EXPANSION
        return {
            "mode": (
                "static_candidate_v2_quantile_expansion_development"
                if expansion
                else "static_candidate_v2_stratified_development"
                if v2
                else "static_candidate_stratified_development"
            ),
            "probe_version": self.probe_version,
            "probe_scope": "market_only_no_account_or_orders",
            "selection": (
                "candidate_order_quantile_midpoints"
                if expansion
                else "strongest_candidate_per_stratum_then_midpoint_tiebreak"
                if v2
                else "closest_candidate_to_each_development_stratum_midpoint"
            ),
            "selection_lookahead": (
                "complete_development_candidate_set; research_only"
                if expansion
                else "development_stratum_only; research_only"
            ),
            "requested_decisions": self.requested_decisions,
            "selected_decisions": len(self.samples),
            "empty_strata": self.requested_decisions - len(self.samples),
            "matched_decisions": len(self._matched_times),
            "source_scan": dict(self.source_scan),
            "probe_parameters": _probe_parameters(self.probe_config, v2=v2),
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


def _candidate_rank(
    candidate: StaticCandidateSample,
    *,
    midpoint: datetime,
    probe_version: str,
) -> tuple[float | int | str, ...]:
    distance = abs((candidate.market_time - midpoint).total_seconds())
    stable = (
        distance,
        candidate.request_id,
        candidate.symbol,
        candidate.side,
    )
    if probe_version != STATIC_CANDIDATE_PROBE_V2_VERSION:
        return stable
    aligned_three = bool(
        candidate.evidence and candidate.evidence[0] == "aligned_edge_3of3"
    )
    confirmation_count = max(len(candidate.evidence) - 2, 0)
    return (
        -confirmation_count,
        -int(aligned_three),
        -candidate.edge_depth,
        *stable,
    )


def static_candidate_probe_config(
    frozen: StaticRangeStrategyConfig,
    *,
    probe_version: str = STATIC_CANDIDATE_PROBE_V1_VERSION,
) -> StaticRangeStrategyConfig:
    """Relax only the range-edge and candle filters used by the cheap probe."""

    if probe_version not in STATIC_CANDIDATE_PROBE_VERSIONS:
        raise ValueError(f"unsupported Static candidate probe: {probe_version}")
    if probe_version == STATIC_CANDIDATE_PROBE_V2_VERSION:
        return replace(
            frozen,
            range_edge_fraction=max(frozen.range_edge_fraction, 0.25),
            rsi_low=max(frozen.rsi_low, 35.0),
            rsi_high=min(frozen.rsi_high, 65.0),
            wick_body_ratio=min(frozen.wick_body_ratio, 2.0),
            minimum_confirmations=max(frozen.minimum_confirmations, 2),
            require_atr_contraction=False,
        )
    return replace(
        frozen,
        range_edge_fraction=max(frozen.range_edge_fraction, 0.25),
        wick_body_ratio=min(frozen.wick_body_ratio, 2.0),
    )


def _probe_parameters(
    config: StaticRangeStrategyConfig, *, v2: bool
) -> dict[str, object]:
    common: dict[str, object] = {
        "range_lookback": config.range_lookback,
        "range_edge_fraction": config.range_edge_fraction,
        "wick_body_ratio": config.wick_body_ratio,
        "atr_period": 14,
        "stop_atr_buffer": config.stop_atr_buffer,
        "minimum_reward_risk": config.minimum_reward_risk,
        "evidence_sources": [
            "15m_rejection_or_engulfing",
            "captured_institution_netflow",
            "captured_open_interest_change",
        ],
    }
    if not v2:
        return common
    common.update(
        {
            "range_edge_lookbacks_hours": [12, 24, 48],
            "required_aligned_edge_votes": 2,
            "maximum_ema_gap_pct": config.maximum_ema_gap_pct,
            "maximum_ema_slope_pct": config.maximum_ema_slope_pct,
            "ema_regime_timeframes": ["1h", "4h"],
            "rsi_low": config.rsi_low,
            "rsi_high": config.rsi_high,
            "minimum_confirmations": config.minimum_confirmations,
            "require_atr_contraction": config.require_atr_contraction,
            "evidence_sources": [
                "15m_rejection_or_engulfing",
                "15m_rsi_turn",
                "15m_macd_improvement",
                "captured_institution_netflow",
                "captured_open_interest_change",
            ],
        }
    )
    return common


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


def _static_candidate_v2(
    snapshot: VergexSnapshot,
    dataset: MarketDataset,
    config: StaticRangeStrategyConfig,
) -> tuple[str, str, tuple[str, ...], float] | None:
    """Find prompt-aligned range reversals without consulting account or orders."""

    candidates: list[tuple[int, float, str, str, tuple[str, ...]]] = []
    for symbol in sorted(snapshot.symbols):
        if symbol not in STATIC_AUTHORIZED_SYMBOLS or symbol in snapshot.excluded_symbols:
            continue
        source = snapshot.symbols[symbol]
        price = source.current_price
        fifteen = dataset.series(symbol, "15m")
        hourly = dataset.series(symbol, "1h")
        four_hour = dataset.series(symbol, "4h")
        if (
            price is None
            or len(fifteen) < 50
            or len(hourly) < 50
            or len(four_hour) < 50
        ):
            continue
        edge = _multi_window_edge(hourly, price, config.range_edge_fraction)
        if edge is None:
            continue
        side, edge_depth, aligned_windows = edge

        fast_features = build_features(fifteen)
        hourly_features = build_features(hourly)
        four_hour_features = build_features(four_hour)
        fast = fast_features[-1]
        previous = fast_features[-2]
        medium = hourly_features[-1]
        slow = four_hour_features[-1]
        if not _v2_range_regime(price, medium, slow, config):
            continue
        confirmations = _v2_confirmations(
            source.metadata, previous, fast, side, config
        )
        if len(confirmations) < config.minimum_confirmations:
            continue

        recent_hourly = hourly[-config.range_lookback :]
        range_low = min(candle.low for candle in recent_hourly)
        range_high = max(candle.high for candle in recent_hourly)
        if not _approximate_range_rr(
            fifteen,
            price=price,
            range_low=range_low,
            range_high=range_high,
            side=side,
            config=config,
        ):
            continue
        evidence = (
            f"aligned_edge_{aligned_windows}of3",
            "ema_range_regime_1h_4h",
            *confirmations,
        )
        candidates.append(
            (len(confirmations), edge_depth, symbol, side, evidence)
        )
    if not candidates:
        return None
    _confirmation_count, edge_depth, symbol, side, evidence = max(candidates)
    return symbol, side, evidence, edge_depth


def _multi_window_edge(
    hourly: tuple[Candle, ...],
    price: float,
    edge_fraction: float,
) -> tuple[str, float, int] | None:
    if len(hourly) < 48 or not 0 < edge_fraction < 0.5:
        return None
    long_depths: list[float] = []
    short_depths: list[float] = []
    for lookback in (12, 24, 48):
        recent = hourly[-lookback:]
        low = min(candle.low for candle in recent)
        high = max(candle.high for candle in recent)
        width = high - low
        if width <= 0 or not low <= price <= high:
            return None
        position = (price - low) / width
        if position <= edge_fraction:
            long_depths.append(edge_fraction - position)
        elif position >= 1.0 - edge_fraction:
            short_depths.append(position - (1.0 - edge_fraction))
    if len(long_depths) >= 2 and not short_depths:
        return "long", sum(long_depths) / len(long_depths), len(long_depths)
    if len(short_depths) >= 2 and not long_depths:
        return "short", sum(short_depths) / len(short_depths), len(short_depths)
    return None


def _v2_range_regime(
    price: float,
    hourly: BarFeatures,
    four_hour: BarFeatures,
    config: StaticRangeStrategyConfig,
) -> bool:
    if price <= 0:
        return False
    for features in (hourly, four_hour):
        if (
            features.ema20 is None
            or features.ema20_previous is None
            or features.ema50 is None
            or features.ema20_previous == 0
        ):
            return False
        gap_pct = abs(features.ema20 - features.ema50) / price * 100
        slope_pct = abs(features.ema20 / features.ema20_previous - 1.0) * 100
        if (
            gap_pct > config.maximum_ema_gap_pct
            or slope_pct > config.maximum_ema_slope_pct
        ):
            return False
    return True


def _v2_confirmations(
    metadata: dict[str, object],
    previous: BarFeatures,
    current: BarFeatures,
    side: str,
    config: StaticRangeStrategyConfig,
) -> tuple[str, ...]:
    candle = current.candle
    prior = previous.candle
    body = max(abs(candle.close - candle.open), candle.close * 1e-9)
    evidence: list[str] = []
    if side == "long":
        bullish_engulf = (
            prior.close < prior.open
            and candle.close > candle.open
            and candle.open <= prior.close
            and candle.close >= prior.open
        )
        if (
            (min(candle.open, candle.close) - candle.low) / body
            >= config.wick_body_ratio
            or bullish_engulf
        ):
            evidence.append("candle_reversal")
        if (
            previous.rsi14 is not None
            and current.rsi14 is not None
            and min(previous.rsi14, current.rsi14) <= config.rsi_low
            and current.rsi14 > previous.rsi14
        ):
            evidence.append("rsi_turn")
        if (
            previous.macd is not None
            and current.macd is not None
            and previous.macd < 0
            and current.macd > previous.macd
        ):
            evidence.append("macd_improving")
        flows = metadata.get("institution_netflow")
        if isinstance(flows, dict) and any(
            isinstance(value, (int, float)) and value > 0
            for value in flows.values()
        ):
            evidence.append("positive_netflow")
    elif side == "short":
        bearish_engulf = (
            prior.close > prior.open
            and candle.close < candle.open
            and candle.open >= prior.close
            and candle.close <= prior.open
        )
        if (
            (candle.high - max(candle.open, candle.close)) / body
            >= config.wick_body_ratio
            or bearish_engulf
        ):
            evidence.append("candle_reversal")
        if (
            previous.rsi14 is not None
            and current.rsi14 is not None
            and max(previous.rsi14, current.rsi14) >= config.rsi_high
            and current.rsi14 < previous.rsi14
        ):
            evidence.append("rsi_turn")
        if (
            previous.macd is not None
            and current.macd is not None
            and previous.macd > 0
            and current.macd < previous.macd
        ):
            evidence.append("macd_weakening")
        oi_changes = metadata.get("open_interest_changes_pct")
        if (
            isinstance(oi_changes, dict)
            and any(
                isinstance(value, (int, float)) and value > 0
                for value in oi_changes.values()
            )
            and candle.close <= prior.close
        ):
            evidence.append("rising_oi_price_stall")
    else:
        raise ValueError(f"unsupported candidate side: {side}")
    return tuple(evidence)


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
