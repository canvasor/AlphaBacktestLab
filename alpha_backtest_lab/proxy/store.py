from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from .logging_config import get_logger
from .prompt_parser import ParsedPrompt

log = get_logger("store")


@dataclass
class CaptureRecord:
    proxy_request_id: int
    agent_id: str
    decision_id: str


class ProxyStore:
    def __init__(self, db_path: str) -> None:
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
        except sqlite3.DatabaseError:
            pass
        self.init_schema()
        log.debug("sqlite connection opened db=%s", db_path)

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()
        log.debug("sqlite connection closed")

    def init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agents (
                agent_id TEXT PRIMARY KEY,
                platform_name TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                known_total_pages INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(platform_name, agent_name)
            );

            CREATE TABLE IF NOT EXISTS decisions (
                agent_id TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                request_id TEXT,
                timestamp TEXT,
                started_at TEXT,
                model_name TEXT,
                prompt_visible INTEGER,
                status TEXT,
                error_message TEXT,
                failure_stage TEXT,
                parsed_json TEXT,
                actions_json TEXT,
                token_usage_json TEXT,
                executions_json TEXT,
                created_at TEXT,
                raw_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (agent_id, decision_id)
            );

            CREATE INDEX IF NOT EXISTS idx_decisions_agent_time
                ON decisions(agent_name, timestamp);

            CREATE INDEX IF NOT EXISTS idx_decisions_model_status
                ON decisions(model_name, status);

            CREATE TABLE IF NOT EXISTS prompts (
                agent_id TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                system_prompt TEXT,
                user_prompt TEXT,
                raw_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (agent_id, decision_id)
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS prompts_fts USING fts5(
                agent_id,
                decision_id,
                system_prompt,
                user_prompt
            );

            CREATE TABLE IF NOT EXISTS proxy_llm_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                platform_name TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                requested_model TEXT NOT NULL,
                upstream_model TEXT,
                prompt_agent_name TEXT,
                mode TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                market_timestamp TEXT,
                symbols_json TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                system_prompt TEXT,
                user_prompt TEXT,
                prompt_hash TEXT NOT NULL,
                raw_request_json TEXT NOT NULL,
                raw_response_json TEXT,
                response_kind TEXT,
                latency_ms INTEGER,
                error TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_proxy_llm_agent_time
                ON proxy_llm_requests(platform_name, agent_name, created_at);

            CREATE INDEX IF NOT EXISTS idx_proxy_llm_prompt_hash
                ON proxy_llm_requests(prompt_hash);

            CREATE TABLE IF NOT EXISTS proxy_http_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                mode TEXT NOT NULL,
                platform_name TEXT,
                agent_name TEXT,
                requested_model TEXT,
                request_headers_json TEXT NOT NULL,
                request_body_json TEXT,
                response_body_json TEXT,
                response_kind TEXT,
                latency_ms INTEGER,
                error TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_proxy_http_path_time
                ON proxy_http_requests(path, created_at);

            CREATE INDEX IF NOT EXISTS idx_proxy_http_agent_time
                ON proxy_http_requests(platform_name, agent_name, created_at);
            """
        )
        self.conn.commit()

    def save_capture(
        self,
        *,
        parsed: ParsedPrompt,
        raw_request: dict[str, Any],
        raw_response: Any,
        endpoint: str,
        mode: str,
        upstream_model: Optional[str],
        latency_ms: Optional[int],
        error: Optional[str],
    ) -> CaptureRecord:
        now = utc_now()
        agent_id = self._ensure_agent(parsed.platform_name, parsed.agent_name, now)
        decision_id = "proxy_" + parsed.prompt_hash[:24]
        request_id = str(raw_request.get("request_id") or raw_request.get("id") or decision_id)

        cur = self.conn.execute(
            """
            INSERT INTO proxy_llm_requests(
                request_id,
                agent_id,
                platform_name,
                agent_name,
                decision_id,
                requested_model,
                upstream_model,
                prompt_agent_name,
                mode,
                endpoint,
                market_timestamp,
                symbols_json,
                snapshot_json,
                system_prompt,
                user_prompt,
                prompt_hash,
                raw_request_json,
                raw_response_json,
                response_kind,
                latency_ms,
                error,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                request_id,
                agent_id,
                parsed.platform_name,
                parsed.agent_name,
                decision_id,
                parsed.requested_model,
                upstream_model,
                parsed.prompt_agent_name,
                mode,
                endpoint,
                parsed.market_timestamp,
                json_dumps(parsed.symbols),
                json_dumps(parsed.snapshot),
                parsed.system_prompt,
                parsed.user_prompt,
                parsed.prompt_hash,
                json_dumps(raw_request),
                json_dumps(raw_response),
                _response_kind(raw_response),
                latency_ms,
                error,
                now,
            ),
        )
        self._upsert_replay_rows(
            agent_id=agent_id,
            decision_id=decision_id,
            request_id=request_id,
            parsed=parsed,
            raw_request=raw_request,
            raw_response=raw_response,
            now=now,
        )
        self.conn.commit()
        log.info(
            "capture saved platform=%s agent=%s model=%s request_id=%s",
            parsed.platform_name,
            parsed.agent_name,
            parsed.requested_model,
            request_id,
        )
        return CaptureRecord(
            proxy_request_id=int(cur.lastrowid),
            agent_id=agent_id,
            decision_id=decision_id,
        )

    def save_http_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        request_headers: dict[str, Any] | None,
        request_body: Any,
        response_body: Any,
        mode: str,
        platform_name: str | None,
        agent_name: str | None,
        requested_model: str | None,
        response_kind: str | None,
        latency_ms: int | None,
        error: str | None,
    ) -> int:
        now = utc_now()
        cur = self.conn.execute(
            """
            INSERT INTO proxy_http_requests(
                method,
                path,
                status_code,
                mode,
                platform_name,
                agent_name,
                requested_model,
                request_headers_json,
                request_body_json,
                response_body_json,
                response_kind,
                latency_ms,
                error,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                method.upper(),
                path,
                int(status_code),
                mode,
                platform_name,
                agent_name,
                requested_model,
                json_dumps(_redact_headers(request_headers or {})),
                json_dumps(request_body) if request_body is not None else None,
                json_dumps(response_body) if response_body is not None else None,
                response_kind or _response_kind(response_body),
                latency_ms,
                error,
                now,
            ),
        )
        self.conn.commit()
        log.debug("http audit saved method=%s path=%s status=%d", method.upper(), path, int(status_code))
        return int(cur.lastrowid)

    def _ensure_agent(self, platform_name: str, agent_name: str, now: str) -> str:
        row = self.conn.execute(
            "SELECT agent_id FROM agents WHERE platform_name = ? AND agent_name = ? LIMIT 1",
            (platform_name, agent_name),
        ).fetchone()
        if row:
            agent_id = str(row["agent_id"])
            self.conn.execute("UPDATE agents SET updated_at = ? WHERE agent_id = ?", (now, agent_id))
            return agent_id

        agent_id = "proxy:" + _stable_short_id(platform_name + ":" + agent_name)
        self.conn.execute(
            """
            INSERT INTO agents(agent_id, platform_name, agent_name, known_total_pages, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (agent_id, platform_name, agent_name, None, now, now),
        )
        return agent_id

    def _upsert_replay_rows(
        self,
        *,
        agent_id: str,
        decision_id: str,
        request_id: str,
        parsed: ParsedPrompt,
        raw_request: dict[str, Any],
        raw_response: Any,
        now: str,
    ) -> None:
        action = {
            "_tool": "watch",
            "action": 10,
            "symbol": parsed.symbols[0] if parsed.symbols else "UNKNOWN",
            "reasoning": "信号模糊，暂无明显趋势，空仓等待明确触发。",
            "confidence": 50,
        }
        decision_raw = {
            "id": decision_id,
            "agent_id": agent_id,
            "request_id": request_id,
            "timestamp": parsed.market_timestamp or now,
            "started_at": now,
            "model_name": parsed.requested_model,
            "prompt_visible": True,
            "parsed_json": [action],
            "actions": [action],
            "token_usage": {"proxy_capture": True},
            "status": "success",
            "executions": [],
            "created_at": now,
            "proxy": {
                "platform_name": parsed.platform_name,
                "agent_name": parsed.agent_name,
                "prompt_hash": parsed.prompt_hash,
                "response_kind": _response_kind(raw_response),
            },
        }
        self.conn.execute(
            """
            INSERT INTO decisions(
                agent_id,
                agent_name,
                decision_id,
                request_id,
                timestamp,
                started_at,
                model_name,
                prompt_visible,
                status,
                error_message,
                failure_stage,
                parsed_json,
                actions_json,
                token_usage_json,
                executions_json,
                created_at,
                raw_json,
                fetched_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(agent_id, decision_id) DO UPDATE SET
                agent_name = excluded.agent_name,
                request_id = excluded.request_id,
                timestamp = excluded.timestamp,
                started_at = excluded.started_at,
                model_name = excluded.model_name,
                prompt_visible = excluded.prompt_visible,
                status = excluded.status,
                error_message = excluded.error_message,
                failure_stage = excluded.failure_stage,
                parsed_json = excluded.parsed_json,
                actions_json = excluded.actions_json,
                token_usage_json = excluded.token_usage_json,
                executions_json = excluded.executions_json,
                created_at = excluded.created_at,
                raw_json = excluded.raw_json,
                fetched_at = excluded.fetched_at
            """,
            (
                agent_id,
                parsed.agent_name,
                decision_id,
                request_id,
                parsed.market_timestamp or now,
                now,
                parsed.requested_model,
                1,
                "success",
                None,
                None,
                json_dumps([action]),
                json_dumps([action]),
                json_dumps({"proxy_capture": True}),
                json_dumps([]),
                now,
                json_dumps(decision_raw),
                now,
            ),
        )
        prompt_raw = {
            "source": "alpha_proxy",
            "platform_name": parsed.platform_name,
            "prompt_hash": parsed.prompt_hash,
            "request": raw_request,
        }
        self.conn.execute(
            """
            INSERT INTO prompts(
                agent_id,
                decision_id,
                system_prompt,
                user_prompt,
                raw_json,
                fetched_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(agent_id, decision_id) DO UPDATE SET
                system_prompt = excluded.system_prompt,
                user_prompt = excluded.user_prompt,
                raw_json = excluded.raw_json,
                fetched_at = excluded.fetched_at
            """,
            (
                agent_id,
                decision_id,
                parsed.system_prompt,
                parsed.user_prompt,
                json_dumps(prompt_raw),
                now,
            ),
        )
        self.conn.execute(
            "DELETE FROM prompts_fts WHERE agent_id = ? AND decision_id = ?",
            (agent_id, decision_id),
        )
        self.conn.execute(
            """
            INSERT INTO prompts_fts(agent_id, decision_id, system_prompt, user_prompt)
            VALUES (?, ?, ?, ?)
            """,
            (agent_id, decision_id, parsed.system_prompt or "", parsed.user_prompt or ""),
        )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _stable_short_id(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _response_kind(response: Any) -> str:
    if isinstance(response, dict):
        if "choices" in response:
            return "chat.completion"
        if "error" in response:
            return "error"
    return type(response).__name__


def _redact_headers(headers: dict[str, Any]) -> dict[str, Any]:
    sensitive = {"authorization", "x-api-key", "cookie", "set-cookie"}
    redacted: dict[str, Any] = {}
    for key, value in headers.items():
        if key.lower() in sensitive:
            redacted[key] = "[redacted]"
        else:
            redacted[key] = value
    return redacted
