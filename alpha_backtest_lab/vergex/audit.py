from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from alpha_backtest_lab.capture import CapturedRequest

from .parser import VergexPromptError, parse_vergex_prompt
from .source import VergexRequestSource


AUDIT_SCHEMA_VERSION = 1
REPORT_MAX_BYTES = 10 * 1024 * 1024
MARKERS = {
    "timestamp": "**Timestamp**:",
    "account": "## Account Summary",
    "performance": "## Performance Statistics",
    "market_data": "## Market Data",
    "signal_source": "AI500 Smart Score",
    "bars": "**Bars**",
    "forming_period": "**Current period (forming, not yet closed):**",
}


class AuditJsonError(ValueError):
    pass


def audit_vergex_agents(
    db_path: str | Path,
    *,
    agents: Iterable[str] = ("ai500", "Nexus"),
    start: str | None = None,
    end: str | None = None,
    max_samples_per_agent: int | None = None,
    sampling: str = "daily",
    max_requests_per_agent: int | None = None,
    batch_size: int = 4,
    git_commit: str | None = None,
) -> dict[str, Any]:
    agent_names = tuple(agents)
    if not agent_names:
        raise ValueError("at least one agent is required")
    if sampling not in {"daily", "all"}:
        raise ValueError("sampling must be 'daily' or 'all'")
    sources = [
        VergexRequestSource(db_path, agent_name=agent, batch_size=batch_size)
        for agent in agent_names
    ]
    database = sources[0].database_identity()
    reports: dict[str, Any] = {}
    for source in sources:
        if sampling == "daily":
            requests = source.iter_daily_samples(
                start=start,
                end=end,
                limit=max_samples_per_agent,
                include_response=True,
            )
        else:
            requests = source.iter_requests(
                start=start,
                end=end,
                limit=max_requests_per_agent,
                include_system_prompt=True,
                include_raw_request=True,
                include_response=True,
            )
        reports[source.agent_name] = _audit_requests(requests, coverage=source.coverage())
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_commit,
        "database": database,
        "filters": {
            "platform": "Vergex",
            "agents": list(agent_names),
            "start": start,
            "end": end,
            "sampling": "first request per UTC day" if sampling == "daily" else "all requests",
            "max_samples_per_agent": max_samples_per_agent,
            "max_requests_per_agent": max_requests_per_agent,
            "body_batch_size": batch_size,
        },
        "read_policy": {
            "mode": "SQLite read-only/query_only",
            "pagination": "indexed (created_at, id) keyset",
            "body_batch_hard_limit": 8,
            "full_body_aggregates": False,
        },
        "agents": reports,
    }


def write_json_artifact(
    path: str | Path,
    payload: dict[str, Any],
    *,
    refuse_overwrite: bool = False,
) -> None:
    destination = Path(path)
    if refuse_overwrite and destination.exists():
        raise FileExistsError(f"refusing to overwrite immutable artifact: {destination}")
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    encoded = rendered.encode("utf-8")
    if len(encoded) > REPORT_MAX_BYTES:
        raise ValueError(f"artifact exceeds {REPORT_MAX_BYTES} bytes")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp")
    temporary.write_bytes(encoded)
    temporary.replace(destination)


def build_capture_manifest(report: dict[str, Any]) -> dict[str, Any]:
    agents: dict[str, Any] = {}
    for name, values in report["agents"].items():
        agents[name] = {
            "coverage": values["coverage"],
            "sample_request_ids": [item["id"] for item in values["samples"]],
            "sample_created_at": [item["created_at"] for item in values["samples"]],
            "system_prompt_versions": values["system_prompt_versions"],
            "tools_schema_versions": values["tools_schema_versions"],
        }
    manifest = {
        "schema_version": 1,
        "created_from_audit_schema": report["schema_version"],
        "generated_at": report["generated_at"],
        "git_commit": report["git_commit"],
        "database": report["database"],
        "filters": report["filters"],
        "agents": agents,
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return manifest


def _audit_requests(
    requests: Iterable[CapturedRequest],
    *,
    coverage: dict[str, int | str | None],
) -> dict[str, Any]:
    system_versions: Counter[str] = Counter()
    tool_versions: Counter[str] = Counter()
    protocols: Counter[str] = Counter()
    endpoints: Counter[str] = Counter()
    models: Counter[str] = Counter()
    marker_counts: Counter[str] = Counter()
    request_lengths: list[int] = []
    system_lengths: list[int] = []
    user_lengths: list[int] = []
    request_json_valid = 0
    response_json_valid = 0
    capture_errors = 0
    parser_valid = 0
    parser_errors: Counter[str] = Counter()
    prompt_versions: Counter[str] = Counter()
    timeframe_sets: Counter[str] = Counter()
    candidate_counts: list[int] = []
    ohlc_rounding_repairs = 0
    samples: list[dict[str, Any]] = []
    error_records = 0
    first_request_id: int | None = None
    last_request_id: int | None = None

    for request in requests:
        first_request_id = first_request_id or request.id
        last_request_id = request.id
        system_hash = _sha256_text(request.system_prompt)
        system_versions[system_hash] += 1
        endpoints[request.endpoint] += 1
        models[request.requested_model] += 1
        system_lengths.append(len(request.system_prompt))
        user_lengths.append(len(request.user_prompt))
        request_lengths.append(len(request.raw_request_json))
        capture_errors += int(bool(request.error))
        for name, marker in MARKERS.items():
            marker_counts[name] += int(marker in request.user_prompt)

        request_error: str | None = None
        response_error: str | None = None
        tools_hash: str | None = None
        try:
            raw_request = _strict_json_loads(request.raw_request_json)
            if not isinstance(raw_request, dict):
                raise AuditJsonError("request root is not an object")
            request_json_valid += 1
            tools = raw_request.get("tools")
            if isinstance(tools, list) and tools:
                protocols["tools"] += 1
                tools_hash = _sha256_json(tools)
                tool_versions[tools_hash] += 1
            elif isinstance(raw_request.get("functions"), list) and raw_request["functions"]:
                protocols["legacy_functions"] += 1
                tools_hash = _sha256_json(raw_request["functions"])
                tool_versions[tools_hash] += 1
            else:
                protocols["plain"] += 1
        except (AuditJsonError, json.JSONDecodeError) as exc:
            request_error = str(exc)
            protocols["invalid_request_json"] += 1

        if request.raw_response_json:
            try:
                _strict_json_loads(request.raw_response_json)
                response_json_valid += 1
            except (AuditJsonError, json.JSONDecodeError) as exc:
                response_error = str(exc)

        parser_error: str | None = None
        try:
            snapshot = parse_vergex_prompt(request)
            parser_valid += 1
            prompt_versions[snapshot.prompt_version] += 1
            candidate_counts.append(len(snapshot.symbols))
            for symbol in snapshot.symbols.values():
                timeframe_sets[",".join(sorted(symbol.timeframes))] += 1
                ohlc_rounding_repairs += int(symbol.metadata.get("ohlc_rounding_repairs", 0))
        except VergexPromptError as exc:
            parser_error = str(exc)
            parser_errors[exc.code] += 1

        record = {
            "id": request.id,
            "created_at": request.created_at.isoformat(),
            "request_id": request.request_id,
            "prompt_hash": request.prompt_hash,
            "system_prompt_sha256": system_hash,
            "tools_schema_sha256": tools_hash,
            "request_json_error": request_error,
            "response_json_error": response_error,
            "parser_error": parser_error,
            "capture_error": request.error,
        }
        has_error = any((request_error, response_error, parser_error, request.error))
        if len(samples) < 512 or (has_error and error_records < 512):
            samples.append(record)
            error_records += int(has_error)

    sample_count = sum(system_versions.values())
    return {
        "coverage": coverage,
        "sample_count": sample_count,
        "first_request_id": first_request_id,
        "last_request_id": last_request_id,
        "records_in_report": len(samples),
        "records_truncated": max(0, sample_count - len(samples)),
        "request_json_valid": request_json_valid,
        "response_json_valid": response_json_valid,
        "capture_errors": capture_errors,
        "parser_valid": parser_valid,
        "parser_valid_ratio": parser_valid / sample_count if sample_count else 0.0,
        "parser_errors": dict(sorted(parser_errors.items())),
        "prompt_versions": dict(sorted(prompt_versions.items())),
        "candidate_count": _distribution(candidate_counts),
        "ohlc_rounding_repairs": ohlc_rounding_repairs,
        "timeframe_sets": dict(sorted(timeframe_sets.items())),
        "protocols": dict(sorted(protocols.items())),
        "endpoints": dict(sorted(endpoints.items())),
        "requested_models": dict(sorted(models.items())),
        "marker_counts": {name: marker_counts[name] for name in MARKERS},
        "system_prompt_versions": dict(sorted(system_versions.items())),
        "tools_schema_versions": dict(sorted(tool_versions.items())),
        "lengths": {
            "system_prompt": _distribution(system_lengths),
            "user_prompt": _distribution(user_lengths),
            "raw_request_json": _distribution(request_lengths),
        },
        "samples": samples,
    }


def _strict_json_loads(value: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise AuditJsonError(f"duplicate JSON key: {key}")
            result[key] = item
        return result

    return json.loads(value, object_pairs_hook=reject_duplicates)


def _distribution(values: list[int]) -> dict[str, int | None]:
    if not values:
        return {"p50": None, "p95": None, "max": None}
    ordered = sorted(values)
    return {
        "p50": ordered[math.ceil(0.50 * len(ordered)) - 1],
        "p95": ordered[math.ceil(0.95 * len(ordered)) - 1],
        "max": ordered[-1],
    }


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256_text(canonical)
