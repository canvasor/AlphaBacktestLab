#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def update_latest_link(latest_link: Path, log_path: Path) -> None:
    if latest_link.exists() or latest_link.is_symlink():
        latest_link.unlink()
    try:
        target = log_path.relative_to(latest_link.parent)
    except ValueError:
        target = log_path
    latest_link.symlink_to(target)


def build_foreground_command(args: argparse.Namespace, python_executable: str | None = None) -> list[str]:
    command = [
        python_executable or sys.executable,
        str(ROOT / "scripts" / "run_proxy.py"),
        "--db",
        args.db,
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--mode",
        args.mode,
    ]
    if args.api_key:
        command.extend(["--api-key", args.api_key])
    if args.no_auth:
        command.append("--no-auth")
    elif args.require_auth:
        command.append("--require-auth")
    return command


def main(argv: list[str] | None = None) -> int:
    effective_argv = argv if argv is not None else sys.argv[1:]
    if effective_argv and effective_argv[0] in {"start", "status", "stop"}:
        command, rest = effective_argv[0], effective_argv[1:]
        if command == "status":
            return _do_status(parse_control_args(rest))
        if command == "stop":
            return _do_stop(parse_control_args(rest, include_wait=True))
        return launch_background(parse_start_args(rest))
    return launch_background(parse_start_args(effective_argv))


def parse_start_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run AlphaBacktestLab LLM proxy as a logout-safe background service.")
    parser.add_argument("--db", default=_first_env("ALPHA_PROXY_DB", "VERGEX_PROXY_DB", default="alpha_backtest_lab.sqlite"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=30007)
    parser.add_argument("--mode", choices=["capture", "debug"], default=_first_env("ALPHA_PROXY_MODE", "VERGEX_PROXY_MODE", default="capture"))
    parser.add_argument("--api-key", default=_first_env("ALPHA_PROXY_API_KEY", "VERGEX_PROXY_API_KEY", default=None))
    parser.add_argument(
        "--require-auth",
        action="store_true",
        default=bool(_first_env("ALPHA_PROXY_API_KEY", "VERGEX_PROXY_API_KEY", default="")) or _env_bool_any(("ALPHA_PROXY_REQUIRE_AUTH", "VERGEX_PROXY_REQUIRE_AUTH"), False),
        help="Require Authorization: Bearer or X-Api-Key on all routes.",
    )
    parser.add_argument("--no-auth", action="store_true", help="Disable local proxy auth; do not use on public network.")
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--log-name", default=None)
    parser.add_argument("--foreground", action="store_true", help="Run in current shell instead of background.")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    if args.foreground:
        args.log_dir = args.log_dir
    return args


def parse_control_args(argv: list[str], include_wait: bool = False) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Control background AlphaBacktestLab LLM proxy service.")
    parser.add_argument("--port", type=int, default=30007)
    parser.add_argument("--log-dir", default="logs")
    if include_wait:
        parser.add_argument("--wait", type=int, default=5, help="Seconds to wait after SIGTERM before SIGKILL")
    return parser.parse_args(argv)


def launch_background(args: argparse.Namespace) -> int:
    if args.foreground:
        return run_foreground(args)

    log_dir = (ROOT / args.log_dir).resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_name = args.log_name or f"alpha_proxy_{args.port}_{timestamp}.log"
    log_path = log_dir / log_name

    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "start",
        "--foreground",
        "--db",
        args.db,
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--mode",
        args.mode,
        "--log-dir",
        args.log_dir,
        "--python",
        args.python,
    ]
    if args.api_key:
        command.extend(["--api-key", args.api_key])
    if args.no_auth:
        command.append("--no-auth")
    elif args.require_auth:
        command.append("--require-auth")

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    with log_path.open("ab", buffering=0) as log_file:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )

    pid_path = log_dir / f"alpha_proxy_{args.port}_{timestamp}.pid"
    pid_path.write_text(str(process.pid), encoding="utf-8")
    latest_link = log_dir / f"latest_alpha_proxy_{args.port}.log"
    update_latest_link(latest_link, log_path)

    print(f"started alpha proxy pid={process.pid}")
    print(f"mode: {args.mode}")
    print(f"url: http://{args.host}:{args.port}")
    print(f"log: {log_path}")
    print(f"pid: {pid_path}")
    print(f"latest: {latest_link}")
    print(f"tail: tail -f {log_path}")
    return 0


def run_foreground(args: argparse.Namespace) -> int:
    from alpha_backtest_lab.proxy.logging_config import setup_logging

    logger = setup_logging()
    command = build_foreground_command(args, python_executable=args.python)
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    logger.info("foreground command: %s", " ".join(command))
    completed = subprocess.run(command, cwd=ROOT, check=False, env=env)
    _cleanup_own_pid(args)
    return completed.returncode


def _cleanup_own_pid(args: argparse.Namespace) -> None:
    log_dir = (ROOT / args.log_dir).resolve()
    if not log_dir.exists():
        return
    own_pid = os.getpid()
    for pid_path in log_dir.glob(f"alpha_proxy_{args.port}_*.pid"):
        try:
            recorded = int(pid_path.read_text(encoding="utf-8").strip())
            if recorded == own_pid:
                pid_path.unlink(missing_ok=True)
                print(f"[alpha-proxy-job] cleaned pid file {pid_path}")
                return
        except Exception:
            pass


def _do_status(args: argparse.Namespace) -> int:
    log_dir = (ROOT / args.log_dir).resolve()
    if not log_dir.exists():
        print(f"no log dir: {log_dir}")
        return 1

    pid_files = _pid_files(log_dir, args.port)
    latest_link = log_dir / f"latest_alpha_proxy_{args.port}.log"
    if not pid_files:
        print(f"no pid files for alpha proxy port={args.port}")
        if latest_link.exists():
            print(f"latest log: {latest_link}")
        return 1

    pid_path = pid_files[0]
    pid = _read_pid(pid_path)
    if pid is None:
        print(f"invalid pid file: {pid_path}")
        return 1

    running = _is_running(pid)
    print(f"alpha_proxy port={args.port} pid={pid} status={'running' if running else 'not running'}")
    print(f"pid file: {pid_path}")
    if latest_link.exists():
        print(f"latest log: {latest_link}")
    return 0 if running else 1


def _do_stop(args: argparse.Namespace) -> int:
    log_dir = (ROOT / args.log_dir).resolve()
    if not log_dir.exists():
        print(f"no log dir: {log_dir}")
        return 1

    stopped = 0
    for pid_path in _pid_files(log_dir, args.port):
        pid = _read_pid(pid_path)
        if pid is None:
            pid_path.unlink(missing_ok=True)
            continue
        if not _is_running(pid):
            pid_path.unlink(missing_ok=True)
            continue

        print(f"stopping alpha proxy pid={pid} port={args.port} ...")
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        deadline = time.time() + args.wait
        while time.time() < deadline and _is_running(pid):
            time.sleep(0.5)

        if _is_running(pid):
            print(f"pid={pid} still alive, sending SIGKILL ...")
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(1)

        if _is_running(pid):
            print(f"warning: pid={pid} may still be alive")
        else:
            print(f"pid={pid} stopped")
        pid_path.unlink(missing_ok=True)
        stopped += 1

    print(f"stopped {stopped} alpha proxy job(s) for port={args.port}")
    return 0 if stopped else 1


def _pid_files(log_dir: Path, port: int) -> list[Path]:
    return sorted(
        log_dir.glob(f"alpha_proxy_{port}_*.pid"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def _read_pid(pid_path: Path) -> int | None:
    try:
        return int(pid_path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _first_env(*names: str, default: str | None = None) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _env_bool_any(names: tuple[str, ...], default: bool) -> bool:
    for name in names:
        raw = os.getenv(name)
        if raw is None:
            continue
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return default


if __name__ == "__main__":
    raise SystemExit(main())
