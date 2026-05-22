# Development Plan: LLM Proxy Extraction

Date: 2026-05-23

## Goal

Extract the LLM proxy from `VergexStrategyAnalysis` into this standalone repository and leave the original repo focused on strategy analysis/backtest reporting. The new repository becomes the owner of platform LLM capture, replay data normalization, future code/LLM backtesting, and live signal serving.

## Scope for This Iteration

1. Move the proxy package into `alpha_backtest_lab/proxy`.
2. Rename launch scripts to `scripts/run_proxy.py` and `scripts/run_proxy_job.py`.
3. Update imports and tests to use `alpha_backtest_lab.proxy`.
4. Support platform/Agent URL routes:
   - `/vergex/nexus/v1/chat/completions`
   - `/nofx/kronos/v1/chat/completions`
   - `/{platform}/{agent}/v1/models`
   - root `/healthz` for service monitoring
5. Store platform and Agent separately from model name.
6. Rename primary environment variables to `ALPHA_PROXY_*` while keeping `VERGEX_PROXY_*` fallback compatibility.
7. Preserve debug mode passthrough using `LLM_API_KEY`, `LLM_API_BASE`, and `LLM_MODEL`.
8. Keep capture mode deterministic and token-free.
9. Add docs for current operation and future roadmap.
10. Remove migrated proxy code and proxy docs from `VergexStrategyAnalysis`.

## Acceptance Criteria

- `python -m unittest discover -s tests -v` passes in this repository.
- `scripts/run_proxy.py --help` works when invoked by path.
- `/{platform}/{agent}/v1/chat/completions` writes canonical `platform_name` and `agent_name`.
- `/{platform}/{agent}/v1/models` is the only platform-facing model listing route.
- Health check responses are fixed and audited.
- Auth can be enforced with `ALPHA_PROXY_API_KEY`.
- Original repo no longer owns LLM proxy source/tests/docs after cleanup.

## Deferred Work

The following work is explicitly deferred so the proxy can start collecting useful data first:

- Schema migrations for code strategy parameter grids.
- nofx JSON strategy import.
- Backtest orchestration.
- LLM replay/backtest jobs.
- Live trading signal generation.
- Production deployment automation beyond the current background job script.
