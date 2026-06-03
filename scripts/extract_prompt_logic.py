#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.proxy.prompt_logic_extractor import extract_latest_prompt_logic, render_strategy_markdown


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract original Prompt logic and strategy parameters from captured proxy request data.",
    )
    parser.add_argument("--db", default="alpha_backtest_lab.sqlite", help="SQLite database path.")
    parser.add_argument("--template", default="docs/template_prompt.txt", help="Template Prompt logic text path.")
    parser.add_argument("--platform", default="nofx", help="Platform name stored in proxy_llm_requests.")
    parser.add_argument("--template-agent", default="template", help="Agent name of the template capture row.")
    parser.add_argument(
        "--agents",
        nargs="+",
        default=["proxy", "proxyv2"],
        help="Strategy agent names to extract, in output order.",
    )
    parser.add_argument("--out-dir", help="Optional directory for extracted Markdown strategy reports.")
    args = parser.parse_args()

    results = extract_latest_prompt_logic(
        db_path=args.db,
        template_path=args.template,
        platform_name=args.platform,
        template_agent=args.template_agent,
        strategy_agents=args.agents,
    )

    if args.out_dir:
        _write_outputs(Path(args.out_dir), results)

    for index, result in enumerate(results):
        if index:
            print()
        print(render_strategy_markdown(result), end="")


def _write_outputs(out_dir: Path, results) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for result in results:
        prefix = f"{result.platform_name.lower()}_{result.agent_name.lower()}"
        strategy_file = f"{prefix}_strategy.md"
        (out_dir / strategy_file).write_text(render_strategy_markdown(result), encoding="utf-8")


if __name__ == "__main__":
    main()
