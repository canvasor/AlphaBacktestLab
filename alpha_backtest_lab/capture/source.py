from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


@dataclass(frozen=True)
class CapturedRequest:
    id: int
    created_at: datetime
    request_id: str
    decision_id: str
    platform_name: str
    agent_name: str
    requested_model: str
    endpoint: str
    mode: str
    market_timestamp: str | None
    prompt_hash: str
    system_prompt: str
    user_prompt: str
    raw_request_json: str
    raw_response_json: str | None = None
    response_kind: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class CapturedRequestVersion:
    id: int
    created_at: datetime
    system_prompt_sha256: str


class CapturedRequestSource:
    """Read one capture identity with bounded, keyset-paginated queries."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        platform_name: str,
        agent_name: str,
        batch_size: int = 4,
        max_batch_size: int = 8,
    ) -> None:
        if not platform_name or not agent_name:
            raise ValueError("platform_name and agent_name are required")
        if max_batch_size < 1:
            raise ValueError("max_batch_size must be positive")
        if batch_size < 1 or batch_size > max_batch_size:
            raise ValueError(f"batch_size must be between 1 and {max_batch_size}")
        self.db_path = Path(db_path)
        self.platform_name = platform_name
        self.agent_name = agent_name
        self.batch_size = batch_size
        self.max_batch_size = max_batch_size

    def iter_requests(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        after: tuple[str, int] | None = None,
        limit: int | None = None,
        include_system_prompt: bool = True,
        include_raw_request: bool = True,
        include_response: bool = False,
    ) -> Iterator[CapturedRequest]:
        if limit is not None and limit < 1:
            return
        conn = self._connect()
        yielded = 0
        cursor = after
        try:
            while limit is None or yielded < limit:
                wanted = min(self.batch_size, limit - yielded) if limit is not None else self.batch_size
                ids = self._fetch_id_batch(conn, start=start, end=end, limit=wanted, after=cursor)
                if not ids:
                    break
                cursor = (ids[-1][1], ids[-1][0])
                rows = self._fetch_rows(
                    conn,
                    [item[0] for item in ids],
                    include_system_prompt=include_system_prompt,
                    include_raw_request=include_raw_request,
                    include_response=include_response,
                )
                by_id = {int(row["id"]): row for row in rows}
                for request_id, _created_at in ids:
                    yield _row_to_request(by_id[request_id])
                    yielded += 1
        finally:
            conn.close()

    def iter_daily_samples(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        include_response: bool = True,
    ) -> Iterator[CapturedRequest]:
        """Yield the first request per UTC date without loading skipped prompt bodies."""
        if limit is not None and limit < 1:
            return
        conn = self._connect()
        after: tuple[str, int] | None = None
        seen_days: set[str] = set()
        yielded = 0
        try:
            while limit is None or yielded < limit:
                ids = self._fetch_id_batch(conn, start=start, end=end, limit=2048, after=after)
                if not ids:
                    break
                after = (ids[-1][1], ids[-1][0])
                selected: list[int] = []
                for request_id, created_at in ids:
                    day = _parse_datetime(created_at).astimezone(timezone.utc).date().isoformat()
                    if day not in seen_days:
                        seen_days.add(day)
                        selected.append(request_id)
                        if limit is not None and yielded + len(selected) >= limit:
                            break
                if not selected:
                    continue
                rows = self._fetch_rows(
                    conn,
                    selected,
                    include_system_prompt=True,
                    include_raw_request=True,
                    include_response=include_response,
                )
                by_id = {int(row["id"]): row for row in rows}
                for request_id in selected:
                    yield _row_to_request(by_id[request_id])
                    yielded += 1
        finally:
            conn.close()

    def iter_request_versions(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> Iterator[CapturedRequestVersion]:
        """Stream prompt version references without loading user prompts or request JSON."""
        if limit is not None and limit < 1:
            return
        conn = self._connect()
        yielded = 0
        after: tuple[str, int] | None = None
        try:
            while limit is None or yielded < limit:
                wanted = min(self.batch_size, limit - yielded) if limit is not None else self.batch_size
                ids = self._fetch_id_batch(conn, start=start, end=end, limit=wanted, after=after)
                if not ids:
                    break
                after = (ids[-1][1], ids[-1][0])
                rows = self._fetch_version_rows(conn, [item[0] for item in ids])
                by_id = {int(row["id"]): row for row in rows}
                for request_id, _created_at in ids:
                    row = by_id[request_id]
                    prompt = str(row["system_prompt"] or "")
                    yield CapturedRequestVersion(
                        id=request_id,
                        created_at=_parse_datetime(str(row["created_at"])),
                        system_prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    )
                    yielded += 1
        finally:
            conn.close()

    def coverage(self) -> dict[str, int | str | None]:
        return self.range_coverage()

    def range_coverage(
        self, *, start: str | None = None, end: str | None = None
    ) -> dict[str, int | str | None]:
        clauses = ["platform_name = ?", "agent_name = ?"]
        params: list[object] = [self.platform_name, self.agent_name]
        if start:
            clauses.append("created_at >= ?")
            params.append(start)
        if end:
            clauses.append("created_at < ?")
            params.append(end)
        conn = self._connect()
        try:
            row = conn.execute(
                f"""
                SELECT count(*) AS request_count,
                       min(id) AS first_request_id,
                       max(id) AS last_request_id,
                       min(created_at) AS first_created_at,
                       max(created_at) AS last_created_at
                FROM proxy_llm_requests INDEXED BY idx_proxy_llm_agent_time
                WHERE {' AND '.join(clauses)}
                """,
                params,
            ).fetchone()
            return dict(row)
        finally:
            conn.close()

    def database_identity(self) -> dict[str, int | str]:
        stat = self.db_path.resolve().stat()
        conn = self._connect()
        try:
            page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
            schema_version = int(conn.execute("PRAGMA schema_version").fetchone()[0])
        finally:
            conn.close()
        values: dict[str, int | str] = {
            "path": str(self.db_path),
            "size_bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "page_count": page_count,
            "page_size": page_size,
            "schema_version": schema_version,
        }
        canonical = json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")
        values["metadata_sha256"] = hashlib.sha256(canonical).hexdigest()
        return values

    def timestamp_at_fraction(self, fraction: float) -> str | None:
        if not 0.0 <= fraction <= 1.0:
            raise ValueError("fraction must be between 0 and 1")
        coverage = self.coverage()
        first_raw = coverage.get("first_created_at")
        last_raw = coverage.get("last_created_at")
        if not first_raw or not last_raw:
            return None
        first = _parse_datetime(str(first_raw))
        last = _parse_datetime(str(last_raw))
        return (first + (last - first) * fraction).isoformat()

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path.resolve()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-8192")
        return conn

    def _fetch_id_batch(
        self,
        conn: sqlite3.Connection,
        *,
        start: str | None,
        end: str | None,
        limit: int,
        after: tuple[str, int] | None,
    ) -> list[tuple[int, str]]:
        clauses = ["platform_name = ?", "agent_name = ?"]
        params: list[object] = [self.platform_name, self.agent_name]
        if start:
            clauses.append("created_at >= ?")
            params.append(start)
        if end:
            clauses.append("created_at < ?")
            params.append(end)
        if after:
            clauses.append("(created_at > ? OR (created_at = ? AND id > ?))")
            params.extend((after[0], after[0], after[1]))
        params.append(limit)
        sql = f"""
            SELECT id, created_at
            FROM proxy_llm_requests INDEXED BY idx_proxy_llm_agent_time
            WHERE {' AND '.join(clauses)}
            ORDER BY platform_name, agent_name, created_at, id
            LIMIT ?
        """
        return [(int(row[0]), str(row[1])) for row in conn.execute(sql, params)]

    @staticmethod
    def _fetch_rows(
        conn: sqlite3.Connection,
        ids: list[int],
        *,
        include_system_prompt: bool,
        include_raw_request: bool,
        include_response: bool,
    ) -> list[sqlite3.Row]:
        columns = [
            "id",
            "created_at",
            "request_id",
            "decision_id",
            "platform_name",
            "agent_name",
            "requested_model",
            "endpoint",
            "mode",
            "market_timestamp",
            "prompt_hash",
            "user_prompt",
            "response_kind",
            "error",
        ]
        columns.append("system_prompt" if include_system_prompt else "NULL AS system_prompt")
        columns.append("raw_request_json" if include_raw_request else "'' AS raw_request_json")
        columns.append("raw_response_json" if include_response else "NULL AS raw_response_json")
        placeholders = ",".join("?" for _ in ids)
        return list(
            conn.execute(
                f"SELECT {','.join(columns)} FROM proxy_llm_requests WHERE id IN ({placeholders})",
                ids,
            )
        )

    @staticmethod
    def _fetch_version_rows(conn: sqlite3.Connection, ids: list[int]) -> list[sqlite3.Row]:
        placeholders = ",".join("?" for _ in ids)
        return list(
            conn.execute(
                f"SELECT id,created_at,system_prompt FROM proxy_llm_requests "
                f"WHERE id IN ({placeholders})",
                ids,
            )
        )


def _row_to_request(row: sqlite3.Row) -> CapturedRequest:
    return CapturedRequest(
        id=int(row["id"]),
        created_at=_parse_datetime(str(row["created_at"])),
        request_id=str(row["request_id"]),
        decision_id=str(row["decision_id"]),
        platform_name=str(row["platform_name"]),
        agent_name=str(row["agent_name"]),
        requested_model=str(row["requested_model"]),
        endpoint=str(row["endpoint"]),
        mode=str(row["mode"]),
        market_timestamp=str(row["market_timestamp"]) if row["market_timestamp"] else None,
        prompt_hash=str(row["prompt_hash"]),
        system_prompt=str(row["system_prompt"] or ""),
        user_prompt=str(row["user_prompt"] or ""),
        raw_request_json=str(row["raw_request_json"] or ""),
        raw_response_json=row["raw_response_json"],
        response_kind=row["response_kind"],
        error=row["error"],
    )


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
