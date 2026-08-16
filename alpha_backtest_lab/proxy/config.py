from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv


@dataclass
class ProxyConfig:
    db_path: str
    host: str
    port: int
    mode: str
    local_api_key: Optional[str]
    require_auth: bool
    upstream_api_key: Optional[str]
    upstream_api_base: Optional[str]
    upstream_model: Optional[str]
    timeout_seconds: int
    max_body_bytes: int = 1048576
    capture_delay_seconds_min: float = 0.0
    capture_delay_seconds_max: float = 0.0
    log_level: str = "INFO"
    log_format: str = "text"
    capture_spool_dir: Optional[str] = None

    @classmethod
    def from_env(cls) -> "ProxyConfig":
        load_dotenv()
        local_api_key = _empty_to_none(_first_env("ALPHA_PROXY_API_KEY", "VERGEX_PROXY_API_KEY"))
        require_auth = _env_bool_any(("ALPHA_PROXY_REQUIRE_AUTH", "VERGEX_PROXY_REQUIRE_AUTH"), bool(local_api_key))
        return cls(
            db_path=_first_env("ALPHA_PROXY_DB", "VERGEX_PROXY_DB", default="alpha_backtest_lab.sqlite"),
            host=_first_env("ALPHA_PROXY_HOST", "VERGEX_PROXY_HOST", default="0.0.0.0"),
            port=int(_first_env("ALPHA_PROXY_PORT", "VERGEX_PROXY_PORT", default="30007")),
            mode=_first_env("ALPHA_PROXY_MODE", "VERGEX_PROXY_MODE", default="capture").strip().lower() or "capture",
            local_api_key=local_api_key,
            require_auth=require_auth,
            upstream_api_key=_empty_to_none(os.getenv("LLM_API_KEY")),
            upstream_api_base=_empty_to_none(os.getenv("LLM_API_BASE")),
            upstream_model=_empty_to_none(os.getenv("LLM_MODEL")),
            timeout_seconds=int(_first_env("ALPHA_PROXY_TIMEOUT", "VERGEX_PROXY_TIMEOUT", default="180")),
            max_body_bytes=int(_first_env("ALPHA_PROXY_MAX_BODY_BYTES", "VERGEX_PROXY_MAX_BODY_BYTES", default="1048576")),
            capture_delay_seconds_min=float(_first_env("ALPHA_PROXY_CAPTURE_DELAY_MIN_SECONDS", "VERGEX_PROXY_CAPTURE_DELAY_MIN_SECONDS", default="15")),
            capture_delay_seconds_max=float(_first_env("ALPHA_PROXY_CAPTURE_DELAY_MAX_SECONDS", "VERGEX_PROXY_CAPTURE_DELAY_MAX_SECONDS", default="30")),
            log_level=_first_env("ALPHA_PROXY_LOG_LEVEL", "VERGEX_PROXY_LOG_LEVEL", default="INFO").strip().upper() or "INFO",
            log_format=_first_env("ALPHA_PROXY_LOG_FORMAT", "VERGEX_PROXY_LOG_FORMAT", default="text").strip().lower() or "text",
            capture_spool_dir=_empty_to_none(os.getenv("ALPHA_PROXY_CAPTURE_SPOOL_DIR")),
        )


def _first_env(*names: str, default: str | None = None) -> str:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return "" if default is None else default


def _empty_to_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _env_bool_any(names: tuple[str, ...], default: bool) -> bool:
    for name in names:
        raw = os.getenv(name)
        if raw is None:
            continue
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return default
