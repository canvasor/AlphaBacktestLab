from __future__ import annotations

import copy
from typing import Any

import requests

from .config import ProxyConfig
from .logging_config import get_logger

log = get_logger("upstream")


def forward_debug_request(
    request_body: dict[str, Any],
    cfg: ProxyConfig,
    session: Any | None = None,
) -> tuple[Any, int]:
    if not cfg.upstream_api_base:
        raise RuntimeError("LLM_API_BASE is required in debug mode")
    if not cfg.upstream_model:
        raise RuntimeError("LLM_MODEL is required in debug mode")

    payload = copy.deepcopy(request_body)
    payload["model"] = cfg.upstream_model
    payload["stream"] = False
    payload.pop("stream_options", None)
    url = cfg.upstream_api_base.rstrip("/") + "/chat/completions"
    headers = {"content-type": "application/json"}
    if cfg.upstream_api_key:
        headers["Authorization"] = f"Bearer {cfg.upstream_api_key}"

    log.info("forwarding to upstream url=%s model=%s timeout=%ds", url, cfg.upstream_model, cfg.timeout_seconds)
    client = session or requests.Session()
    response = client.post(
        url=url,
        json=payload,
        headers=headers,
        timeout=cfg.timeout_seconds,
    )
    log.debug(
        "upstream responded status=%d content_length=%s",
        response.status_code,
        response.headers.get("content-length", "?"),
    )
    try:
        return response.json(), int(response.status_code)
    except Exception:
        log.warning("upstream response not JSON (length=%d)", len(response.text))
        return {"error": response.text}, int(response.status_code)
