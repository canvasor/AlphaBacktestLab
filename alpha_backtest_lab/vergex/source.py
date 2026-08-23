from __future__ import annotations

from pathlib import Path

from alpha_backtest_lab.capture import CapturedRequestSource


class VergexRequestSource(CapturedRequestSource):
    SUPPORTED_AGENTS = frozenset(
        {"ai500", "Nexus", "hugeincrease", "highoi", "static"}
    )

    def __init__(
        self,
        db_path: str | Path,
        *,
        agent_name: str,
        batch_size: int = 4,
    ) -> None:
        if agent_name not in self.SUPPORTED_AGENTS:
            supported = ", ".join(sorted(self.SUPPORTED_AGENTS))
            raise ValueError(f"unsupported Vergex agent {agent_name!r}; expected one of: {supported}")
        super().__init__(
            db_path,
            platform_name="Vergex",
            agent_name=agent_name,
            batch_size=batch_size,
            max_batch_size=8,
        )
