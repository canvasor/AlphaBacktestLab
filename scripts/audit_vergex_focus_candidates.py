#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.candidate_quality import (
    CandidateQualityError,
    build_focus_candidate_report,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit the retained AI500 and HugeIncrease candidates from reports."
    )
    parser.add_argument("--ai500-development", required=True)
    parser.add_argument("--ai500-forward", required=True)
    parser.add_argument("--hugeincrease-walkforward", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--maximum-unverifiable-exit-ratio", type=float, default=0.10)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    sources = {
        "ai500_development": args.ai500_development,
        "ai500_forward": args.ai500_forward,
        "hugeincrease_walkforward": args.hugeincrease_walkforward,
    }
    try:
        report = build_focus_candidate_report(
            ai500_development=_load_json(args.ai500_development),
            ai500_forward=_load_json(args.ai500_forward),
            hugeincrease_walkforward=_load_json(args.hugeincrease_walkforward),
            source_reports=sources,
            maximum_unverifiable_exit_ratio=args.maximum_unverifiable_exit_ratio,
        )
        write_json_artifact(args.output, report)
    except (CandidateQualityError, OSError, json.JSONDecodeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print(
        json.dumps(
            {
                "output": args.output,
                "ordered_agents": report["selection"]["ordered_agents"],
                "statuses": {
                    name: candidate["status"]
                    for name, candidate in report["active_candidates"].items()
                },
                "deployment_allowed": report["selection"]["deployment_allowed"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_json(path: str) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise CandidateQualityError(f"report root must be an object: {path}")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
