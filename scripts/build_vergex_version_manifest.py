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

from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.version_manifest import build_vergex_version_manifest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Freeze lightweight Vergex system-prompt version boundaries."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--agents", nargs="+", default=["ai500", "Nexus"])
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--minimum-code-requests", type=int, default=30)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    manifest = build_vergex_version_manifest(
        args.db,
        agents=args.agents,
        batch_size=args.batch_size,
        minimum_code_requests=args.minimum_code_requests,
        git_commit=_git_commit(),
    )
    write_json_artifact(args.output, manifest, refuse_overwrite=True)
    print(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


if __name__ == "__main__":
    raise SystemExit(main())
