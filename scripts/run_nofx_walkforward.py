#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.nofx.counterfactual import CodePolicy, RollingFeatureCache, run_counterfactual
from alpha_backtest_lab.nofx.source import NofxRequestSource
from alpha_backtest_lab.nofx.walkforward import (
    account_config,
    aggregate_validation,
    build_walkforward_windows,
    execution_scenarios,
    select_training_candidate,
    strategy_candidates,
    trade_summary,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run leakage-safe rolling NOFX code-strategy training and validation."
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-bars-per-series", type=int, default=512)
    parser.add_argument("--train-days", type=int, default=21)
    parser.add_argument("--validation-days", type=int, default=8)
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--minimum-training-trades", type=int, default=10)
    parser.add_argument("--minimum-validation-trades", type=int, default=30)
    parser.add_argument("--output", default="reports/nofx_walkforward.json")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    _validate_args(args)
    source = NofxRequestSource(args.db, batch_size=args.batch_size)
    coverage = source.coverage()
    first_at = _parse_time(coverage.get("first_created_at"))
    last_at = _parse_time(coverage.get("last_created_at"))
    if first_at is None or last_at is None:
        raise SystemExit("NOFX source has no data")
    windows = build_walkforward_windows(
        first_at,
        last_at,
        train_days=args.train_days,
        validation_days=args.validation_days,
        folds=args.folds,
    )
    candidates = strategy_candidates()
    scenarios = execution_scenarios()
    fold_reports = []
    validation_accounts = defaultdict(list)
    selections: Counter[str] = Counter()

    for window in windows:
        print(
            f"fold {window.fold}/{len(windows)} training "
            f"{window.train_start.isoformat()} -> {window.train_end.isoformat()}",
            file=sys.stderr,
            flush=True,
        )
        training_cache = RollingFeatureCache()
        training_policies = {
            name: CodePolicy(config, feature_cache=training_cache)
            for name, config in candidates.items()
        }
        training = run_counterfactual(
            source.iter_requests(
                start=window.train_start.isoformat(),
                end=window.train_end.isoformat(),
            ),
            training_policies,
            account_configs={
                name: account_config(config) for name, config in candidates.items()
            },
            max_bars_per_series=args.max_bars_per_series,
        )
        selected_name, selection = select_training_candidate(
            training.accounts,
            minimum_trades=args.minimum_training_trades,
        )
        selected = candidates[selected_name]
        selections[selected_name] += 1

        print(
            f"fold {window.fold}/{len(windows)} selected {selected_name}; validating four scenarios",
            file=sys.stderr,
            flush=True,
        )
        validation_cache = RollingFeatureCache()
        validation_policies = {
            name: CodePolicy(selected, feature_cache=validation_cache) for name in scenarios
        }
        validation = run_counterfactual(
            source.iter_requests(
                start=window.validation_start.isoformat(),
                end=window.validation_end.isoformat(),
            ),
            validation_policies,
            account_configs={
                name: account_config(selected, scenario) for name, scenario in scenarios.items()
            },
            max_bars_per_series=args.max_bars_per_series,
        )
        for name, account in validation.accounts.items():
            validation_accounts[name].append(account)
        fold_reports.append(
            {
                "window": window.to_dict(),
                "selection": selection,
                "selected_config": selected.to_dict(),
                "training_data": training.data_stats,
                "training_feature_rebuilds": training_cache.rebuilds,
                "validation": {
                    name: {
                        "metrics": account.metrics(),
                        "trades": trade_summary(account.trades),
                    }
                    for name, account in validation.accounts.items()
                },
                "validation_data": validation.data_stats,
                "validation_feature_rebuilds": validation_cache.rebuilds,
            }
        )

    aggregates = {
        name: aggregate_validation(
            accounts,
            minimum_trades=args.minimum_validation_trades,
            minimum_positive_folds=min(3, args.folds),
        )
        for name, accounts in validation_accounts.items()
    }
    required_scenarios = ("baseline", "cost_2x", "delay_15m", "cost_2x_delay_15m")
    deployment_ready = all(bool(aggregates[name]["gate"]["passed"]) for name in required_scenarios)
    report = {
        "run": {
            "engine": "nofx_walkforward_v1",
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "db": str(Path(args.db)),
            "source_db_mode": "read-only/query-only; keyset batches",
            "train_days": args.train_days,
            "validation_days": args.validation_days,
            "folds": args.folds,
            "maximum_resident_bars_per_series": args.max_bars_per_series,
        },
        "coverage": coverage,
        "candidate_configs": {name: config.to_dict() for name, config in candidates.items()},
        "execution_scenarios": {name: scenario.to_dict() for name, scenario in scenarios.items()},
        "selection_counts": dict(sorted(selections.items())),
        "folds": fold_reports,
        "aggregate_validation": aggregates,
        "deployment_gate": {
            "passed": deployment_ready,
            "required_scenarios": list(required_scenarios),
            "action": "eligible_for_continuous_simulation" if deployment_ready else "remain_in_research_mode",
        },
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(rendered + "\n", encoding="utf-8")
    temporary.replace(output)
    print(rendered)
    return 0


def _validate_args(args: argparse.Namespace) -> None:
    if not 1 <= args.batch_size <= 128:
        raise SystemExit("--batch-size must be between 1 and 128")
    if args.train_days < 1 or args.validation_days < 1 or args.folds < 2:
        raise SystemExit("train/validation days must be positive and folds must be at least 2")
    if args.minimum_training_trades < 1 or args.minimum_validation_trades < 1:
        raise SystemExit("minimum trade counts must be positive")


def _parse_time(value: object) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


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
