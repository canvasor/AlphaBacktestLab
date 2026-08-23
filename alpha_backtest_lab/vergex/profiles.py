from __future__ import annotations

from .models import AgentProfile


STATIC_AUTHORIZED_SYMBOLS = frozenset(
    f"{base}{quote}"
    for base in ("ETH", "BNB", "SOL", "HYPE", "ZEC")
    for quote in ("USDT", "USDC")
)


AI500_PROFILE = AgentProfile(
    agent_name="ai500",
    decision_timeframe="15m",
    required_timeframes=("15m", "1h", "4h"),
    max_position_leverage=5.0,
    max_account_leverage=2.0,
    decision_delay_minutes=20,
    long_only=False,
    strategy_name="ai500_reversal_v1",
    metadata={
        "primary_system_prompt_sha256": "a52b7da1922c00c8b4366015a02a23d22433eb3f91ae79e3f61085f00b96808f"
    },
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
    metadata={
        "primary_system_prompt_sha256": "e1c31ef7c238b732bf6f8f320ddd20564a4243ed02bdfb6b1117f431b435b8b1"
    },
)

HUGEINCREASE_PROFILE = AgentProfile(
    agent_name="hugeincrease",
    decision_timeframe="5m",
    required_timeframes=("5m", "15m", "1h"),
    max_position_leverage=3.0,
    max_account_leverage=2.0,
    decision_delay_minutes=10,
    long_only=False,
    strategy_name="hugeincrease_regime_v1",
    metadata={
        "primary_system_prompt_sha256": "2380cf7452bef938010358c9d648fd4c7a40acb8549a3effc1488214f72b9356"
    },
)

HIGHOI_PROFILE = AgentProfile(
    agent_name="highoi",
    decision_timeframe="5m",
    required_timeframes=("5m", "15m", "1h"),
    max_position_leverage=3.0,
    max_account_leverage=2.0,
    decision_delay_minutes=10,
    long_only=False,
    strategy_name="highoi_netflow_trend_v1",
    metadata={
        "primary_system_prompt_sha256": "2380cf7452bef938010358c9d648fd4c7a40acb8549a3effc1488214f72b9356"
    },
)

STATIC_PROFILE = AgentProfile(
    agent_name="static",
    decision_timeframe="15m",
    required_timeframes=("15m", "1h", "4h"),
    max_position_leverage=3.0,
    max_account_leverage=2.0,
    decision_delay_minutes=20,
    long_only=False,
    strategy_name="static_range_reversal_v1",
    metadata={
        "primary_system_prompt_sha256": "da93d3ef63b3b069dff3a8cedca6b2ee3022d75af2d32d4c21b6308123062bfd"
    },
)

PROFILES = {
    profile.agent_name: profile
    for profile in (
        AI500_PROFILE,
        NEXUS_PROFILE,
        HUGEINCREASE_PROFILE,
        HIGHOI_PROFILE,
        STATIC_PROFILE,
    )
}


def get_agent_profile(agent_name: str) -> AgentProfile:
    try:
        return PROFILES[agent_name]
    except KeyError as exc:
        raise ValueError(f"unsupported Vergex agent: {agent_name}") from exc
