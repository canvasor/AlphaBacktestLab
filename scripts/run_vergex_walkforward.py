#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.vergex.audit import write_json_artifact
from alpha_backtest_lab.vergex.counterfactual import run_vergex_counterfactual
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from alpha_backtest_lab.vergex.source import VergexRequestSource
from alpha_backtest_lab.vergex.version_manifest import verify_version_manifest
from alpha_backtest_lab.vergex.walkforward import (
    ablation_configs,
    account_config,
    aggregate_validation,
    build_walkforward_split,
    config_dict,
    execution_scenarios,
    make_policy,
    select_training_candidate,
    strategy_candidates,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run version-explicit Vergex walk-forward validation and frozen OOS."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument(
        "--agent",
        required=True,
        choices=["ai500", "Nexus", "hugeincrease", "highoi", "static"],
    )
    parser.add_argument("--version-manifest", required=True)
    parser.add_argument("--split-manifest", required=True)
    parser.add_argument("--freeze-split", action="store_true")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--train-days", type=int, default=21)
    parser.add_argument("--validation-days", type=int, default=8)
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--oos-days", type=int, default=8)
    parser.add_argument("--embargo-hours", type=int)
    parser.add_argument("--minimum-training-trades", type=int, default=10)
    parser.add_argument("--minimum-validation-trades", type=int, default=30)
    parser.add_argument("--output", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    profile = get_agent_profile(args.agent)
    source = VergexRequestSource(args.db, agent_name=args.agent, batch_size=args.batch_size)
    version_manifest = _load_json(Path(args.version_manifest))
    _verify_version_manifest(version_manifest, source, args.agent)
    version_agent = version_manifest["agents"][args.agent]
    versions = tuple(version_agent["normalized_code_system_prompt_sha256"])
    coverage = version_agent["coverage"]
    first_at = _parse_time(coverage["first_created_at"])
    last_at = _parse_time(coverage["last_created_at"])
    embargo_hours = args.embargo_hours or (
        80 if args.agent in {"ai500", "static"} else 20
    )
    split = build_walkforward_split(
        first_at,
        last_at,
        train_days=args.train_days,
        validation_days=args.validation_days,
        folds=args.folds,
        oos_days=args.oos_days,
        embargo_hours=embargo_hours,
    )
    split_manifest = _load_or_freeze_split(
        Path(args.split_manifest),
        freeze=args.freeze_split,
        agent=args.agent,
        source=source,
        version_manifest=version_manifest,
        split=split.to_dict(),
    )
    candidates = strategy_candidates(args.agent)
    scenarios = execution_scenarios()
    fold_reports: list[dict[str, object]] = []
    validation_accounts: dict[str, list[object]] = defaultdict(list)
    selections: Counter[str] = Counter()

    for window in split.windows:
        print(
            f"{args.agent} fold {window.fold}/{len(split.windows)} training",
            file=sys.stderr,
            flush=True,
        )
        training = run_vergex_counterfactual(
            source.iter_requests(
                start=window.train_start.isoformat(), end=window.train_end.isoformat()
            ),
            profile=profile,
            policies={name: make_policy(profile, config) for name, config in candidates.items()},
            account_config=account_config(profile, next(iter(candidates.values()))),
            allowed_system_prompt_sha256=versions,
            max_bars_per_series=args.max_bars_per_series,
        )
        selected_name, selection = select_training_candidate(
            training.accounts,
            minimum_trades=args.minimum_training_trades,
        )
        selected = candidates[selected_name]
        selections[selected_name] += 1

        print(
            f"{args.agent} fold {window.fold}/{len(split.windows)} selected "
            f"{selected_name}; validating stress and ablations",
            file=sys.stderr,
            flush=True,
        )
        policies = {
            f"scenario:{name}": make_policy(profile, selected) for name in scenarios
        }
        configs = {
            f"scenario:{name}": account_config(profile, selected, scenario)
            for name, scenario in scenarios.items()
        }
        ablations = ablation_configs(selected)
        for name, config in ablations.items():
            policies[f"ablation:{name}"] = make_policy(profile, config)
            configs[f"ablation:{name}"] = account_config(profile, config)
        validation = run_vergex_counterfactual(
            source.iter_requests(
                start=window.validation_start.isoformat(),
                end=window.validation_end.isoformat(),
            ),
            profile=profile,
            policies=policies,
            account_config=configs,
            allowed_system_prompt_sha256=versions,
            max_bars_per_series=args.max_bars_per_series,
        )
        for name in scenarios:
            validation_accounts[name].append(validation.accounts[f"scenario:{name}"])
        fold_reports.append(
            {
                "window": window.to_dict(),
                "selection": selection,
                "selected_config": config_dict(selected),
                "training_data": training.data_stats,
                "validation_data": validation.data_stats,
                "validation_scenarios": {
                    name: validation.accounts[f"scenario:{name}"].metrics()
                    for name in scenarios
                },
                "validation_ablations": {
                    name: validation.accounts[f"ablation:{name}"].metrics()
                    for name in ablations
                },
            }
        )

    aggregates = {
        name: aggregate_validation(
            accounts,
            minimum_trades=args.minimum_validation_trades,
            minimum_positive_folds=3,
        )
        for name, accounts in validation_accounts.items()
    }

    print(f"{args.agent} selecting final config on pre-OOS development data", file=sys.stderr)
    development = run_vergex_counterfactual(
        source.iter_requests(
            start=split.development_start.isoformat(), end=split.development_end.isoformat()
        ),
        profile=profile,
        policies={name: make_policy(profile, config) for name, config in candidates.items()},
        account_config=account_config(profile, next(iter(candidates.values()))),
        allowed_system_prompt_sha256=versions,
        max_bars_per_series=args.max_bars_per_series,
    )
    final_name, final_selection = select_training_candidate(
        development.accounts,
        minimum_trades=args.minimum_training_trades,
    )
    final_config = candidates[final_name]

    print(f"{args.agent} running one-time frozen OOS stress and ablations", file=sys.stderr)
    oos_policies = {
        f"scenario:{name}": make_policy(profile, final_config) for name in scenarios
    }
    oos_configs = {
        f"scenario:{name}": account_config(profile, final_config, scenario)
        for name, scenario in scenarios.items()
    }
    final_ablations = ablation_configs(final_config)
    for name, config in final_ablations.items():
        oos_policies[f"ablation:{name}"] = make_policy(profile, config)
        oos_configs[f"ablation:{name}"] = account_config(profile, config)
    oos = run_vergex_counterfactual(
        source.iter_requests(start=split.oos_start.isoformat(), end=split.oos_end.isoformat()),
        profile=profile,
        policies=oos_policies,
        account_config=oos_configs,
        allowed_system_prompt_sha256=versions,
        max_bars_per_series=args.max_bars_per_series,
    )
    oos_scenarios = {
        name: oos.accounts[f"scenario:{name}"].metrics() for name in scenarios
    }
    baseline = oos_scenarios["baseline"]
    data_gate = _data_gate(oos.data_stats, versions)
    strategy_checks = {
        "minimum_trades": int(baseline["trade_count"]) >= args.minimum_validation_trades,
        "positive_return": float(baseline["total_return_pct"]) > 0,
        "profit_factor": _pf_pass(baseline["profit_factor"], float(baseline["net_pnl"]), 1.1),
        "max_drawdown": float(baseline["max_drawdown_pct"]) <= 10,
        "cost_2x_positive": float(oos_scenarios["cost_2x"]["total_return_pct"]) > 0,
        "walkforward_baseline": bool(aggregates["baseline"]["gate"]["passed"]),
    }
    strategy_gate = all(strategy_checks.values()) and data_gate["passed"]
    report = {
        "schema_version": 1,
        "run": {
            "engine": "vergex_walkforward_v1",
            "agent": args.agent,
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "database_metadata_sha256": source.database_identity()["metadata_sha256"],
            "version_manifest": args.version_manifest,
            "version_manifest_sha256": version_manifest["manifest_sha256"],
            "split_manifest": args.split_manifest,
            "split_manifest_sha256": split_manifest["manifest_sha256"],
            "source_db_mode": "read-only/query-only; keyset batches; body batch <= 8",
            "maximum_resident_bars_per_series": args.max_bars_per_series,
        },
        "versions": list(versions),
        "split": split.to_dict(),
        "candidate_configs": {
            name: config_dict(config) for name, config in candidates.items()
        },
        "execution_scenarios": {
            name: scenario.to_dict() for name, scenario in scenarios.items()
        },
        "selection_counts": dict(sorted(selections.items())),
        "folds": fold_reports,
        "aggregate_validation": aggregates,
        "final_development_selection": final_selection,
        "final_config": {"name": final_name, "parameters": config_dict(final_config)},
        "oos": {
            "data": oos.data_stats,
            "scenarios": oos_scenarios,
            "ablations": {
                name: oos.accounts[f"ablation:{name}"].metrics()
                for name in final_ablations
            },
            "no_trade_baseline": {
                "total_return_pct": 0.0,
                "trade_count": 0,
                "max_drawdown_pct": 0.0,
            },
        },
        "data_gate": data_gate,
        "strategy_gate": {"passed": strategy_gate, "checks": strategy_checks},
        "deployment_gate": {
            "passed": False,
            "checks": {
                "strategy": strategy_gate,
                "prompt_market_data": bool(data_gate["passed"]),
                "llm_or_code_selection_complete": False,
            },
            "market_data_policy": {
                "mode": "captured_prompt_only",
                "external_backfill": False,
                "external_audit_required": False,
            },
            "action": "remain_in_research_mode",
        },
    }
    write_json_artifact(args.output, report)
    print(
        json.dumps(
            {
                "output": args.output,
                "agent": args.agent,
                "final_config": final_name,
                "aggregate_validation": aggregates,
                "oos": oos_scenarios,
                "strategy_gate": report["strategy_gate"],
                "deployment_gate": report["deployment_gate"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_or_freeze_split(
    path: Path,
    *,
    freeze: bool,
    agent: str,
    source: VergexRequestSource,
    version_manifest: dict[str, Any],
    split: dict[str, object],
) -> dict[str, Any]:
    core = {
        "schema_version": 1,
        "agent": agent,
        "database_metadata_sha256": source.database_identity()["metadata_sha256"],
        "version_manifest_sha256": version_manifest["manifest_sha256"],
        "split": split,
    }
    canonical = json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected = {**core, "manifest_sha256": hashlib.sha256(canonical).hexdigest()}
    if freeze:
        write_json_artifact(path, expected, refuse_overwrite=True)
        return expected
    actual = _load_json(path)
    if actual != expected:
        raise SystemExit("split manifest does not match requested parameters or database")
    return actual


def _verify_version_manifest(
    manifest: dict[str, Any], source: VergexRequestSource, agent: str
) -> None:
    if manifest.get("schema_version") != 1:
        raise SystemExit("unsupported version manifest")
    try:
        verify_version_manifest(manifest)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if manifest.get("database", {}).get("metadata_sha256") != source.database_identity()[
        "metadata_sha256"
    ]:
        raise SystemExit("version manifest database identity does not match --db")
    if agent not in manifest.get("agents", {}):
        raise SystemExit(f"version manifest does not contain {agent}")


def _data_gate(data: dict[str, object], versions: tuple[str, ...]) -> dict[str, object]:
    records = data.get("versions", {})
    seen = sum(int(records.get(version, {}).get("requests_seen", 0)) for version in versions)
    accepted = sum(
        int(records.get(version, {}).get("requests_accepted", 0)) for version in versions
    )
    ratio = accepted / seen if seen else 0.0
    checks = {"requests_present": seen > 0, "parse_ratio": ratio >= 0.98}
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "accepted_requests": accepted,
        "selected_version_requests": seen,
        "parse_ratio": ratio,
        "minimum_parse_ratio": 0.98,
    }


def _pf_pass(value: object, net_pnl: float, threshold: float) -> bool:
    return (value is None and net_pnl > 0) or (
        value is not None and float(value) >= threshold
    )


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SystemExit(f"JSON root must be an object: {path}")
    return value


def _parse_time(value: object) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _validate_args(args: argparse.Namespace) -> None:
    if not 1 <= args.batch_size <= 8:
        raise SystemExit("--batch-size must be between 1 and 8")
    if min(
        args.train_days,
        args.validation_days,
        args.folds,
        args.oos_days,
        args.minimum_training_trades,
        args.minimum_validation_trades,
    ) < 1:
        raise SystemExit("durations, folds, and trade thresholds must be positive")
    if args.max_bars_per_series < 50:
        raise SystemExit("--max-bars-per-series must be at least 50")


def _git_commit() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return result.stdout.strip() or None


def _git_dirty() -> bool:
    result = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, text=True, capture_output=True, check=False
    )
    return bool(result.stdout.strip())


if __name__ == "__main__":
    raise SystemExit(main())
