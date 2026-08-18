from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .capture_spool import CaptureSpool
from .prompt_parser import ParsedPrompt
from .store import ProxyStore


@dataclass(frozen=True)
class ReplaySummary:
    attempted: int
    replayed: int
    failed: int
    skipped: int
    remaining: int


def replay_pending(
    *,
    db_path: str,
    spool_dir: str | Path | None = None,
    limit: int | None = None,
    on_error: Callable[[Path, Exception], None] | None = None,
) -> ReplaySummary:
    if limit is not None and limit < 1:
        raise ValueError("limit must be a positive integer")

    spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)
    pending = spool.pending_files()
    selected = pending if limit is None else pending[:limit]
    skipped = len(pending) - len(selected)
    replayed = 0
    failed = 0

    for path in selected:
        try:
            record = spool.load(path)
            capture = record["capture"]
            parsed_data = capture["parsed"]
            if not isinstance(parsed_data, dict):
                raise ValueError("spool capture requires parsed object")
            parsed = ParsedPrompt(**parsed_data)
            store = ProxyStore(db_path)
            try:
                store.save_capture(
                    parsed=parsed,
                    raw_request=capture["raw_request"],
                    raw_response=capture["raw_response"],
                    endpoint=capture["endpoint"],
                    mode=capture["mode"],
                    upstream_model=capture.get("upstream_model"),
                    latency_ms=capture.get("latency_ms"),
                    error=capture.get("response_error"),
                    created_at=record["recorded_at"],
                )
            finally:
                store.close()
            spool.mark_replayed(path)
            replayed += 1
        except Exception as exc:
            failed += 1
            if on_error is not None:
                on_error(path, exc)

    return ReplaySummary(
        attempted=len(selected),
        replayed=replayed,
        failed=failed,
        skipped=skipped,
        remaining=len(spool.pending_files()),
    )
