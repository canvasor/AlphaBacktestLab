from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .models import NofxRequest


class NofxRequestSource:
    """Reads only NOFX request rows in small batches from the large capture DB."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        platform_name: str = "Nofx",
        agent_name: str = "Kronos",
        batch_size: int = 16,
    ) -> None:
        if batch_size < 1 or batch_size > 128:
            raise ValueError("batch_size must be between 1 and 128")
        self.db_path = Path(db_path)
        self.platform_name = platform_name
        self.agent_name = agent_name
        self.batch_size = batch_size

    def iter_requests(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        include_system_prompt: bool = False,
        include_response: bool = False,
    ) -> Iterator[NofxRequest]:
        if limit is not None and limit < 1:
            return
        conn = self._connect()
        yielded = 0
        offset = 0
        try:
            while limit is None or yielded < limit:
                wanted = min(self.batch_size, limit - yielded) if limit is not None else self.batch_size
                ids = self._fetch_id_batch(conn, start=start, end=end, limit=wanted, offset=offset)
                if not ids:
                    break
                offset += len(ids)
                rows = self._fetch_rows(
                    conn,
                    [row[0] for row in ids],
                    include_system_prompt=include_system_prompt,
                    include_response=include_response,
                )
                by_id = {int(row["id"]): row for row in rows}
                for request_id, _created_at in ids:
                    row = by_id[int(request_id)]
                    yield NofxRequest(
                        id=int(row["id"]),
                        created_at=_parse_datetime(row["created_at"]),
                        request_id=str(row["request_id"]),
                        prompt_hash=str(row["prompt_hash"]),
                        system_prompt=str(row["system_prompt"] or ""),
                        user_prompt=str(row["user_prompt"] or ""),
                        raw_response_json=row["raw_response_json"],
                    )
                    yielded += 1
        finally:
            conn.close()

    def coverage(self) -> dict[str, int | str | None]:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT count(*) AS request_count, min(created_at) AS first_created_at,
                       max(created_at) AS last_created_at
                FROM proxy_llm_requests INDEXED BY idx_proxy_llm_agent_time
                WHERE platform_name = ? AND agent_name = ?
                """,
                (self.platform_name, self.agent_name),
            ).fetchone()
            return dict(row)
        finally:
            conn.close()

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
        offset: int,
    ) -> list[tuple[int, str]]:
        clauses = ["platform_name = ?", "agent_name = ?"]
        params: list[object] = [self.platform_name, self.agent_name]
        if start:
            clauses.append("created_at >= ?")
            params.append(start)
        if end:
            clauses.append("created_at < ?")
            params.append(end)
        params.extend((limit, offset))
        sql = f"""
            SELECT id, created_at
            FROM proxy_llm_requests INDEXED BY idx_proxy_llm_agent_time
            WHERE {' AND '.join(clauses)}
            ORDER BY platform_name, agent_name, created_at
            LIMIT ? OFFSET ?
        """
        return [(int(row[0]), str(row[1])) for row in conn.execute(sql, params)]

    @staticmethod
    def _fetch_rows(
        conn: sqlite3.Connection,
        ids: list[int],
        *,
        include_system_prompt: bool,
        include_response: bool,
    ) -> list[sqlite3.Row]:
        columns = ["id", "created_at", "request_id", "prompt_hash", "user_prompt"]
        columns.append("system_prompt" if include_system_prompt else "NULL AS system_prompt")
        columns.append("raw_response_json" if include_response else "NULL AS raw_response_json")
        placeholders = ",".join("?" for _ in ids)
        return list(
            conn.execute(
                f"SELECT {','.join(columns)} FROM proxy_llm_requests WHERE id IN ({placeholders})",
                ids,
            )
        )


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
