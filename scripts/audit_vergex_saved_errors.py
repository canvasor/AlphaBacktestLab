#!/usr/bin/env python3
"""Bounded read-only source checks and cached response syntax audit; no replay."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from alpha_backtest_lab.vergex.actions import VergexActionError, parse_action_response
from alpha_backtest_lab.vergex.audit import write_json_artifact, REPORT_MAX_BYTES


def connect(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--report", default="reports/vergex/post-freeze-20260914/ai500-llm.json")
    parser.add_argument("--cache", default="reports/vergex/post-freeze-20260914/ai500-llm-cache.sqlite")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if Path(args.output).exists():
        raise SystemExit("output must not exist")
    path = Path(args.report)
    if path.stat().st_size > REPORT_MAX_BYTES:
        raise SystemExit("report too large")
    raw = path.read_bytes()
    report = json.loads(raw)
    source_samples = []
    conn = connect(args.db)
    try:
        samples = [("parse", e) for e in report["data"]["errors"] if e["code"] == "missing_current_price"]
        samples += [("policy", e) for e in report["policies"]["llm"].get("errors", []) if e["error"].startswith("symbol_not_available:")]
        if len(samples) > 70:
            raise SystemExit("source sample budget exceeded")
        for kind, error in samples:
            symbol = error["error"].split(":", 1)[1].strip().split()[0]
            row = conn.execute(
                "SELECT user_prompt FROM proxy_llm_requests WHERE id=? AND platform_name='Vergex' AND agent_name='ai500'",
                (error["request_id"],),
            ).fetchone()
            if row is None:
                raise SystemExit(f"source request missing: {error['request_id']}")
            text = row[0]
            match = re.search(r"(?m)^###\s+" + re.escape(symbol) + r"\s*$", text)
            section = text[match.end():].split("\n### ", 1)[0].split("####", 1)[0] if match else ""
            line = next((line.strip() for line in section.splitlines() if line.startswith("- Current Price:")), None)
            source_samples.append({
                "kind": kind, "request_id": error["request_id"], "symbol": symbol,
                "user_prompt_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "symbol_present": match is not None, "overview_price_line": line,
                "fallback_note": bool(line and "kline_close_fallback" in line),
                "price_warning": bool(line and "WARNING:" in line),
            })
    finally:
        conn.close()
    cache = connect(args.cache)
    counts, action_counts, examples = Counter(), Counter(), []
    cursor = ""
    try:
        while True:
            rows = cache.execute(
                "SELECT cache_key, content FROM llm_replay_cache WHERE cache_key>? ORDER BY cache_key LIMIT 4", (cursor,)
            ).fetchall()
            if not rows:
                break
            cursor = rows[-1][0]
            for key, content in rows:
                counts["responses"] += 1
                if counts["responses"] > 5000:
                    raise SystemExit("cache scan exceeds 5000-row audit budget")
                try:
                    actions = parse_action_response(content, managed_risk=True)
                except VergexActionError as exc:
                    counts["syntax_invalid"] += 1
                    counts["error_" + exc.code] += 1
                    if len(examples) < 20:
                        examples.append({"cache_key": key, "error_code": exc.code})
                else:
                    counts["syntax_valid"] += 1
                    action_counts.update(a.name for a in actions)
    finally:
        cache.close()
    output = {
        "schema_version": 1, "research_only": True, "provider_calls": 0,
        "report": args.report, "report_sha256": hashlib.sha256(raw).hexdigest(),
        "source_reads": "read-only/query-only primary-key single-row fetches, <=70",
        "cache_reads": "read-only/query-only keyset batches of 4, <=5000",
        "source_samples": source_samples, "cache_counts": dict(counts),
        "cache_actions_before_context_validation": dict(action_counts), "syntax_error_examples": examples,
        "limitations": [
            "Cache has no request id or prompt payload. No response-to-source or position-state mapping was inferred.",
            "Syntax validity excludes candidate/position/managed-risk checks and cannot reconstruct all 30 historical invalid responses.",
            "Source inspection covers saved error samples, not every source request. No portfolio replay performed.",
        ],
    }
    write_json_artifact(args.output, output, refuse_overwrite=True)
    print(json.dumps({"output": args.output, "source_samples": len(source_samples), "cache_counts": dict(counts)}))


if __name__ == "__main__":
    main()
