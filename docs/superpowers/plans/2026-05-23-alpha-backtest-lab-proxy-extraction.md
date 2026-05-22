# Plan: AlphaBacktestLab Proxy Extraction

## Objective

Move the LLM proxy out of `VergexStrategyAnalysis` into `AlphaBacktestLab`, make platform/Agent identity explicit, and document the future path toward nofx integration, backtesting, and live signal mode.

## Tasks

- [x] Create standalone Python package layout under `alpha_backtest_lab/proxy`.
- [x] Move proxy server, parser, response, store, config, and upstream modules.
- [x] Rename scripts from `run_llm_proxy*` to `run_proxy*`.
- [x] Add platform-aware routes for Vergex and nofx.
- [x] Store platform name separately from Agent and model.
- [x] Keep capture mode deterministic and debug mode passthrough-capable.
- [x] Add tests for parser, server, store, responses, upstream, and scripts.
- [x] Write README, platform integration notes, and roadmap.
- [ ] Clean migrated proxy code and docs from `VergexStrategyAnalysis`.
- [ ] Run final verification in both repositories.
- [ ] Commit both repositories.

## Notes

This plan deliberately stops short of implementing backtest and live trading engines. The proxy needs to collect enough platform data first, then the later engines can be built against real saved prompts and market snapshots.
