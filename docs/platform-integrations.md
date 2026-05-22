# Platform Integrations

## Route Contract

The proxy identifies traffic by one exact chat route shape:

```text
/{platform}/{agent}/v1/chat/completions
```

Examples:

```text
/vergex/nexus/v1/chat/completions
/vergex/kronos/v1/chat/completions
/nofx/kronos/v1/chat/completions
```

The route is intentionally lowercase-friendly because some platforms validate URL shape during configuration. The proxy canonicalizes known names for storage. For accepted chat traffic, route identity is authoritative; body or header metadata can be captured but cannot override `platform` or `agent`.

The only non-chat route intentionally exposed for platform traffic is `GET /{platform}/{agent}/v1/models`, plus authenticated root `GET /healthz` for service monitoring. Other paths return `403 Forbidden`.

Model name is never used as Agent name.

## Vergex

Vergex can be configured with an OpenAI-compatible third-party API base. Recommended API bases:

```text
https://api.mrtluh.cn/vergex/kronos/v1
https://api.mrtluh.cn/vergex/nexus/v1
```

Vergex will then call `/chat/completions` relative to that base. The proxy only accepts the resulting exact path and returns `403` for broader compatibility aliases. This keeps the public surface small while still collecting market data and prompt samples in capture mode.

Debug mode can temporarily pass traffic to an upstream LLM:

```bash
export LLM_API_KEY='upstream-key'
export LLM_API_BASE='https://upstream.example/v1'
export LLM_MODEL='deepseek-v4-flash'
./scripts/run_proxy_job.py start --mode debug --host 0.0.0.0 --port 30007
```

If Vergex requires a tool/function call and the upstream response does not include one, the proxy stores the upstream issue and returns the deterministic local wait/watch tool call instead.

## nofx

nofx is expected to integrate through either HTTP or a local adapter process. The project path is `~/nofx/nofx`; strategy JSON files are under `~/nofx/strategies/*.json`.

Planned nofx work:

- Inspect nofx's expected LLM request/response contract.
- Add a nofx request parser if its JSON differs from OpenAI chat completions.
- Import strategy JSON into `strategy_definitions` and `strategy_parameters`.
- Add nofx-specific response normalization if required.
- Use the same capture/backtest/live tables as Vergex.

## Public Deployment Notes

The port is currently standardized on `30007`, and `api.mrtluh.cn` is already bound externally. Public deployments should always set `ALPHA_PROXY_API_KEY` and configure the platform to send either Bearer auth or `X-Api-Key`.

Health checks are deterministic but still pass through auth when auth is enabled. This keeps the public service from exposing unauthenticated signal/proxy behavior.
