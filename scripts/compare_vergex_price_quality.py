#!/usr/bin/env python3
"""Compare saved code reports across execution contracts, never select for deployment."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from alpha_backtest_lab.vergex.audit import write_json_artifact, REPORT_MAX_BYTES


def compare(old, new):
    fields = ("agent", "window", "frozen_strategy", "account_config", "max_decisions",
              "observed_database_metadata_sha256", "database_metadata_sha256")
    for field in fields:
        if old["run"].get(field) != new["run"].get(field):
            raise ValueError(f"different comparison input: {field}")
    for field in ("timeline_sha256", "system_prompt_sha256_allowlist"):
        if old.get(field) != new.get(field):
            raise ValueError(f"different {field}")
    for field in ("requests_seen", "requests_parsed", "decision_requests"):
        if old["data"].get(field) != new["data"].get(field):
            raise ValueError(f"different {field}")
    if old["run"].get("price_quality_policy", "legacy") != "legacy" or new["run"].get("price_quality_policy") != "price-quality-v1":
        raise ValueError("requires legacy baseline and price-quality-v1 variant")
    if any(r["run"].get("mode") != "code" or r["selection"].get("deployment_allowed") is not False for r in (old, new)):
        raise ValueError("requires research-only code reports")
    a, b = (r["accounts"]["code"] for r in (old, new))
    deltas = {key: b["metrics"][key] - value for key, value in a["metrics"].items()
              if isinstance(value, (int, float)) and isinstance(b["metrics"].get(key), (int, float))}
    def entries(account):
        return Counter((t["symbol"], t["side"], t["entry_at"]) for t in account["trades"])
    def render(counter):
        return [{"symbol": key[0], "side": key[1], "entry_at": key[2], "legs": value}
                for key, value in sorted(counter.items())]
    return {
        "same_input_contract_and_timeline": True,
        "baseline_metrics": a["metrics"], "variant_metrics": b["metrics"], "metric_deltas": deltas,
        "removed_entry_legs": render(entries(a) - entries(b)),
        "added_entry_legs": render(entries(b) - entries(a)),
        "exit_reasons": {name: dict(Counter(t["exit_reason"] for t in account["trades"]))
                         for name, account in (("baseline", a), ("variant", b))},
        "price_quality": new["data"]["price_quality"],
        "variant_gate": new["selection"]["gate"],
        "comparison_note": "Changed execution contract on already-observed data. No new OOS claim. Entry-leg differences do not alone establish a causal explanation for PnL deltas.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", default="reports/vergex/post-freeze-20260914")
    parser.add_argument("--variant-dir", default="reports/vergex/price-quality-v1-20260920")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = {"schema_version": 1, "research_only": True, "deployment_allowed": False, "agents": {}}
    for agent in ("hugeincrease", "ai500"):
        reports, sources = [], []
        for folder in (args.baseline_dir, args.variant_dir):
            path = Path(folder) / f"{agent}-code.json"
            if path.stat().st_size > REPORT_MAX_BYTES:
                raise ValueError("report too large")
            raw = path.read_bytes()
            reports.append(json.loads(raw))
            sources.append({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()})
        output["agents"][agent] = {"sources": sources, **compare(*reports)}
    write_json_artifact(args.output, output, refuse_overwrite=True)
    print(json.dumps({"output": args.output, "deployment_allowed": False}))


if __name__ == "__main__":
    main()
