#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import (
    audit_vergex_agents,
    build_capture_manifest,
    write_json_artifact,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit daily Vergex samples with indexed, read-only database queries."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--agents", nargs="+", default=["ai500", "Nexus"])
    parser.add_argument("--start", help="Inclusive ISO-8601 capture timestamp.")
    parser.add_argument("--end", help="Exclusive ISO-8601 capture timestamp.")
    parser.add_argument("--max-samples-per-agent", type=int)
    parser.add_argument("--all-requests", action="store_true", help="Stream every matching request body.")
    parser.add_argument("--max-requests-per-agent", type=int)
    parser.add_argument("--sample-per-day", type=int, default=1, choices=[1])
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--output", help="Optional JSON report path.")
    parser.add_argument("--manifest", help="Optional immutable capture manifest path.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = audit_vergex_agents(
        args.db,
        agents=args.agents,
        start=args.start,
        end=args.end,
        max_samples_per_agent=args.max_samples_per_agent,
        sampling="all" if args.all_requests else "daily",
        max_requests_per_agent=args.max_requests_per_agent,
        batch_size=args.batch_size,
        git_commit=_git_commit(),
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        write_json_artifact(args.output, report)
    if args.manifest:
        if args.all_requests:
            raise ValueError("immutable capture manifests require daily sampling")
        write_json_artifact(args.manifest, build_capture_manifest(report), refuse_overwrite=True)
    return 0


def _git_commit() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
