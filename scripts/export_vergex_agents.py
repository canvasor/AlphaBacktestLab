#!/usr/bin/env python3
"""Export complete AI500 and HugeIncrease data into a compact SQLite database.

The exporter is deliberately self-contained so this file can be copied to an older
AlphaBacktestLab checkout on a capture node.  ``start`` launches a detached worker;
``status`` and ``stop`` operate on its stable job metadata.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence


PLATFORM_NAME = "Vergex"
AGENT_NAMES = ("ai500", "hugeincrease")
BODY_BATCH_MAX = 8
DEFAULT_SOURCE = "/root/AlphaBacktestLab/alpha_backtest_lab.sqlite"
DEFAULT_JOB_DIR = "/root/AlphaBacktestLab/logs/vergex_export_jobs"
NORMAL_TABLES = (
    "agents",
    "decisions",
    "prompts",
    "proxy_llm_requests",
    "proxy_http_requests",
)
COPY_TABLES = (
    "decisions",
    "prompts",
    "proxy_llm_requests",
    "proxy_http_requests",
)
KEY_TABLES = {
    "decisions": "_export_decision_keys",
    "prompts": "_export_prompt_keys",
    "proxy_llm_requests": "_export_llm_keys",
    "proxy_http_requests": "_export_http_keys",
}
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SCRIPT_PATH = Path(__file__).resolve()
_STOP_REQUESTED = False


class ExportStopped(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export all Vergex AI500 and HugeIncrease rows without copying the full source DB."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    inspect_parser = commands.add_parser("inspect", help="show selected source coverage")
    inspect_parser.add_argument("--source", default=DEFAULT_SOURCE)

    start = commands.add_parser("start", help="launch a logout-safe export")
    _add_export_arguments(start)
    start.add_argument("--name", default="ai500-hugeincrease-full")
    start.add_argument("--job-dir", default=DEFAULT_JOB_DIR)

    run = commands.add_parser("run", help=argparse.SUPPRESS)
    _add_export_arguments(run)
    run.add_argument("--progress", required=True)

    for command_name in ("status", "stop"):
        command = commands.add_parser(command_name)
        command.add_argument("--name", default="ai500-hugeincrease-full")
        command.add_argument("--job-dir", default=DEFAULT_JOB_DIR)
        if command_name == "stop":
            command.add_argument("--wait", type=float, default=30.0)
    return parser


def _add_export_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument("--output", required=True)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--key-batch-size", type=int, default=2048)
    parser.add_argument("--min-free-gib", type=float, default=5.0)


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "inspect":
        print(json.dumps(inspect_source(Path(args.source)), ensure_ascii=True, indent=2))
        return 0
    if args.command == "start":
        return start_job(args)
    if args.command == "status":
        return show_status(args.name, Path(args.job_dir))
    if args.command == "stop":
        return stop_job(args.name, Path(args.job_dir), args.wait)
    return run_export_command(args)


def inspect_source(source: Path) -> dict[str, Any]:
    source = source.expanduser().resolve()
    conn = open_source(source)
    try:
        ensure_schema(conn)
        agents = selected_agents(conn)
        coverage: dict[str, Any] = {}
        for agent_name in AGENT_NAMES:
            row = conn.execute(
                """
                SELECT COUNT(*) AS row_count,
                       MIN(id) AS first_id,
                       MAX(id) AS last_id,
                       MIN(created_at) AS first_created_at,
                       MAX(created_at) AS last_created_at
                FROM proxy_llm_requests INDEXED BY idx_proxy_llm_agent_time
                WHERE platform_name = ? AND agent_name = ?
                """,
                (PLATFORM_NAME, agent_name),
            ).fetchone()
            coverage[agent_name] = dict(row)
        usage = shutil.disk_usage(source.parent)
        return {
            "source": str(source),
            "source_bytes": source.stat().st_size,
            "filesystem_free_bytes": usage.free,
            "platform_name": PLATFORM_NAME,
            "agents": [dict(row) for row in agents],
            "proxy_llm_coverage": coverage,
        }
    finally:
        conn.close()


def start_job(args: argparse.Namespace) -> int:
    validate_job_name(args.name)
    validate_export_options(args)
    source = Path(args.source).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    job_dir = Path(args.job_dir).expanduser().resolve()
    paths = job_paths(args.name, job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)

    existing = read_pid(paths["pid"])
    if existing is not None and is_worker_process(existing):
        raise SystemExit(f"export job already running: name={args.name} pid={existing}")
    paths["pid"].unlink(missing_ok=True)

    command = [
        sys.executable,
        str(SCRIPT_PATH),
        "run",
        "--source",
        str(source),
        "--output",
        str(output),
        "--batch-size",
        str(args.batch_size),
        "--key-batch-size",
        str(args.key_batch_size),
        "--min-free-gib",
        str(args.min_free_gib),
        "--progress",
        str(paths["progress"]),
    ]
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    with paths["log"].open("ab", buffering=0) as log_file:
        process = subprocess.Popen(
            command,
            cwd=SCRIPT_PATH.parent.parent,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
    metadata = {
        "schema_version": 1,
        "name": args.name,
        "pid": process.pid,
        "started_at": utc_now(),
        "command": command,
        "source": str(source),
        "output": str(output),
        "log": str(paths["log"]),
        "progress": str(paths["progress"]),
    }
    atomic_write_json(paths["metadata"], metadata)
    paths["pid"].write_text(str(process.pid), encoding="ascii")
    time.sleep(0.5)
    if process.poll() is not None:
        progress = read_json(paths["progress"])
        if process.returncode == 0 and progress and progress.get("status") == "complete":
            print(f"completed export job name={args.name} pid={process.pid}")
            print(f"output: {output}")
            print(f"log: {paths['log']}")
            print(f"progress: {paths['progress']}")
            return 0
        raise SystemExit(f"export exited during launch; inspect log: {paths['log']}")

    print(f"started export job name={args.name} pid={process.pid}")
    print(f"source: {source}")
    print(f"output: {output}")
    print(f"log: {paths['log']}")
    print(f"progress: {paths['progress']}")
    print(f"status: {sys.executable} {SCRIPT_PATH} status --name {args.name}")
    return 0


def show_status(name: str, job_dir: Path) -> int:
    validate_job_name(name)
    paths = job_paths(name, job_dir.expanduser().resolve())
    pid = read_pid(paths["pid"])
    running = pid is not None and is_worker_process(pid)
    print(
        f"export job name={name} pid={pid if pid is not None else 'unknown'} "
        f"status={'running' if running else 'not-running'}"
    )
    print(f"log: {paths['log']}")
    print(f"progress: {paths['progress']}")
    metadata = read_json(paths["metadata"])
    if metadata:
        print(f"output: {metadata.get('output')}")
    progress = read_json(paths["progress"])
    if progress:
        print(json.dumps(progress, ensure_ascii=True, indent=2))
    return 0 if running else (0 if progress and progress.get("status") == "complete" else 1)


def stop_job(name: str, job_dir: Path, wait_seconds: float) -> int:
    validate_job_name(name)
    if wait_seconds < 0:
        raise SystemExit("--wait cannot be negative")
    paths = job_paths(name, job_dir.expanduser().resolve())
    pid = read_pid(paths["pid"])
    if pid is None or not is_worker_process(pid):
        print(f"export job is not running: name={name}")
        return 1
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and is_worker_process(pid):
        time.sleep(0.2)
    if is_worker_process(pid):
        raise SystemExit(
            f"export did not stop within {wait_seconds:g}s; it was not force-killed"
        )
    paths["pid"].unlink(missing_ok=True)
    print(f"stopped export job name={name} pid={pid}")
    return 0


def run_export_command(args: argparse.Namespace) -> int:
    validate_export_options(args)
    progress_path = Path(args.progress).expanduser().resolve()

    def request_stop(_signum: int, _frame: Any) -> None:
        global _STOP_REQUESTED
        _STOP_REQUESTED = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    try:
        export_database(
            source=Path(args.source),
            output=Path(args.output),
            progress_path=progress_path,
            body_batch_size=args.batch_size,
            key_batch_size=args.key_batch_size,
            min_free_bytes=int(args.min_free_gib * 1024**3),
        )
    except ExportStopped as exc:
        update_terminal_progress(progress_path, "stopped", str(exc))
        print(f"export stopped: {exc}", flush=True)
        return 130
    except BaseException as exc:
        update_terminal_progress(progress_path, "failed", f"{type(exc).__name__}: {exc}")
        print(f"export failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


def export_database(
    *,
    source: Path,
    output: Path,
    progress_path: Path,
    body_batch_size: int = 4,
    key_batch_size: int = 2048,
    min_free_bytes: int = 5 * 1024**3,
) -> dict[str, Any]:
    source = source.expanduser().resolve()
    output = output.expanduser().resolve()
    partial = Path(str(output) + ".partial")
    manifest_path = Path(str(output) + ".manifest.json")
    started_at = utc_now()
    validate_paths(source, output, partial)
    if body_batch_size < 1 or body_batch_size > BODY_BATCH_MAX:
        raise ValueError(f"body batch size must be between 1 and {BODY_BATCH_MAX}")
    if key_batch_size < 1:
        raise ValueError("key batch size must be positive")
    if min_free_bytes < 0:
        raise ValueError("minimum free bytes cannot be negative")

    output.parent.mkdir(parents=True, exist_ok=True)
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    check_free_space(output.parent, min_free_bytes)
    source_before = file_identity(source)
    progress: dict[str, Any] = {
        "schema_version": 1,
        "status": "starting",
        "started_at": started_at,
        "updated_at": started_at,
        "source": str(source),
        "partial_output": str(partial),
        "output": str(output),
        "platform_name": PLATFORM_NAME,
        "agent_names": list(AGENT_NAMES),
        "tables": {},
    }
    write_progress(progress_path, progress, partial)

    source_conn = open_source(source)
    destination: sqlite3.Connection | None = None
    try:
        ensure_schema(source_conn)
        destination = open_destination(partial)
        create_destination_schema(source_conn, destination)
        create_key_tables(destination)

        progress["status"] = "snapshotting_keys"
        write_progress(progress_path, progress, partial)
        source_conn.execute("BEGIN")
        try:
            agent_rows = selected_agents(source_conn)
            insert_rows(destination, "agents", table_columns(source_conn, "agents"), agent_rows)
            agent_ids = {str(row["agent_name"]): str(row["agent_id"]) for row in agent_rows}
            planned = snapshot_keys(
                source_conn,
                destination,
                agent_ids=agent_ids,
                key_batch_size=key_batch_size,
                progress=progress,
                progress_path=progress_path,
                partial=partial,
            )
            source_schema_version = int(
                source_conn.execute("PRAGMA schema_version").fetchone()[0]
            )
            source_user_version = int(source_conn.execute("PRAGMA user_version").fetchone()[0])
            source_application_id = int(
                source_conn.execute("PRAGMA application_id").fetchone()[0]
            )
            source_conn.execute("COMMIT")
        except BaseException:
            source_conn.execute("ROLLBACK")
            raise

        destination.execute(f"PRAGMA user_version={source_user_version}")
        destination.execute(f"PRAGMA application_id={source_application_id}")
        destination.commit()

        for table in COPY_TABLES:
            ensure_running()
            progress["status"] = f"copying_{table}"
            progress["tables"].setdefault(table, {})["planned"] = planned[table]
            progress["tables"][table]["copied"] = 0
            write_progress(progress_path, progress, partial)
            copied = copy_table_bodies(
                source_conn,
                destination,
                table=table,
                batch_size=body_batch_size,
                min_free_bytes=min_free_bytes,
                output_dir=output.parent,
                progress=progress,
                progress_path=progress_path,
                partial=partial,
            )
            if copied != planned[table]:
                raise RuntimeError(
                    f"{table} copied {copied} rows but snapshot planned {planned[table]}"
                )

        progress["status"] = "building_indexes"
        write_progress(progress_path, progress, partial)
        drop_key_tables(destination)
        create_indexes(
            source_conn,
            destination,
            output_dir=output.parent,
            min_free_bytes=min_free_bytes,
        )
        create_and_fill_fts(
            source_conn,
            destination,
            batch_size=body_batch_size,
            min_free_bytes=min_free_bytes,
            output_dir=output.parent,
            progress=progress,
            progress_path=progress_path,
            partial=partial,
        )
        destination.execute("PRAGMA optimize")
        destination.commit()

        progress["status"] = "validating"
        write_progress(progress_path, progress, partial)
        validation = validate_destination(destination, planned)
        destination.close()
        destination = None
        source_conn.close()

        ensure_running()
        digest = sha256_file(partial, progress_path, progress)
        output_bytes = partial.stat().st_size
        os.chmod(partial, 0o644)
        os.replace(partial, output)
        fsync_directory(output.parent)
        completed_at = utc_now()
        manifest = {
            "schema_version": 1,
            "status": "complete",
            "started_at": started_at,
            "completed_at": completed_at,
            "platform_name": PLATFORM_NAME,
            "agent_names": list(AGENT_NAMES),
            "source": source_before,
            "source_after": file_identity(source),
            "source_schema_version": source_schema_version,
            "output": str(output),
            "output_bytes": output_bytes,
            "output_sha256": digest,
            "body_batch_size": body_batch_size,
            "key_batch_size": key_batch_size,
            "planned_counts": planned,
            "validation": validation,
        }
        atomic_write_json(manifest_path, manifest)
        progress.update(
            {
                "status": "complete",
                "updated_at": completed_at,
                "completed_at": completed_at,
                "output_bytes": output_bytes,
                "output_sha256": digest,
                "manifest": str(manifest_path),
            }
        )
        write_progress(progress_path, progress, output)
        print(f"export complete: {output}", flush=True)
        print(f"manifest: {manifest_path}", flush=True)
        print(f"sha256: {digest}", flush=True)
        return manifest
    finally:
        if destination is not None:
            destination.close()
        try:
            source_conn.close()
        except UnboundLocalError:
            pass


def open_source(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"source database not found: {path}")
    uri = f"file:{path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-16384")
    return conn


def open_destination(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-32768")
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    required = set(NORMAL_TABLES) | {"prompts_fts"}
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
    ).fetchall()
    present = {str(row[0]) for row in rows}
    missing = sorted(required - present)
    if missing:
        raise RuntimeError("source database is missing tables: " + ", ".join(missing))

    required_columns = {
        "agents": {"agent_id", "platform_name", "agent_name"},
        "decisions": {"agent_id", "decision_id"},
        "prompts": {"agent_id", "decision_id", "system_prompt", "user_prompt"},
        "proxy_llm_requests": {"id", "agent_id", "platform_name", "agent_name"},
        "proxy_http_requests": {"id", "platform_name", "agent_name"},
    }
    for table, expected in required_columns.items():
        columns = set(table_columns(conn, table))
        absent = sorted(expected - columns)
        if absent:
            raise RuntimeError(f"{table} is missing columns: {', '.join(absent)}")


def selected_agents(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    columns = table_columns(conn, "agents")
    sql = (
        f"SELECT {quoted_columns(columns)} FROM agents "
        "WHERE platform_name = ? AND agent_name IN (?, ?) ORDER BY agent_name"
    )
    rows = conn.execute(sql, (PLATFORM_NAME, *AGENT_NAMES)).fetchall()
    found = {str(row["agent_name"]) for row in rows}
    if found != set(AGENT_NAMES):
        raise RuntimeError(
            f"expected agents {AGENT_NAMES!r}, found {sorted(found)!r} for {PLATFORM_NAME}"
        )
    return rows


def create_destination_schema(
    source: sqlite3.Connection, destination: sqlite3.Connection
) -> None:
    for table in NORMAL_TABLES:
        row = source.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if row is None or not row[0]:
            raise RuntimeError(f"cannot read schema for {table}")
        destination.execute(str(row[0]))
    destination.commit()


def create_key_tables(destination: sqlite3.Connection) -> None:
    destination.executescript(
        """
        CREATE TABLE _export_decision_keys (
            agent_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            PRIMARY KEY(agent_id, decision_id)
        );
        CREATE TABLE _export_prompt_keys (
            agent_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            PRIMARY KEY(agent_id, decision_id)
        );
        CREATE TABLE _export_llm_keys (id INTEGER PRIMARY KEY);
        CREATE TABLE _export_http_keys (id INTEGER PRIMARY KEY);
        """
    )
    destination.commit()


def snapshot_keys(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    *,
    agent_ids: dict[str, str],
    key_batch_size: int,
    progress: dict[str, Any],
    progress_path: Path,
    partial: Path,
) -> dict[str, int]:
    for table in ("decisions", "prompts"):
        stage = KEY_TABLES[table]
        for agent_name in AGENT_NAMES:
            cursor = source.execute(
                f"SELECT agent_id, decision_id FROM {table} "
                "WHERE agent_id = ? ORDER BY decision_id",
                (agent_ids[agent_name],),
            )
            while True:
                ensure_running()
                rows = cursor.fetchmany(key_batch_size)
                if not rows:
                    break
                destination.executemany(
                    f"INSERT INTO {stage}(agent_id, decision_id) VALUES (?, ?)",
                    [(str(row[0]), str(row[1])) for row in rows],
                )
                destination.commit()

    for table in ("proxy_llm_requests", "proxy_http_requests"):
        stage = KEY_TABLES[table]
        index = (
            "idx_proxy_llm_agent_time"
            if table == "proxy_llm_requests"
            else "idx_proxy_http_agent_time"
        )
        for agent_name in AGENT_NAMES:
            cursor = source.execute(
                f"SELECT id FROM {table} INDEXED BY {index} "
                "WHERE platform_name = ? AND agent_name = ? ORDER BY created_at, id",
                (PLATFORM_NAME, agent_name),
            )
            while True:
                ensure_running()
                rows = cursor.fetchmany(key_batch_size)
                if not rows:
                    break
                destination.executemany(
                    f"INSERT INTO {stage}(id) VALUES (?)",
                    [(int(row[0]),) for row in rows],
                )
                destination.commit()

    planned = {
        table: int(destination.execute(f"SELECT COUNT(*) FROM {stage}").fetchone()[0])
        for table, stage in KEY_TABLES.items()
    }
    planned["agents"] = len(AGENT_NAMES)
    planned["prompts_fts"] = planned["prompts"]
    for table, count in planned.items():
        progress["tables"].setdefault(table, {})["planned"] = count
    write_progress(progress_path, progress, partial)
    return planned


def copy_table_bodies(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    *,
    table: str,
    batch_size: int,
    min_free_bytes: int,
    output_dir: Path,
    progress: dict[str, Any],
    progress_path: Path,
    partial: Path,
) -> int:
    columns = table_columns(source, table)
    copied = 0
    last_progress = time.monotonic()
    if table in ("decisions", "prompts"):
        after: tuple[str, str] | None = None
        while True:
            ensure_running()
            keys = composite_key_batch(destination, KEY_TABLES[table], after, batch_size)
            if not keys:
                break
            clauses = " OR ".join("(agent_id = ? AND decision_id = ?)" for _ in keys)
            params = [value for key in keys for value in key]
            rows = source.execute(
                f"SELECT {quoted_columns(columns)} FROM {table} WHERE {clauses}", params
            ).fetchall()
            verify_fetched_keys(table, keys, rows)
            insert_rows(destination, table, columns, rows)
            copied += len(rows)
            after = keys[-1]
            last_progress = maybe_report_progress(
                table,
                copied,
                progress,
                progress_path,
                partial,
                output_dir,
                min_free_bytes,
                last_progress,
            )
    else:
        after_id = 0
        while True:
            ensure_running()
            keys = integer_key_batch(destination, KEY_TABLES[table], after_id, batch_size)
            if not keys:
                break
            placeholders = ",".join("?" for _ in keys)
            rows = source.execute(
                f"SELECT {quoted_columns(columns)} FROM {table} "
                f"WHERE id IN ({placeholders}) ORDER BY id",
                keys,
            ).fetchall()
            verify_fetched_ids(table, keys, rows)
            insert_rows(destination, table, columns, rows)
            copied += len(rows)
            after_id = keys[-1]
            last_progress = maybe_report_progress(
                table,
                copied,
                progress,
                progress_path,
                partial,
                output_dir,
                min_free_bytes,
                last_progress,
            )
    progress["tables"][table]["copied"] = copied
    write_progress(progress_path, progress, partial)
    return copied


def create_indexes(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    *,
    output_dir: Path,
    min_free_bytes: int,
) -> None:
    placeholders = ",".join("?" for _ in NORMAL_TABLES)
    rows = source.execute(
        "SELECT name, sql FROM sqlite_master "
        f"WHERE type = 'index' AND tbl_name IN ({placeholders}) AND sql IS NOT NULL "
        "ORDER BY name",
        NORMAL_TABLES,
    ).fetchall()
    for row in rows:
        ensure_running()
        check_free_space(output_dir, min_free_bytes)
        destination.execute(str(row[1]))
        destination.commit()


def create_and_fill_fts(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    *,
    batch_size: int,
    min_free_bytes: int,
    output_dir: Path,
    progress: dict[str, Any],
    progress_path: Path,
    partial: Path,
) -> None:
    row = source.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'prompts_fts'"
    ).fetchone()
    if row is None or not row[0]:
        raise RuntimeError("cannot read schema for prompts_fts")
    destination.execute(str(row[0]))
    destination.commit()

    progress["status"] = "building_prompts_fts"
    progress["tables"]["prompts_fts"]["copied"] = 0
    write_progress(progress_path, progress, partial)
    copied = 0
    after: tuple[str, str] | None = None
    last_progress = time.monotonic()
    while True:
        ensure_running()
        if after is None:
            rows = destination.execute(
                "SELECT agent_id, decision_id, system_prompt, user_prompt "
                "FROM prompts ORDER BY agent_id, decision_id LIMIT ?",
                (batch_size,),
            ).fetchall()
        else:
            rows = destination.execute(
                "SELECT agent_id, decision_id, system_prompt, user_prompt FROM prompts "
                "WHERE agent_id > ? OR (agent_id = ? AND decision_id > ?) "
                "ORDER BY agent_id, decision_id LIMIT ?",
                (after[0], after[0], after[1], batch_size),
            ).fetchall()
        if not rows:
            break
        destination.executemany(
            "INSERT INTO prompts_fts(agent_id, decision_id, system_prompt, user_prompt) "
            "VALUES (?, ?, ?, ?)",
            [tuple(row) for row in rows],
        )
        destination.commit()
        copied += len(rows)
        after = (str(rows[-1]["agent_id"]), str(rows[-1]["decision_id"]))
        last_progress = maybe_report_progress(
            "prompts_fts",
            copied,
            progress,
            progress_path,
            partial,
            output_dir,
            min_free_bytes,
            last_progress,
        )
    progress["tables"]["prompts_fts"]["copied"] = copied
    write_progress(progress_path, progress, partial)


def validate_destination(
    destination: sqlite3.Connection, planned: dict[str, int]
) -> dict[str, Any]:
    counts = {
        table: int(destination.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in (*NORMAL_TABLES, "prompts_fts")
    }
    for table, expected in planned.items():
        if counts[table] != expected:
            raise RuntimeError(
                f"validation failed for {table}: expected {expected}, got {counts[table]}"
            )

    agent_rows = destination.execute(
        "SELECT platform_name, agent_name, agent_id FROM agents ORDER BY agent_name"
    ).fetchall()
    identities = {(str(row[0]), str(row[1])) for row in agent_rows}
    expected_identities = {(PLATFORM_NAME, name) for name in AGENT_NAMES}
    if identities != expected_identities:
        raise RuntimeError(f"unexpected destination agents: {sorted(identities)!r}")

    for table in ("proxy_llm_requests", "proxy_http_requests"):
        unexpected = destination.execute(
            f"SELECT DISTINCT platform_name, agent_name FROM {table} "
            "WHERE platform_name != ? OR agent_name NOT IN (?, ?)",
            (PLATFORM_NAME, *AGENT_NAMES),
        ).fetchall()
        if unexpected:
            raise RuntimeError(f"unexpected identities in {table}: {unexpected!r}")

    quick_check = [str(row[0]) for row in destination.execute("PRAGMA quick_check")]
    if quick_check != ["ok"]:
        raise RuntimeError(f"SQLite quick_check failed: {quick_check!r}")

    per_agent: dict[str, dict[str, int]] = {}
    for agent_name in AGENT_NAMES:
        agent_id = next(
            str(row[2]) for row in agent_rows if str(row[1]) == agent_name
        )
        per_agent[agent_name] = {
            "decisions": int(
                destination.execute(
                    "SELECT COUNT(*) FROM decisions WHERE agent_id = ?", (agent_id,)
                ).fetchone()[0]
            ),
            "prompts": int(
                destination.execute(
                    "SELECT COUNT(*) FROM prompts WHERE agent_id = ?", (agent_id,)
                ).fetchone()[0]
            ),
            "proxy_llm_requests": int(
                destination.execute(
                    "SELECT COUNT(*) FROM proxy_llm_requests "
                    "WHERE platform_name = ? AND agent_name = ?",
                    (PLATFORM_NAME, agent_name),
                ).fetchone()[0]
            ),
            "proxy_http_requests": int(
                destination.execute(
                    "SELECT COUNT(*) FROM proxy_http_requests "
                    "WHERE platform_name = ? AND agent_name = ?",
                    (PLATFORM_NAME, agent_name),
                ).fetchone()[0]
            ),
        }
    return {"quick_check": "ok", "counts": counts, "per_agent": per_agent}


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    if table not in NORMAL_TABLES:
        raise ValueError(f"unsupported table: {table}")
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    if not rows:
        raise RuntimeError(f"cannot read columns for {table}")
    return [str(row[1]) for row in rows]


def quoted_columns(columns: Sequence[str]) -> str:
    return ", ".join('"' + column.replace('"', '""') + '"' for column in columns)


def insert_rows(
    destination: sqlite3.Connection,
    table: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> None:
    rows_list = [tuple(row) for row in rows]
    if not rows_list:
        return
    placeholders = ",".join("?" for _ in columns)
    destination.executemany(
        f"INSERT INTO {table}({quoted_columns(columns)}) VALUES ({placeholders})",
        rows_list,
    )
    destination.commit()


def composite_key_batch(
    destination: sqlite3.Connection,
    stage: str,
    after: tuple[str, str] | None,
    limit: int,
) -> list[tuple[str, str]]:
    if after is None:
        rows = destination.execute(
            f"SELECT agent_id, decision_id FROM {stage} "
            "ORDER BY agent_id, decision_id LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        rows = destination.execute(
            f"SELECT agent_id, decision_id FROM {stage} "
            "WHERE agent_id > ? OR (agent_id = ? AND decision_id > ?) "
            "ORDER BY agent_id, decision_id LIMIT ?",
            (after[0], after[0], after[1], limit),
        ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def integer_key_batch(
    destination: sqlite3.Connection, stage: str, after_id: int, limit: int
) -> list[int]:
    rows = destination.execute(
        f"SELECT id FROM {stage} WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit)
    ).fetchall()
    return [int(row[0]) for row in rows]


def verify_fetched_keys(
    table: str, expected: Sequence[tuple[str, str]], rows: Sequence[sqlite3.Row]
) -> None:
    actual = {(str(row["agent_id"]), str(row["decision_id"])) for row in rows}
    if actual != set(expected):
        raise RuntimeError(f"source rows changed while exporting {table}")


def verify_fetched_ids(
    table: str, expected: Sequence[int], rows: Sequence[sqlite3.Row]
) -> None:
    actual = [int(row["id"]) for row in rows]
    if actual != list(expected):
        raise RuntimeError(f"source rows changed while exporting {table}")


def maybe_report_progress(
    table: str,
    copied: int,
    progress: dict[str, Any],
    progress_path: Path,
    partial: Path,
    output_dir: Path,
    min_free_bytes: int,
    last_progress: float,
) -> float:
    check_free_space(output_dir, min_free_bytes)
    now = time.monotonic()
    if copied % 100 == 0 or now - last_progress >= 15:
        progress["tables"][table]["copied"] = copied
        write_progress(progress_path, progress, partial)
        return now
    return last_progress


def drop_key_tables(destination: sqlite3.Connection) -> None:
    for stage in KEY_TABLES.values():
        destination.execute(f"DROP TABLE {stage}")
    destination.commit()


def sha256_file(path: Path, progress_path: Path, progress: dict[str, Any]) -> str:
    progress["status"] = "hashing"
    write_progress(progress_path, progress, path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            ensure_running()
            chunk = handle.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def validate_paths(source: Path, output: Path, partial: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"source database not found: {source}")
    if source in (output, partial):
        raise ValueError("source and output paths must be different")
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    if partial.exists():
        raise FileExistsError(
            f"partial output already exists: {partial}; inspect or remove it before retrying"
        )


def validate_export_options(args: argparse.Namespace) -> None:
    if args.batch_size < 1 or args.batch_size > BODY_BATCH_MAX:
        raise SystemExit(f"--batch-size must be between 1 and {BODY_BATCH_MAX}")
    if args.key_batch_size < 1:
        raise SystemExit("--key-batch-size must be positive")
    if args.min_free_gib < 0:
        raise SystemExit("--min-free-gib cannot be negative")
    source = Path(args.source).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if source == output:
        raise SystemExit("--source and --output must be different")


def check_free_space(path: Path, minimum: int) -> None:
    free = shutil.disk_usage(path).free
    if free < minimum:
        raise RuntimeError(
            f"free-space guard triggered: {free} bytes available, {minimum} required"
        )


def ensure_running() -> None:
    if _STOP_REQUESTED:
        raise ExportStopped("termination requested; partial output was retained")


def write_progress(progress_path: Path, progress: dict[str, Any], db_path: Path) -> None:
    progress["updated_at"] = utc_now()
    if db_path.exists():
        progress["partial_bytes"] = db_path.stat().st_size
        progress["filesystem_free_bytes"] = shutil.disk_usage(db_path.parent).free
    atomic_write_json(progress_path, progress)


def update_terminal_progress(path: Path, status: str, error: str) -> None:
    progress = read_json(path) or {"schema_version": 1}
    progress.update({"status": status, "updated_at": utc_now(), "error": error})
    atomic_write_json(path, progress)


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def file_identity(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "path": str(path),
        "size_bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "inode": stat.st_ino,
    }


def fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def validate_job_name(name: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise SystemExit("--name must contain only letters, digits, dot, underscore or hyphen")


def job_paths(name: str, job_dir: Path) -> dict[str, Path]:
    base = f"vergex_export_{name}"
    return {
        "pid": job_dir / f"{base}.pid",
        "log": job_dir / f"{base}.log",
        "metadata": job_dir / f"{base}.json",
        "progress": job_dir / f"{base}.progress.json",
    }


def read_pid(path: Path) -> int | None:
    try:
        value = int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return value if value > 0 else None


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def is_worker_process(pid: int) -> bool:
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except OSError:
        return False
    return str(SCRIPT_PATH).encode("utf-8") in command and b" run " in b" " + command + b" "


if __name__ == "__main__":
    raise SystemExit(main())
