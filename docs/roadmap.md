# Roadmap

AlphaBacktestLab should grow in stages. The current repository starts with capture because historical prompts and market snapshots are the raw material needed for reliable backtests and live behavior.

## Phase 0: Proxy Capture

Status: implemented.

Responsibilities:

- Accept OpenAI-compatible requests from Vergex and future nofx adapters.
- Identify `platform_name`, `agent_name`, and requested model separately.
- Persist raw request, parsed prompt, raw response, response kind, latency, and errors.
- Return deterministic wait/watch responses in capture mode.
- Forward to a configured upstream LLM only in debug mode.
- Record health/model/listing requests for platform integration debugging.

## Phase 1: Platform Adapters

Vergex adapter:

- Treat the configured API base as `/{platform}/{agent}/v1`.
- Use route Agent identity before prompt/body hints.
- Preserve compatibility with legacy `/{agent}/v1` routes while migrating configs to `/vergex/{agent}/v1`.
- Continue returning safe wait/watch signals during capture so Vergex remains operational.

nofx adapter:

- Target local system under `~/nofx/nofx`.
- Read strategy definitions from `~/nofx/strategies/*.json`.
- Map nofx request JSON into the shared captured-prompt schema.
- Define nofx response adapters separately from Vergex response adapters if nofx requires a different signal contract.

## Phase 2: Shared Data Model

Planned tables or equivalent models:

- `platforms`: platform registry, route prefix, adapter name, enabled flag.
- `agents`: platform plus Agent identity.
- `market_snapshots`: normalized symbol/timeframe candles, indicators, funding, and metadata.
- `strategy_definitions`: strategy owner, code entrypoint or LLM prompt family, version, enabled flag.
- `strategy_parameters`: one row per parameter with type, default, bounds, enum values, and grid values.
- `strategy_parameter_sets`: concrete parameter set snapshots used by a run.
- `backtest_runs`: run metadata, data window, engine type, commit hash, and status.
- `backtest_grid_points`: grid-search point identity and parameter set linkage.
- `backtest_results`: metrics, fills, equity curve references, and error state.
- `llm_prompt_templates`: prompt versions, response schema, and model requirements.
- `llm_backtest_runs`: prompt/model/config replay metadata.
- `live_signal_requests`: live request input snapshot and selected strategy params.
- `live_signals`: normalized output signal, raw adapter response, validation status, and execution handoff state.

The parameter tables should store all values needed to reproduce a code strategy run. Grid search must expand from persisted parameter metadata rather than hard-coded script arguments.

## Phase 3: Code Strategy Backtesting

Code strategies should declare parameters through configuration, not implicit constants. A backtest job should:

1. Load strategy definition and parameter schema.
2. Generate parameter sets from grid values or named presets.
3. Persist every parameter set before execution.
4. Run the strategy over a fixed market-data window.
5. Persist metrics and failure states for every grid point.
6. Rank parameter sets by configurable objective metrics.

This allows commands such as `run_backtest_grid --strategy kronos_breakout --window 10d` to be reproducible and queryable from SQLite.

## Phase 4: LLM Backtesting

LLM backtesting should replay captured platform prompts against prompt templates and model configs.

Vergex path:

- Use captured `proxy_llm_requests` as source data.
- Preserve original model, Agent, prompt text, symbols, and timestamp.
- Swap prompt templates or model configs in a controlled run.
- Validate the response against the platform's required tool/function schema.
- Persist raw LLM output, normalized signal, validation errors, and token/cost metadata.

nofx path:

- Load strategy JSON from `~/nofx/strategies/*.json`.
- Convert strategy JSON into an LLM prompt/config record.
- Replay nofx-style market snapshots through the same validation pipeline.

## Phase 5: Live Signal Mode

Live mode should not behave like capture mode. It should:

- Select the best known parameter set from backtest results.
- Fetch or receive current market data from the platform adapter.
- Execute code strategy analysis or LLM analysis depending on the strategy definition.
- Validate output against the platform signal schema.
- Return only safe, schema-compliant trading signals.
- Persist every live input, selected parameter set, output signal, and validation result.

For Vergex live operation, if a symbol has no valid signal, return that symbol's wait/watch state instead of calling an LLM unnecessarily.

## Phase 6: Operations

Operational work after core behavior is stable:

- Add migrations instead of one-shot `CREATE TABLE IF NOT EXISTS` schema changes.
- Add retention/export jobs for captured prompt data.
- Add dashboards or reports for capture volume, token avoidance, and strategy quality.
- Add deployment unit files or container packaging for the proxy.
- Add secret rotation guidance for public `api.mrtluh.cn` deployment.
