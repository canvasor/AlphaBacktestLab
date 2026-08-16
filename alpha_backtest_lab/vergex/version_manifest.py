from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .profiles import get_agent_profile
from .source import VergexRequestSource


def build_vergex_version_manifest(
    db_path: str | Path,
    *,
    agents: Iterable[str] = ("ai500", "Nexus"),
    batch_size: int = 4,
    minimum_code_requests: int = 30,
    git_commit: str | None = None,
) -> dict[str, Any]:
    if minimum_code_requests < 1:
        raise ValueError("minimum_code_requests must be positive")
    agent_names = tuple(agents)
    if not agent_names:
        raise ValueError("at least one agent is required")
    sources = {
        name: VergexRequestSource(db_path, agent_name=name, batch_size=batch_size)
        for name in agent_names
    }
    reports: dict[str, Any] = {}
    for name, source in sources.items():
        versions: dict[str, dict[str, object]] = {}
        counts: Counter[str] = Counter()
        for reference in source.iter_request_versions():
            version = reference.system_prompt_sha256
            counts[version] += 1
            record = versions.setdefault(
                version,
                {
                    "first_request_id": reference.id,
                    "last_request_id": reference.id,
                    "first_created_at": reference.created_at.isoformat(),
                    "last_created_at": reference.created_at.isoformat(),
                },
            )
            record["last_request_id"] = reference.id
            record["last_created_at"] = reference.created_at.isoformat()
        for version, record in versions.items():
            record["request_count"] = counts[version]
            record["code_dataset_status"] = (
                "selected_for_normalized_replay"
                if counts[version] >= minimum_code_requests
                else "insufficient_requests"
            )
        selected = sorted(
            version for version, count in counts.items() if count >= minimum_code_requests
        )
        profile = get_agent_profile(name)
        reports[name] = {
            "coverage": source.coverage(),
            "versions": dict(sorted(versions.items())),
            "normalized_code_system_prompt_sha256": selected,
            "llm_primary_system_prompt_sha256": profile.metadata[
                "primary_system_prompt_sha256"
            ],
            "selection_rule": {
                "minimum_requests": minimum_code_requests,
                "parser_behavior": "fail_closed_during_replay",
                "market_contract": list(profile.required_timeframes),
                "semantic_scope": "normalized_code_strategy_only",
            },
        }
    manifest = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_commit,
        "database": next(iter(sources.values())).database_identity(),
        "read_policy": {
            "mode": "SQLite read-only/query_only",
            "pagination": "indexed (created_at, id) keyset",
            "loaded_columns": ["id", "created_at", "system_prompt"],
            "body_batch_hard_limit": 8,
        },
        "agents": reports,
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return manifest


def verify_version_manifest(manifest: dict[str, Any]) -> None:
    expected = manifest.get("manifest_sha256")
    unsigned = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
    actual = hashlib.sha256(canonical).hexdigest()
    if not isinstance(expected, str) or expected != actual:
        raise ValueError("version manifest content hash mismatch")
