# AlphaBacktestLab

AlphaBacktestLab is a standalone lab for AI trading data capture, strategy replay, backtesting, and future live signal generation. The current implementation is intentionally narrow: it provides an OpenAI-compatible LLM proxy that captures platform prompts and returns deterministic safe responses, so historical market/prompt data can be collected without spending tokens during normal capture runs.

## Background

Vergex is an AI trading platform that can be configured with a third-party OpenAI-compatible LLM API. In this project the proxy is configured as the Vergex model endpoint, receives prompt and market context, records the full request/response data, and returns a stable response that keeps Vergex from erroring. Vergex Agent names such as `Kronos` and `Nexus` are not the same thing as model names such as `deepseek-v4-flash` or `gpt-5.5`; the proxy stores both separately. The preferred way to identify an Agent is the route, for example `/vergex/nexus/v1`.

nofx is a local AI trading system under `~/nofx/nofx`. Its strategy JSON files are currently under `~/nofx/strategies/*.json`. AlphaBacktestLab will add a nofx adapter later so the same capture, replay, backtest, and live-signal pipeline can be shared across Vergex and nofx.

## Current Scope

Implemented now:

- OpenAI-compatible `chat/completions` proxy.
- Platform and Agent extraction from URL, headers, body, or metadata.
- Request capture into SQLite, including health/model/listing requests.
- Deterministic safe local response for capture mode.
- Debug mode passthrough to an upstream LLM using `LLM_API_KEY`, `LLM_API_BASE`, and `LLM_MODEL`.
- Auth with `ALPHA_PROXY_API_KEY` on public deployments.
- Background start/status/stop script for port `30007`.

Not implemented yet:

- Code strategy backtest engine.
- LLM backtest engine.
- nofx strategy import/execution.
- Live trading signal generation.

Those features are documented in `docs/roadmap.md` and should be implemented after enough capture data has been collected.

## Endpoint Convention

Use the path shape to identify platform and Agent:

- Vergex Nexus API base: `https://api.mrtluh.cn/vergex/nexus/v1`
- Vergex chat endpoint: `https://api.mrtluh.cn/vergex/nexus/v1/chat/completions`
- nofx Kronos API base: `https://api.mrtluh.cn/nofx/kronos/v1`
- nofx chat endpoint: `https://api.mrtluh.cn/nofx/kronos/v1/chat/completions`

Lowercase route values are supported. They are canonicalized in storage, for example `vergex` becomes `Vergex` and `nexus` becomes `Nexus`.

Accepted chat path:

- `/{platform}/{agent}/v1/chat/completions`

Accepted model path:

- `/{platform}/{agent}/v1/models`

Health check:

- `/healthz` returns `{"ok": true}` after auth validation.

Any other route returns `403 Forbidden` before request parsing.

## Auth

For public deployment, set `ALPHA_PROXY_API_KEY`. When this value is set, auth is required by default.

Accepted auth headers:

- `Authorization: Bearer <ALPHA_PROXY_API_KEY>`
- `X-Api-Key: <ALPHA_PROXY_API_KEY>`

Legacy `VERGEX_PROXY_*` environment variables are still accepted as fallbacks so existing launch scripts do not break immediately.

Public deployments can further reduce scan noise by setting `ALPHA_PROXY_MAX_BODY_BYTES` to a conservative limit; the default is `1048576` bytes.

## Run

Install dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Capture mode, recommended for normal data collection:

```bash
export ALPHA_PROXY_API_KEY='replace-with-a-long-random-token'
export ALPHA_PROXY_CAPTURE_DELAY_MIN_SECONDS=15
export ALPHA_PROXY_CAPTURE_DELAY_MAX_SECONDS=30
./scripts/run_proxy_job.py start --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode capture
```

Debug mode, used only while learning a platform's exact request/response format:

```bash
export ALPHA_PROXY_API_KEY='replace-with-a-long-random-token'
export LLM_API_KEY='upstream-key'
export LLM_API_BASE='https://upstream.example/v1'
export LLM_MODEL='deepseek-v4-flash'
./scripts/run_proxy_job.py start --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode debug
```

Foreground run for local troubleshooting:

```bash
./scripts/run_proxy.py --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode capture --require-auth --api-key "$ALPHA_PROXY_API_KEY"
```

Job control:

```bash
./scripts/run_proxy_job.py status --port 30007
./scripts/run_proxy_job.py stop --port 30007
```

## Modes

`capture` mode records every request and returns a deterministic local response. If the request provides a safe wait/watch tool, the proxy returns a tool/function call for every detected symbol. Otherwise it returns OpenAI-compatible text or JSON. This mode does not call any upstream LLM. Chat responses are delayed by `ALPHA_PROXY_CAPTURE_DELAY_MIN_SECONDS` to `ALPHA_PROXY_CAPTURE_DELAY_MAX_SECONDS` seconds by default to resemble normal model latency; set both to `0` for local fast testing.

`debug` mode records every request and forwards chat completions to the configured upstream LLM. The proxy forces upstream streaming off so it can inspect the response. If the upstream returns an error or fails to produce a required tool/function call, the proxy falls back to the deterministic local response and stores the fallback reason.

Future `backtest` and `live` modes are reserved in the roadmap. They should be implemented as explicit jobs/services instead of being hidden inside the capture proxy.

## Database

Default database path is `alpha_backtest_lab.sqlite`. Important tables:

- `agents`: canonical `platform_name` plus `agent_name` identity.
- `proxy_llm_requests`: parsed OpenAI-compatible LLM requests and responses.
- `proxy_http_requests`: all HTTP responses, including health checks, auth failures, and model list requests.
- `decisions`, `prompts`, `prompts_fts`: replay-compatible rows kept from the original Vergex analysis workflow.

Request headers are stored with auth-sensitive values redacted.

## Tests

```bash
python -m unittest discover -s tests -v
```

The current tests cover parser behavior, route extraction, auth, health/model audit records, debug passthrough fallback, deterministic watch responses, SQLite writes, and background command construction.
