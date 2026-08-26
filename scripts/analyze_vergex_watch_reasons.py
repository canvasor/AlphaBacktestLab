#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact


REASON_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "edge_mismatch",
        re.compile(
            r"not at (?:the )?(?:range )?edge|near (?:the )?mid(?:point|-range|dle)|"
            r"mid-range|middle of (?:the )?range|not (?:in )?(?:the )?(?:lower|upper) 25|"
            r"not clearly (?:at |in )?(?:the )?(?:lower|upper) 25|"
            r"mixed.{0,160}(?:not clear|no clear)|no clear edge",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "trend_or_ema_regime",
        re.compile(
            r"range break|breakdown|breakout|strong (?:up|down)trend|"
            r"not a (?:stable )?range|trending strongly|"
            r"ema.{0,100}(?:not tangled|diverg|separat|strongly)|"
            r"(?:not tangled|diverg|separat).{0,100}ema",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "confirmation_missing",
        re.compile(
            r"no (?:clear |strong )?(?:reversal )?confirmation|"
            r"insufficient confirmation|lack(?:s|ing)? confirmation|"
            r"not enough confirmation|not a clean (?:long|short|setup)|"
            r"rsi.{0,100}(?:not|but|without).{0,50}(?:turn|oversold|overbought)|"
            r"rsi (?:is )?not|"
            r"macd.{0,100}(?:not|still|strong|positive|negative).{0,50}"
            r"(?:weak|improv|turn|confirm|diverg)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "atr_expanding_only",
        re.compile(
            r"atr.{0,100}(?:expand|not contract|above 1)|"
            r"(?:expand|not contract).{0,100}atr",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
)
STATIC_CANDIDATE_MODES = frozenset(
    {
        "static_candidate_stratified_development",
        "static_candidate_v2_stratified_development",
    }
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Classify cached Static candidate LLM watch reasons without LLM calls."
    )
    parser.add_argument("--report", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--output", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report_path = Path(args.report)
    cache_path = Path(args.cache)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    analysis = analyze_watch_reasons(report, cache_path)
    analysis["source"] = {
        "report": str(report_path),
        "report_sha256": _sha256(report_path),
        "cache": str(cache_path),
        "cache_sha256": _sha256(cache_path),
    }
    write_json_artifact(args.output, analysis)
    print(json.dumps(analysis, ensure_ascii=False, indent=2))
    return 0


def analyze_watch_reasons(
    report: dict[str, Any], cache_path: Path
) -> dict[str, Any]:
    run = report.get("run", {})
    window = run.get("window", {})
    sampling = run.get("decision_sampling", {})
    policy = report.get("policies", {}).get("llm", {})
    selected = sampling.get("selected", [])
    decisions = policy.get("decision_samples", [])
    sampling_mode = sampling.get("mode")
    if sampling_mode not in STATIC_CANDIDATE_MODES:
        raise ValueError("report is not a Static candidate development run")
    if window.get("kind") != "development_research" or window.get(
        "deployment_eligible"
    ) is not False:
        raise ValueError("watch analysis requires an isolated development report")
    if not isinstance(selected, list) or not isinstance(decisions, list):
        raise ValueError("report is missing candidate selections or decision samples")
    cached = _read_cache(cache_path)
    if len(cached) != len(selected) or len(cached) != len(decisions):
        raise ValueError(
            "cache, candidate selection, and decision sample counts must match exactly"
        )

    primary_counts: Counter[str] = Counter()
    label_counts: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    symbol_matches = 0
    records: list[dict[str, Any]] = []
    for index, (content, candidate, decision) in enumerate(
        zip(cached, selected, decisions), 1
    ):
        message = _message(content)
        action, model_symbol = _single_tool_call(message)
        expected_actions = decision.get("actions")
        if expected_actions != [action]:
            raise ValueError(f"cached action mismatch at decision {index}")
        if candidate.get("market_time") != decision.get("market_time"):
            raise ValueError(f"candidate time mismatch at decision {index}")
        candidate_symbol = str(candidate.get("symbol", ""))
        reasoning = str(message.get("content") or "")
        target_reasoning = _symbol_section(reasoning, candidate_symbol)
        labels = _reason_labels(reasoning, target_reasoning, action)
        primary = _primary_reason(reasoning, labels, action)
        if action == "watch":
            primary_counts[primary] += 1
            label_counts.update(labels)
        action_counts[action] += 1
        symbol_matches += int(model_symbol == candidate_symbol)
        records.append(
            {
                "index": index,
                "request_id": int(candidate["request_id"]),
                "market_time": str(candidate["market_time"]),
                "candidate_symbol": candidate_symbol,
                "candidate_side": str(candidate.get("side", "")),
                "model_action": action,
                "model_symbol": model_symbol,
                "candidate_symbol_matched": model_symbol == candidate_symbol,
                "reasoning_present": bool(reasoning.strip()),
                "target_section_present": bool(target_reasoning.strip()),
                "primary_reason": primary,
                "reason_labels": labels,
            }
        )

    watch_count = action_counts.get("watch", 0)
    return {
        "schema_version": 1,
        "analysis": {
            "mode": "offline_cached_response_classification",
            "llm_calls": 0,
            "scope": "candidate_symbol_section_only",
            "classification": "deterministic_regex_multilabel_with_ordered_primary_reason",
            "cache_alignment": "sequential_created_at_then_rowid",
            "sampling_mode": sampling_mode,
            "development_only": True,
            "deployment_eligible": False,
        },
        "summary": {
            "decisions": len(records),
            "watch_decisions": watch_count,
            "actions": dict(sorted(action_counts.items())),
            "candidate_symbol_matches": symbol_matches,
            "candidate_symbol_mismatches": len(records) - symbol_matches,
            "candidate_symbol_match_ratio": symbol_matches / len(records)
            if records
            else 0.0,
            "watch_primary_reasons": dict(sorted(primary_counts.items())),
            "watch_reason_labels": dict(sorted(label_counts.items())),
        },
        "records": records,
    }


def _read_cache(path: Path) -> list[str]:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute(
            "SELECT content FROM llm_replay_cache ORDER BY created_at, rowid"
        )
        return [str(row[0]) for row in rows]
    finally:
        connection.close()


def _message(content: str) -> dict[str, Any]:
    payload = json.loads(content)
    try:
        message = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("cached response has no assistant message") from exc
    if not isinstance(message, dict):
        raise ValueError("cached assistant message must be an object")
    return message


def _single_tool_call(message: dict[str, Any]) -> tuple[str, str]:
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1:
        raise ValueError("Static cached response must contain exactly one tool call")
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    if not isinstance(function, dict):
        raise ValueError("cached tool call has no function")
    arguments = function.get("arguments")
    if not isinstance(arguments, dict):
        raise ValueError("cached tool arguments must be an object")
    return str(function.get("name", "")), str(arguments.get("symbol", ""))


def _symbol_section(reasoning: str, symbol: str) -> str:
    if not symbol:
        return ""
    match = re.search(
        rf"\*\*{re.escape(symbol)}\*\*\s*:(.*?)"
        rf"(?=\n\s*\*\*[A-Z0-9]+(?:USDT|USDC)\*\*\s*:|\Z)",
        reasoning,
        re.IGNORECASE | re.DOTALL,
    )
    return match.group(1) if match else ""


def _reason_labels(reasoning: str, target: str, action: str) -> list[str]:
    if action != "watch" or not reasoning.strip():
        return []
    return [name for name, pattern in REASON_PATTERNS if pattern.search(target)]


def _primary_reason(reasoning: str, labels: list[str], action: str) -> str:
    if action != "watch":
        return "opened_position"
    if not reasoning.strip():
        return "missing_rationale"
    return labels[0] if labels else "undetermined"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
