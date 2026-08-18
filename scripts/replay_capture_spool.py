#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.proxy.config import ProxyConfig
from alpha_backtest_lab.proxy.spool_replay import replay_pending


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def main(argv: list[str] | None = None) -> int:
    env_cfg = ProxyConfig.from_env()
    parser = argparse.ArgumentParser(
        description="Replay pending proxy capture spool records.",
    )
    parser.add_argument("--db", default=env_cfg.db_path)
    parser.add_argument("--spool-dir", default=env_cfg.capture_spool_dir)
    parser.add_argument("--limit", type=_positive_int, default=None)
    args = parser.parse_args(argv)

    def report_error(path: Path, exc: Exception) -> None:
        print(f"replay failed path={path} error={exc}", file=sys.stderr)

    summary = replay_pending(
        db_path=args.db,
        spool_dir=args.spool_dir,
        limit=args.limit,
        on_error=report_error,
    )
    print(
        "capture spool replay "
        f"attempted={summary.attempted} "
        f"replayed={summary.replayed} "
        f"failed={summary.failed} "
        f"skipped={summary.skipped} "
        f"remaining={summary.remaining}"
    )
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
