from __future__ import annotations

from .models import AgentProfile


AI500_PROFILE = AgentProfile(
    agent_name="ai500",
    decision_timeframe="15m",
    required_timeframes=("15m", "1h", "4h"),
    max_position_leverage=5.0,
    max_account_leverage=2.0,
    decision_delay_minutes=20,
    long_only=False,
    strategy_name="ai500_reversal_v1",
)

NEXUS_PROFILE = AgentProfile(
    agent_name="Nexus",
    decision_timeframe="5m",
    required_timeframes=("5m", "15m", "1h"),
    max_position_leverage=3.0,
    max_account_leverage=2.0,
    decision_delay_minutes=10,
    long_only=True,
    strategy_name="nexus_trend_v1",
)

PROFILES = {profile.agent_name: profile for profile in (AI500_PROFILE, NEXUS_PROFILE)}


def get_agent_profile(agent_name: str) -> AgentProfile:
    try:
        return PROFILES[agent_name]
    except KeyError as exc:
        raise ValueError(f"unsupported Vergex agent: {agent_name}") from exc
