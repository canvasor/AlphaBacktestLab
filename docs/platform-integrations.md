# Platform Integrations

## Route Contract

The proxy identifies traffic by URL route. Preferred format:

```text
/{platform}/{agent}/v1/chat/completions
/{platform}/{agent}/chat/completions
```

Examples:

```text
/vergex/nexus/v1/chat/completions
/vergex/kronos/v1/chat/completions
/nofx/kronos/chat/completions
```

The route is intentionally lowercase-friendly because some platforms validate URL shape during configuration. The proxy canonicalizes known names for storage.

Fallback identity sources, in priority order:

1. Body fields or metadata: `platform_name`, `platform`, `source_platform`, `trading_platform`, `agent_name`, `agent`, `strategy_name`, `strategy`.
2. Headers: `X-Platform-Name`, `X-Platform`, `X-Agent-Name`, `X-Agent`, `X-Strategy-Name`.
3. Route path.
4. Prompt text `Agent: <name>` for Agent only.
5. `UNKNOWN`.

Model name is never used as Agent name.

## Vergex

Vergex can be configured with an OpenAI-compatible third-party API base. Recommended API bases:

```text
https://api.mrtluh.cn/vergex/kronos/v1
https://api.mrtluh.cn/vergex/nexus/v1
```

Vergex will then call `/chat/completions` relative to that base. The proxy records all requests and returns safe wait/watch responses in capture mode. This avoids consuming upstream tokens while still collecting market data and prompt samples.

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
