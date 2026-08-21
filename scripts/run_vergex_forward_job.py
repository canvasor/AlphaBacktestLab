#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
FORWARD_SCRIPT = ROOT / "scripts" / "run_vergex_forward.py"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a logout-safe persistent Vergex forward shadow job."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "stop"):
        command = commands.add_parser(name)
        command.add_argument("--name", required=True)
        command.add_argument("--log-dir", default="logs/vergex_forward_jobs")
        if name == "start":
            command.add_argument("forward_args", nargs=argparse.REMAINDER)
        if name == "stop":
            command.add_argument("--wait", type=float, default=30.0)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_name(args.name)
    log_dir = (ROOT / args.log_dir).resolve()
    if args.command == "start":
        return start_job(args.name, log_dir, _normalized_forward_args(args.forward_args))
    if args.command == "status":
        return show_status(args.name, log_dir)
    return stop_job(args.name, log_dir, wait_seconds=args.wait)


def start_job(name: str, log_dir: Path, forward_args: list[str]) -> int:
    _validate_forward_args(forward_args)
    log_dir.mkdir(parents=True, exist_ok=True)
    paths = _job_paths(name, log_dir)
    existing = _read_pid(paths["pid"])
    if existing is not None and _is_job_process(existing):
        raise SystemExit(f"Vergex forward job already running: name={name} pid={existing}")
    paths["pid"].unlink(missing_ok=True)

    command = [sys.executable, str(FORWARD_SCRIPT), *forward_args]
    artifacts = {
        flag.removeprefix("--"): _argument_value(forward_args, flag)
        for flag in ("--state", "--report", "--cache")
    }
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    with paths["log"].open("ab", buffering=0) as log_file:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
    paths["pid"].write_text(str(process.pid), encoding="ascii")
    paths["metadata"].write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": name,
                "pid": process.pid,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "command": command,
                "log": str(paths["log"]),
                "artifacts": artifacts,
            },
            ensure_ascii=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    time.sleep(0.2)
    if process.poll() is not None:
        raise SystemExit(
            f"Vergex forward job exited during launch; inspect log: {paths['log']}"
        )
    print(f"started Vergex forward job name={name} pid={process.pid}")
    print(f"log: {paths['log']}")
    print(f"state: {artifacts['state']}")
    print(f"report: {artifacts['report']}")
    print(f"status: {sys.executable} {Path(__file__).resolve()} status --name {name}")
    return 0


def show_status(name: str, log_dir: Path) -> int:
    paths = _job_paths(name, log_dir)
    pid = _read_pid(paths["pid"])
    running = pid is not None and _is_job_process(pid)
    print(
        f"Vergex forward job name={name} pid={pid if pid is not None else 'unknown'} "
        f"status={'running' if running else 'not-running'}"
    )
    print(f"log: {paths['log']}")
    metadata = _read_metadata(paths["metadata"])
    if metadata is not None:
        artifacts = metadata.get("artifacts", {})
        for key in ("state", "report", "cache"):
            if isinstance(artifacts, dict) and artifacts.get(key):
                print(f"{key}: {artifacts[key]}")
        print(f"metadata: {paths['metadata']}")
    return 0 if running else 1


def stop_job(name: str, log_dir: Path, *, wait_seconds: float) -> int:
    if wait_seconds < 0:
        raise SystemExit("--wait cannot be negative")
    paths = _job_paths(name, log_dir)
    pid = _read_pid(paths["pid"])
    if pid is None or not _is_job_process(pid):
        print(f"Vergex forward job is not running: name={name}")
        return 1
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and _is_job_process(pid):
        time.sleep(0.2)
    if _is_job_process(pid):
        raise SystemExit(
            f"job did not checkpoint and exit within {wait_seconds:g}s; "
            "it remains running so state is not forcefully corrupted"
        )
    paths["pid"].unlink(missing_ok=True)
    print(f"stopped Vergex forward job name={name} pid={pid}")
    return 0


def _normalized_forward_args(values: list[str]) -> list[str]:
    return values[1:] if values[:1] == ["--"] else values


def _validate_forward_args(values: list[str]) -> None:
    required = (
        "--execute-llm",
        "--walkforward-report",
        "--candidate-report",
        "--candidate-sha256",
        "--forward-start",
        "--state",
        "--report",
        "--cache",
    )
    missing = [value for value in required if value not in values]
    if missing:
        raise SystemExit(
            "background forward jobs require explicit arguments: " + ", ".join(missing)
        )
    if "--preflight" in values or "--once" in values:
        raise SystemExit("persistent forward jobs cannot use --preflight or --once")
    for flag in required[1:]:
        _argument_value(values, flag)


def _argument_value(values: list[str], flag: str) -> str:
    try:
        index = values.index(flag)
        value = values[index + 1]
    except (ValueError, IndexError) as exc:
        raise SystemExit(f"{flag} requires an explicit value") from exc
    if value.startswith("--"):
        raise SystemExit(f"{flag} requires an explicit value")
    return value


def _validate_name(name: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise SystemExit("--name must contain only letters, digits, dot, underscore or hyphen")


def _job_paths(name: str, log_dir: Path) -> dict[str, Path]:
    base = f"vergex_forward_{name}"
    return {
        "pid": log_dir / f"{base}.pid",
        "log": log_dir / f"{base}.log",
        "metadata": log_dir / f"{base}.json",
    }


def _read_pid(path: Path) -> int | None:
    try:
        value = int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return value if value > 0 else None


def _read_metadata(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _is_job_process(pid: int) -> bool:
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except OSError:
        return False
    return str(FORWARD_SCRIPT).encode("utf-8") in command


if __name__ == "__main__":
    raise SystemExit(main())
