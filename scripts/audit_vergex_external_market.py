#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.market import RollingMarketState
from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.external_market import (
    BINANCE_ARCHIVE_BASE_URL,
    BinanceFuturesArchiveClient,
    ExternalMarketError,
    ExternalPriceAudit,
    PriceAuditThresholds,
    floor_timeframe,
    planned_archive_calls,
)
from alpha_backtest_lab.vergex.parser import VergexPromptError, parse_vergex_prompt
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Compare first-observed Vergex prompt candles with bounded Binance USD-M data."
        )
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--oos-replay-report", required=True)
    parser.add_argument("--walkforward-report")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--base-url", default=BINANCE_ARCHIVE_BASE_URL)
    parser.add_argument("--timeout-seconds", type=float, default=20.0)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--max-network-calls", type=int, default=300)
    parser.add_argument("--delay-seconds", type=float, default=0.02)
    parser.add_argument("--max-archive-mib", type=float, default=8.0)
    parser.add_argument("--max-csv-mib", type=float, default=32.0)
    parser.add_argument("--minimum-matched-candles", type=int, default=100)
    parser.add_argument("--minimum-internal-match-ratio", type=float, default=0.98)
    parser.add_argument("--minimum-external-match-ratio", type=float, default=0.98)
    parser.add_argument("--minimum-prompt-parse-ratio", type=float, default=0.98)
    parser.add_argument("--maximum-close-p95-bps", type=float, default=50.0)
    parser.add_argument("--maximum-close-bps", type=float, default=200.0)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--output")
    parser.add_argument(
        "--execute-network",
        action="store_true",
        help="Required acknowledgement for bounded public Binance market-data calls.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not 1 <= args.batch_size <= 8:
        raise SystemExit("--batch-size must be between 1 and 8")
    if args.max_archive_mib <= 0 or args.max_csv_mib <= 0:
        raise SystemExit("archive byte limits must be positive")
    try:
        thresholds = PriceAuditThresholds(
            minimum_matched_candles=args.minimum_matched_candles,
            minimum_internal_match_ratio=args.minimum_internal_match_ratio,
            minimum_external_match_ratio=args.minimum_external_match_ratio,
            minimum_prompt_parse_ratio=args.minimum_prompt_parse_ratio,
            maximum_close_p95_bps=args.maximum_close_p95_bps,
            maximum_close_bps=args.maximum_close_bps,
        )
        replay, frozen, requirements = _load_inputs(args)
    except (ValueError, ExternalMarketError) as exc:
        raise SystemExit(str(exc)) from exc

    agent = str(replay["agent"])
    profile = get_agent_profile(agent)
    timeframe = str(requirements[0]["timeframe"])
    oos_start = str(replay["split"]["start"])
    oos_end = str(replay["split"]["end"])
    audit_start = floor_timeframe(_parse_time(oos_start), timeframe)
    audit_end = _parse_time(oos_end)
    symbols = sorted({str(item["symbol"]).upper() for item in requirements})
    planned_calls = planned_archive_calls(
        symbols=symbols,
        timeframe=timeframe,
        start=audit_start,
        end=audit_end,
    )
    plan = {
        "provider": "binance-public-data-usdm",
        "base_url": args.base_url,
        "agent": agent,
        "timeframe": timeframe,
        "oos_start": oos_start,
        "oos_end": oos_end,
        "candle_start": audit_start.isoformat(),
        "candle_end": audit_end.isoformat(),
        "required_symbols": symbols,
        "planned_network_calls": planned_calls,
        "max_network_calls": args.max_network_calls,
        "database_access": "read-only/query-only; keyset body batches <= 8",
        "batch_size": args.batch_size,
        "max_archive_mib": args.max_archive_mib,
        "max_csv_mib": args.max_csv_mib,
    }
    if not args.execute_network:
        print(json.dumps({"network_execution_required": True, "plan": plan}, indent=2))
        return 4
    if planned_calls["maximum_with_daily_fallback"] > args.max_network_calls:
        raise SystemExit(
            f"worst-case {planned_calls['maximum_with_daily_fallback']} network calls exceed "
            f"--max-network-calls "
            f"{args.max_network_calls} before retry reserve"
        )

    try:
        client = BinanceFuturesArchiveClient(
            base_url=args.base_url,
            timeout_seconds=args.timeout_seconds,
            max_retries=args.max_retries,
            max_network_calls=args.max_network_calls,
            delay_seconds=args.delay_seconds,
            max_archive_bytes=int(args.max_archive_mib * 1024 * 1024),
            max_csv_bytes=int(args.max_csv_mib * 1024 * 1024),
        )
        fetched = {
            symbol: client.fetch(
                symbol,
                timeframe=timeframe,
                start=audit_start,
                end=audit_end,
            )
            for symbol in symbols
        }
    except (ValueError, ExternalMarketError, requests.RequestException) as exc:
        raise SystemExit(f"external market download failed: {exc}") from exc
    external = {symbol: candles for symbol, candles in fetched.items() if candles}
    supported = sorted(external)
    unsupported = sorted(set(symbols) - set(supported))
    audit = ExternalPriceAudit(
        external,
        start=audit_start,
        end=audit_end,
        thresholds=thresholds,
        source="binance-public-data-usdm",
        timeframe=timeframe,
        external_coverage_scope="observed",
    )

    source = VergexRequestSource(args.db, agent_name=agent, batch_size=args.batch_size)
    allowed_versions = frozenset(str(value) for value in frozen["versions"])
    selected = frozenset(symbols)
    market = RollingMarketState(
        max_bars_per_series=512,
        decision_delay_minutes=profile.decision_delay_minutes,
        decision_timeframe=timeframe,
    )
    counters = {
        "requests_seen": 0,
        "requests_parsed": 0,
        "parse_errors": 0,
        "version_skipped": 0,
        "requests_audited": 0,
    }
    for request in source.iter_requests(start=oos_start, end=oos_end):
        counters["requests_seen"] += 1
        if args.progress_every > 0 and counters["requests_seen"] % args.progress_every == 0:
            print(
                f"processed {counters['requests_seen']} bounded request bodies",
                file=sys.stderr,
                flush=True,
            )
        try:
            snapshot = parse_vergex_prompt(request)
        except VergexPromptError:
            counters["parse_errors"] += 1
            continue
        counters["requests_parsed"] += 1
        if snapshot.system_prompt_sha256 not in allowed_versions:
            counters["version_skipped"] += 1
            continue
        filtered = {
            symbol: item for symbol, item in snapshot.symbols.items() if symbol in selected
        }
        if not filtered:
            continue
        counters["requests_audited"] += 1
        update = market.observe(replace(snapshot, symbols=filtered), snapshot.market_time)
        for candle in update.completed_bars:
            audit.consume(candle)

    audit_report = audit.report(
        unsupported_symbols=unsupported,
        requests_seen=counters["requests_seen"],
        requests_parsed=counters["requests_parsed"],
    )
    symbol_gates = audit_report["by_symbol"]
    failed_symbols = sorted(
        symbol
        for symbol in supported
        if not bool(symbol_gates.get(symbol, {}).get("gate", {}).get("passed"))
    )
    failures = list(audit_report["gate"]["failures"])
    failures.extend(
        f"{symbol}: no Binance USD-M archive candles in the OOS window"
        for symbol in unsupported
    )
    if client.unresolved_archive_groups:
        failures.append(
            f"{client.unresolved_archive_groups} archive groups remained unavailable after fallback"
        )
    checks = {
        "oos_replay_metrics_match": bool(replay.get("metrics_match")),
        "all_required_symbols_available": not unsupported,
        "all_archive_groups_resolved": client.unresolved_archive_groups == 0,
        "all_required_symbols_passed": not unsupported and not failed_symbols,
        "prompt_price_audit": bool(audit_report["gate"]["passed"]),
    }
    if not checks["oos_replay_metrics_match"]:
        failures.append("frozen OOS replay metrics did not match")
    verified_symbols = sorted(
        symbol
        for symbol in supported
        if bool(symbol_gates.get(symbol, {}).get("gate", {}).get("passed"))
    )
    resolved_requirements = [
        {
            **item,
            "reference_status": (
                "verified"
                if str(item["symbol"]).upper() in verified_symbols
                else "missing"
                if str(item["symbol"]).upper() in unsupported
                else "failed"
            ),
            "reference_source": "binance-public-data-usdm",
        }
        for item in requirements
    ]
    integrity_passed = (
        checks["oos_replay_metrics_match"]
        and checks["all_archive_groups_resolved"]
        and (
            audit_report["prompt_parse_ratio"] is not None
            and audit_report["prompt_parse_ratio"]
            >= thresholds.minimum_prompt_parse_ratio
        )
    )
    report = {
        "schema_version": 1,
        "run": {
            "engine": "vergex_external_market_audit_v1",
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            **plan,
            "network_calls": client.network_calls,
            "downloaded_archives": client.downloaded_archives,
            "missing_archives": client.missing_archives,
            "unresolved_archive_groups": client.unresolved_archive_groups,
            "downloaded_bytes": client.downloaded_bytes,
            "oos_replay_report": args.oos_replay_report,
            "walkforward_report": str(_walkforward_path(args, replay)),
            "database_metadata_sha256": source.database_identity()["metadata_sha256"],
            "versions": sorted(allowed_versions),
        },
        "requirements": resolved_requirements,
        "prompt_stream": {
            **counters,
            "duplicate_candles_ignored": market.duplicate_candles,
            "conflicting_candles_ignored": market.conflicting_candles,
        },
        "audit": audit_report,
        "gate": {
            "passed": all(checks.values()),
            "integrity_passed": integrity_passed,
            "checks": checks,
            "verified_symbols": verified_symbols,
            "unsupported_symbols": unsupported,
            "failed_symbols": failed_symbols,
            "failures": list(dict.fromkeys(failures)),
            "action": (
                "external_market_verified"
                if all(checks.values())
                else "remain_in_research_mode"
            ),
        },
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        write_json_artifact(args.output, report)
        print(
            json.dumps(
                {
                    "output": args.output,
                    "agent": agent,
                    "network_calls": client.network_calls,
                    "downloaded_bytes": client.downloaded_bytes,
                    "overall": audit_report["overall"],
                    "gate": report["gate"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(rendered)
    return 0 if report["gate"]["passed"] else 2


def _load_inputs(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    replay = _load_json(Path(args.oos_replay_report), "OOS replay")
    if replay.get("schema_version") != 1 or replay.get("agent") not in {"ai500", "Nexus"}:
        raise ExternalMarketError("unsupported Vergex OOS replay report")
    frozen = _load_json(_walkforward_path(args, replay), "walk-forward")
    if frozen.get("schema_version") != 1:
        raise ExternalMarketError("unsupported Vergex walk-forward report")
    agent = replay["agent"]
    if frozen.get("run", {}).get("agent") != agent:
        raise ExternalMarketError("OOS replay and walk-forward agent mismatch")
    if sorted(replay.get("versions") or []) != sorted(frozen.get("versions") or []):
        raise ExternalMarketError("OOS replay and walk-forward versions mismatch")
    split = replay.get("split")
    frozen_split = frozen.get("split")
    if not isinstance(split, dict) or not isinstance(frozen_split, dict):
        raise ExternalMarketError("OOS replay split metadata is missing")
    if (
        split.get("start") != frozen_split.get("oos_start")
        or split.get("end") != frozen_split.get("oos_end")
    ):
        raise ExternalMarketError("OOS replay and walk-forward split mismatch")
    source = VergexRequestSource(args.db, agent_name=str(agent), batch_size=args.batch_size)
    if frozen.get("run", {}).get("database_metadata_sha256") != source.database_identity()[
        "metadata_sha256"
    ]:
        raise ExternalMarketError("walk-forward report database identity does not match --db")
    external = replay.get("external_market")
    requirements = external.get("requirements") if isinstance(external, dict) else None
    if not isinstance(requirements, list) or not requirements:
        raise ExternalMarketError("OOS replay has no traded-symbol market requirements")
    if not all(isinstance(item, dict) for item in requirements):
        raise ExternalMarketError("OOS replay market requirements are invalid")
    timeframes = {item.get("timeframe") for item in requirements}
    starts = {item.get("start") for item in requirements}
    ends = {item.get("end") for item in requirements}
    if timeframes != {get_agent_profile(str(agent)).decision_timeframe}:
        raise ExternalMarketError("OOS replay requirement timeframe mismatch")
    if starts != {split["start"]} or ends != {split["end"]}:
        raise ExternalMarketError("OOS replay requirement window mismatch")
    return replay, frozen, requirements


def _walkforward_path(args: argparse.Namespace, replay: dict[str, Any]) -> Path:
    raw = args.walkforward_report or replay.get("walkforward_report")
    if not raw:
        raise ExternalMarketError("walk-forward report path is required")
    path = Path(str(raw))
    return path if path.is_absolute() else ROOT / path


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ExternalMarketError(f"cannot load {label} report: {path}") from exc
    if not isinstance(value, dict):
        raise ExternalMarketError(f"{label} report root must be an object")
    return value


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


def _git_dirty() -> bool:
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    return bool(result.stdout.strip())


if __name__ == "__main__":
    raise SystemExit(main())
