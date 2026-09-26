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
BACKTEST_SCRIPT = ROOT / "scripts" / "run_vergex_llm_backtest.py"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a logout-safe Vergex LLM backtest job."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "stop"):
        command = commands.add_parser(name)
        command.add_argument("--name", required=True)
        command.add_argument("--log-dir", default="logs/vergex_llm_jobs")
        if name == "start":
            command.add_argument("backtest_args", nargs=argparse.REMAINDER)
        if name == "stop":
            command.add_argument("--wait", type=float, default=10.0)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_name(args.name)
    log_dir = (ROOT / args.log_dir).resolve()
    if args.command == "start":
        return start_job(args.name, log_dir, _normalized_backtest_args(args.backtest_args))
    if args.command == "status":
        return show_status(args.name, log_dir)
    return stop_job(args.name, log_dir, wait_seconds=args.wait)


def start_job(name: str, log_dir: Path, backtest_args: list[str]) -> int:
    _validate_backtest_args(backtest_args)
    log_dir.mkdir(parents=True, exist_ok=True)
    paths = _job_paths(name, log_dir)
    existing = _read_pid(paths["pid"])
    if existing is not None and _is_job_process(existing):
        raise SystemExit(f"Vergex LLM job already running: name={name} pid={existing}")
    paths["pid"].unlink(missing_ok=True)

    command = ["nice", "-n", "10", sys.executable, str(BACKTEST_SCRIPT), *backtest_args]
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
    time.sleep(0.2)
    if process.poll() is not None:
        raise SystemExit(f"job exited during launch; inspect log: {paths['log']}")
    paths["pid"].write_text(str(process.pid), encoding="ascii")
    paths["metadata"].write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": name,
                "pid": process.pid,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "command": command,
                "output": _argument_value(backtest_args, "--output"),
                "cache": _argument_value(backtest_args, "--cache"),
                "log": str(paths["log"]),
            },
            ensure_ascii=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"started Vergex LLM job name={name} pid={process.pid}")
    print(f"log: {paths['log']}")
    print(f"output: {_argument_value(backtest_args, '--output')}")
    print(f"cache: {_argument_value(backtest_args, '--cache')}")
    print(f"status: {sys.executable} {Path(__file__).resolve()} status --name {name}")
    return 0


def show_status(name: str, log_dir: Path) -> int:
    paths = _job_paths(name, log_dir)
    pid = _read_pid(paths["pid"])
    running = pid is not None and _is_job_process(pid)
    print(
        f"Vergex LLM job name={name} pid={pid if pid is not None else 'unknown'} "
        f"status={'running' if running else 'not-running'}"
    )
    print(f"log: {paths['log']}")
    if paths["metadata"].is_file():
        metadata = json.loads(paths["metadata"].read_text())
        print(f"output: {metadata.get('output')}")
        print(f"cache: {metadata.get('cache')}")
        print(f"metadata: {paths['metadata']}")
    return 0 if running else 1


def stop_job(name: str, log_dir: Path, *, wait_seconds: float) -> int:
    if wait_seconds < 0:
        raise SystemExit("--wait cannot be negative")
    paths = _job_paths(name, log_dir)
    pid = _read_pid(paths["pid"])
    if pid is None or not _is_job_process(pid):
        print(f"Vergex LLM job is not running: name={name}")
        return 1
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and _is_job_process(pid):
        time.sleep(0.2)
    if _is_job_process(pid):
        os.killpg(pid, signal.SIGKILL)
    paths["pid"].unlink(missing_ok=True)
    print(f"stopped Vergex LLM job name={name} pid={pid}")
    return 0


def _normalized_backtest_args(values: list[str]) -> list[str]:
    return values[1:] if values[:1] == ["--"] else values


def _validate_backtest_args(values: list[str]) -> None:
    required = ("--execute-llm", "--output", "--cache")
    missing = [value for value in required if value not in values]
    if missing:
        raise SystemExit(
            "background LLM jobs require explicit arguments: " + ", ".join(missing)
        )


    for flag in ("--output", "--cache"):
        _argument_value(values, flag)


def _argument_value(values: list[str], flag: str) -> str:
    try:
        value = values[values.index(flag) + 1]
    except (ValueError, IndexError) as exc:
        raise SystemExit(f"{flag} requires an explicit value") from exc
    if value.startswith("--"):
        raise SystemExit(f"{flag} requires an explicit value")
    return value


def _validate_name(name: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise SystemExit("--name must contain only letters, digits, dot, underscore or hyphen")


def _job_paths(name: str, log_dir: Path) -> dict[str, Path]:
    base = f"vergex_llm_{name}"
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


def _is_job_process(pid: int) -> bool:
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except OSError:
        return False
    return str(BACKTEST_SCRIPT).encode("utf-8") in command


if __name__ == "__main__":
    raise SystemExit(main())
