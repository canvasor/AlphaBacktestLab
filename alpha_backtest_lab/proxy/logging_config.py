from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass

LOGGER_NAME = "alpha_proxy"

_ENV_LOG_LEVEL = ("ALPHA_PROXY_LOG_LEVEL", "VERGEX_PROXY_LOG_LEVEL")
_ENV_LOG_FORMAT = ("ALPHA_PROXY_LOG_FORMAT", "VERGEX_PROXY_LOG_FORMAT")


@dataclass
class RequestContext:
    request_id: str = ""
    method: str = ""
    path: str = ""
    platform: str = ""
    agent: str = ""
    client_ip: str = ""

    def as_dict(self) -> dict[str, str]:
        d: dict[str, str] = {}
        if self.request_id:
            d["request_id"] = self.request_id
        if self.method:
            d["method"] = self.method
        if self.path:
            d["path"] = self.path
        if self.platform:
            d["platform"] = self.platform
        if self.agent:
            d["agent"] = self.agent
        if self.client_ip:
            d["client_ip"] = self.client_ip
        return d

    def short_id(self) -> str:
        return self.request_id[:8] if self.request_id else "-"


class _RequestFilter(logging.Filter):
    _local = threading.local()

    @classmethod
    def set_context(cls, ctx: RequestContext | None) -> None:
        cls._local.ctx = ctx

    @classmethod
    def get_context(cls) -> RequestContext | None:
        return getattr(cls._local, "ctx", None)

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = self.get_context()
        if ctx:
            for k, v in ctx.as_dict().items():
                setattr(record, k, v)
            record.short_rid = ctx.short_id()
        else:
            record.short_rid = "-"
        return True


class _TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        short_rid = getattr(record, "short_rid", "-")
        base = super().format(record)
        if short_rid and short_rid != "-":
            parts = [short_rid]
            method = getattr(record, "method", "")
            path = getattr(record, "path", "")
            platform = getattr(record, "platform", "")
            agent = getattr(record, "agent", "")
            if method:
                parts.append(method)
            if path:
                parts.append(path)
            if platform:
                parts.append(platform)
            if agent:
                parts.append(agent)
            return f"[{' '.join(parts)}] {base}"
        return base


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from datetime import datetime, timezone

        obj: dict[str, object] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        ctx = _RequestFilter.get_context()
        if ctx:
            obj.update(ctx.as_dict())
        if record.exc_info and record.exc_text is None:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            obj["exception"] = record.exc_text
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _resolve_level() -> int:
    for name in _ENV_LOG_LEVEL:
        val = os.getenv(name)
        if val is not None and val.strip():
            level = getattr(logging, val.strip().upper(), None)
            if isinstance(level, int):
                return level
    return logging.INFO


def _resolve_format() -> str:
    for name in _ENV_LOG_FORMAT:
        val = os.getenv(name)
        if val is not None and val.strip().lower() == "json":
            return "json"
    return "text"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger
    level = _resolve_level()
    fmt = _resolve_format()
    logger.setLevel(level)
    handler = logging.StreamHandler()
    handler.setLevel(level)
    handler.addFilter(_RequestFilter())
    if fmt == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        fmt_str = "%(asctime)s - %(levelname)s - %(module)s - %(message)s"
        handler.setFormatter(_TextFormatter(fmt=fmt_str, datefmt="%Y-%m-%dT%H:%M:%S"))
    logger.addHandler(handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    if name:
        return logging.getLogger(f"{LOGGER_NAME}.{name}")
    return logging.getLogger(LOGGER_NAME)


def new_request_id() -> str:
    return uuid.uuid4().hex


def set_request_context(ctx: RequestContext | None) -> None:
    _RequestFilter.set_context(ctx)


def get_request_context() -> RequestContext | None:
    return _RequestFilter.get_context()