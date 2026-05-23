# 平台集成说明

## 路由契约

代理通过精确路由识别平台和 Agent。平台配置 API Base 时应使用：

```text
https://api.example.com/{platform}/{agent}/v1
```

平台拼接 `/chat/completions` 后，代理只接受以下 chat 路径：

```text
/{platform}/{agent}/v1/chat/completions
```

示例：

```text
/vergex/nexus/v1/chat/completions
/vergex/kronos/v1/chat/completions
/nofx/kronos/v1/chat/completions
```

模型列表只开放：

```text
GET /{platform}/{agent}/v1/models
```

健康检查只开放：

```text
GET /healthz
```

启用鉴权时，`/healthz` 也必须带合法鉴权。其他路径统一返回 `403 Forbidden`，且 `403` 请求不写入数据库。

对于已接受的 chat 和 models 请求，路由中的 `platform` 与 `agent` 是权威身份。请求 body 或 header 中的同名信息可以记录，但不能覆盖路由身份。模型名永远不会作为 Agent 名使用。

## Vergex

Vergex 配置第三方 OpenAI 兼容接口时，推荐 API Base：

```text
https://api.example.com/vergex/kronos/v1
https://api.example.com/vergex/nexus/v1
```

Vergex 会基于这个 base 访问 `/chat/completions` 和 `/models`。代理只接受最终形成的精确路径，不再开放根 `/v1/chat/completions`、`/chat/completions`、`/v1/models` 等兼容别名。

`capture` 模式下，Vergex 请求如果带 `watch`/`observe`/`wait` 工具，代理返回安全的工具调用；如果不带工具，代理返回中文等待文本：

```text
信号模糊，暂无明显趋势，空仓等待明确触发。
```

调试上游模型响应结构时，可以临时使用 `debug` 模式：

```bash
export ALPHA_PROXY_API_KEY='replace-with-a-long-random-token'
export LLM_API_KEY='upstream-key'
export LLM_API_BASE='https://api.example.com/upstream/v1'
export LLM_MODEL='deepseek-v4-flash'
./scripts/run_proxy_job.py start --mode debug --host 0.0.0.0 --port 30007
```

如果 Vergex 要求工具调用，但上游响应没有工具调用，代理会记录上游问题，并回退成本地确定性安全 `watch` 响应。

## nofx

nofx 通过 OpenAI 兼容 chat 路径接入：

```text
https://api.example.com/nofx/kronos/v1
```

`capture` 模式下，nofx 返回格式与调试成功的结构保持一致：

```text
<reasoning>
...
</reasoning>

<decision>
```json
[
  {"symbol": "ZECUSDT", "action": "hold"}
]
```
</decision>
```

已有持仓时返回对应币种 `hold`；无持仓时，对识别到的币种返回 `wait`。代理会校验 `<decision>` 中 JSON 可解析，避免平台解析失败。

当前已支持从 nofx 的 `=== SYMBOL Market Data ===` 段落提取币种。后续本地 adapter 仍可继续读取 `~/nofx/nofx` 与 `~/nofx/strategies/*.json` 做策略导入、回放和回测。

## 公网部署注意事项

当前端口约定为 `30007`。公网域名示例统一使用：

```text
https://api.example.com
```

公网部署必须设置 `ALPHA_PROXY_API_KEY`，并要求平台发送 `Authorization: Bearer ...` 或 `X-Api-Key`。

建议在反向代理层同时配置：

- 只允许必要的 `GET`/`POST`。
- 限制请求体大小。
- 做基础 IP/频率限制。
- Python 服务尽量只暴露给反向代理，由反向代理对公网提供 TLS 和域名入口。
