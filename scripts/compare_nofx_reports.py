#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx.comparison import compare_counterfactual_reports


MAX_REPORT_BYTES = 10 * 1024 * 1024


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare completed code and LLM reports without provider calls."
    )
    parser.add_argument("--code-report", required=True)
    parser.add_argument("--llm-report", required=True)
    parser.add_argument("--external-audit", required=True)
    parser.add_argument("--output", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    paths = {
        "code": Path(args.code_report),
        "llm": Path(args.llm_report),
        "external_audit": Path(args.external_audit),
    }
    loaded = {name: _load_bounded(path) for name, path in paths.items()}
    report = compare_counterfactual_reports(
        loaded["code"],
        loaded["llm"],
        loaded["external_audit"],
    )
    report["artifacts"] = {
        name: {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
        }
        for name, path in paths.items()
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(rendered + "\n", encoding="utf-8")
    temporary.replace(output)
    return 0


def _load_bounded(path: Path) -> dict[str, object]:
    size = path.stat().st_size
    if size > MAX_REPORT_BYTES:
        raise SystemExit(f"report exceeds {MAX_REPORT_BYTES} byte limit: {path}")
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise SystemExit(f"report must contain a JSON object: {path}")
    return body


if __name__ == "__main__":
    raise SystemExit(main())
