# AlphaBacktestLab

跨 session 接手与当前 Vergex 研究状态：先读 [docs/session-handoff.md](docs/session-handoff.md)。该文档记录最新进度、约束、报告及下一步计划；下文部分功能/路线说明保留历史背景。

导航：[文档索引](docs/README.md) · [脚本说明与运行入口](scripts/README.md)。当前 AI500/HugeIncrease 研究及严格清洗已停止继续推进，代码和证据保留；不自动启动新回测。

AlphaBacktestLab 是一个独立的 AI 交易实验项目，用于平台提示词和行情数据采集、策略回放、回测，以及后续实盘信号生成。当前实现范围刻意收窄：项目提供一个 OpenAI 兼容的 LLM 代理，采集平台请求并返回确定性的安全响应，使常规 `capture` 采集不消耗上游模型 token。

## 背景

Vergex 可以配置第三方 OpenAI 兼容模型接口。本项目把代理配置为 Vergex 的模型端点，接收提示词和行情上下文，完整记录请求/响应数据，并返回稳定响应，避免平台调用报错。

Vergex 的 Agent 名称（例如 `Kronos`、`Nexus`）不是模型名称（例如 `deepseek-v4-flash`、`gpt-5.5`）。代理会分别存储平台、Agent 和模型。平台和 Agent 以路由为准，例如 `/vergex/nexus/v1`。

nofx 是本机 AI 交易系统，路径为 `~/nofx/nofx`，策略 JSON 文件位于 `~/nofx/strategies/*.json`。当前代理已经支持 nofx 的 HTTP capture 响应格式，后续可以继续补本地 adapter、回放和回测能力。

## 当前范围

已经实现：

- OpenAI 兼容的 `chat/completions` 代理。
- 仅接受固定平台/Agent 路由，降低公网扫描面。
- 从 URL 路由解析平台和 Agent，并作为可信身份落库。
- 请求写入 SQLite，包括 chat、models、health、鉴权失败等审计信息；`403` 请求不落库。
- 主库写入失败时把完整抓包原子暂存到本地文件，客户端仍收到原有 `200` 响应，暂存记录可随后回灌。
- `capture` 模式返回确定性安全响应，不请求上游模型。
- Vergex capture：支持 `tool_calls/function_call` 的 watch 响应，也支持无工具请求的中文文本兜底。
- nofx capture：返回 `<reasoning>` 与 `<decision>` 包裹的 JSON，持仓返回 `hold`，空仓返回 `wait`。
- `capture` 响应默认延迟 15-30 秒，模拟正常模型响应时间。
- `debug` 模式通过 `LLM_API_KEY`、`LLM_API_BASE`、`LLM_MODEL` 透传到上游 LLM，用于协议调试。
- 公网部署可通过 `ALPHA_PROXY_API_KEY` 鉴权。
- 支持 `30007` 端口的后台 start/status/stop 脚本。
- NOFX 大 prompt 的只读分批解析、完成 K 线去重和数据质量审计。
- NOFX 多周期代码策略、下一根开盘成交、费用/滑点和 70/30 时间切分回测。
- NOFX capture 响应回放及 OpenAI 兼容模型的受控回放、缓存和决策 schema 校验。
- NOFX 状态化模拟账户、账户/持仓反事实注入、代码与 LLM 共时间线比较及部署门槛。
- NOFX compact 特征 prompt、无未来数据审计和 5,000-10,000 token 输入硬 gate。
- NOFX 代码策略 4 折 walk-forward，以及费用、滑点和执行延迟联合压力测试。
- NOFX LLM 10+30 分阶段 runner；schema/token gate 未通过时自动停止扩批。
- NOFX OOS 15m prompt 行情与 Hyperliquid 的有界、流式价格一致性审计。
- Vergex ai500/Nexus 多版本 parser、组合模拟账户、代码策略及 4 折 walk-forward。
- Vergex 冻结 OOS 独立重放、prompt 原生数据硬门禁，以及不回填行情的可选外部差异诊断。
- Vergex Ollama Cloud 原生工具调用、紧凑账户/行情 prompt，以及相互独立的代码和 10+30 分阶段 LLM 回测。

暂未实现：

- nofx 策略 JSON 导入和本地执行。
- 基于回测参数的实盘信号生成。

这些后续工作在 [docs/roadmap.md](docs/roadmap.md) 中说明，应在采集到足够真实样本后再展开。


NOFX 当前数据事实、无未来函数约束、回测命令和上线门槛见
[docs/nofx-strategy-backtest-development-guide.md](docs/nofx-strategy-backtest-development-guide.md)。

统一反事实回测入口：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode code \
  --window out-of-sample \
  --output /tmp/nofx_counterfactual_code_oos.json
```

代码策略滚动验证：

```bash
.venv/bin/python scripts/run_nofx_walkforward.py \
  --output /tmp/nofx_walkforward.json
```

LLM 分阶段 gate：

```bash
.venv/bin/python scripts/run_nofx_llm_staged.py --execute-llm
```

独立 15m 行情审计：

```bash
.venv/bin/python scripts/audit_nofx_external_15m.py \
  --window out-of-sample \
  --execute-network \
  --output /tmp/nofx_external_15m_oos.json
```

零新增 LLM 调用的同窗报告比较：

```bash
.venv/bin/python scripts/compare_nofx_reports.py \
  --code-report /tmp/nofx_code_first40.json \
  --llm-report reports/nofx_llm_stages_ollama_v3/stage2_behavior.json \
  --external-audit /tmp/nofx_external_15m_oos.json \
  --output /tmp/nofx_code_llm_decision.json
```

`--provider openai` 会自动读取项目根目录 `.env`，但真实调用还必须显式增加 `--execute-llm`。分阶段 runner 默认最多先发 10 次，gate 通过后才允许额外 30 次；每阶段缓存独立。

Vergex 的详细开发记录、当前 gate 结论和可复现命令见
[docs/vergex-ai500-nexus-backtest-development-plan.md](docs/vergex-ai500-nexus-backtest-development-plan.md)
与 [docs/vergex-llm-runbook.md](docs/vergex-llm-runbook.md)。无网络 preflight：

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --preflight
```

冻结 OOS 代码回测（不读取 LLM 配置）：

```bash
.venv/bin/python scripts/run_vergex_code_backtest.py \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --max-decisions 40 \
  --output reports/vergex/ai500-code-only-40.json
```

真实 LLM-only 分阶段 gate（最多先 10 次，通过后额外 30 次）：

```bash
.venv/bin/python scripts/run_vergex_llm_staged.py \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --execute-llm
```

两份报告同窗时再执行离线比较：

```bash
.venv/bin/python scripts/compare_vergex_reports.py \
  --code-report reports/vergex/ai500-code-only-40.json \
  --llm-report reports/vergex_llm_stages/ai500/stage2_behavior.json \
  --output reports/vergex/ai500-code-llm-comparison-40.json
```

## 接口约定

平台配置 API Base 时使用以下格式：

```text
https://api.example.com/{platform}/{agent}/v1
```

示例：

```text
https://api.example.com/vergex/nexus/v1
https://api.example.com/vergex/kronos/v1
https://api.example.com/nofx/kronos/v1
```

平台相对拼接 `/chat/completions` 后，实际请求为：

```text
https://api.example.com/{platform}/{agent}/v1/chat/completions
```

代理只接受以下 chat 路径：

```text
/{platform}/{agent}/v1/chat/completions
```

代理只接受以下 models 路径：

```text
/{platform}/{agent}/v1/models
```

健康检查路径固定为：

```text
/healthz
```

启用鉴权时，`/healthz` 也需要通过鉴权。其他所有路径返回 `403 Forbidden`，且 `403` 请求不写入数据库。

路由值可以使用小写，落库时会规范化：例如 `vergex` 存为 `Vergex`，`nexus` 存为 `Nexus`。

## 鉴权

公网部署必须设置 `ALPHA_PROXY_API_KEY`。设置后默认要求所有有效路由带鉴权。

支持两种请求头：

```text
Authorization: Bearer <ALPHA_PROXY_API_KEY>
X-Api-Key: <ALPHA_PROXY_API_KEY>
```

历史 `VERGEX_PROXY_*` 环境变量仍作为兼容 fallback 保留，方便旧启动脚本平滑迁移。

公网部署还可以设置 `ALPHA_PROXY_MAX_BODY_BYTES` 限制请求体大小，默认值为 `1048576` 字节。

## 启动

安装依赖：

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

常规采集使用 `capture` 模式：

```bash
export ALPHA_PROXY_API_KEY='replace-with-a-long-random-token'
export ALPHA_PROXY_CAPTURE_DELAY_MIN_SECONDS=15
export ALPHA_PROXY_CAPTURE_DELAY_MAX_SECONDS=30
./scripts/run_proxy_job.py start --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode capture
```

协议调试才使用 `debug` 模式：

```bash
export ALPHA_PROXY_API_KEY='replace-with-a-long-random-token'
export LLM_API_KEY='upstream-key'
export LLM_API_BASE='https://api.example.com/upstream/v1'
export LLM_MODEL='deepseek-v4-flash'
./scripts/run_proxy_job.py start --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode debug
```

本地前台排查：

```bash
./scripts/run_proxy.py --host 0.0.0.0 --port 30007 --db alpha_backtest_lab.sqlite --mode capture --require-auth --api-key "$ALPHA_PROXY_API_KEY"
```

后台任务控制：

```bash
./scripts/run_proxy_job.py status --port 30007
./scripts/run_proxy_job.py stop --port 30007
```

## 模式说明

`capture` 模式记录请求并返回确定性安全响应，不调用上游 LLM。

- Vergex：如果请求提供安全的 `watch`/`observe`/`wait` 工具，代理会为每个识别到的币种返回工具调用；如果请求不带工具，则返回中文等待文本：`信号模糊，暂无明显趋势，空仓等待明确触发。`
- nofx：返回 nofx 期望的 `<reasoning>` 与 `<decision>` 格式。已有持仓返回 `hold`，无持仓时对识别到的币种返回 `wait`。
- 默认延迟由 `ALPHA_PROXY_CAPTURE_DELAY_MIN_SECONDS` 到 `ALPHA_PROXY_CAPTURE_DELAY_MAX_SECONDS` 控制，默认 15-30 秒。本地快速测试可把两者都设为 `0`。

`debug` 模式记录请求，并把 chat completion 转发到配置好的上游 LLM。代理会关闭上游 streaming，以便检查响应结构。如果上游返回错误，或平台要求工具调用但上游没有返回工具调用，代理会回退到本地确定性安全响应并记录原因。

后续 `backtest` 和 `live` 模式保留在路线图中，应该作为明确的作业/服务实现，不混入当前 capture 代理。

## 数据库

默认数据库路径为 `alpha_backtest_lab.sqlite`。主要表：

- `agents`：平台名与 Agent 名的规范身份。
- `proxy_llm_requests`：解析后的 OpenAI 兼容 LLM 请求和响应。
- `proxy_http_requests`：HTTP 审计记录，包括 health、auth failure、models 等非 403 响应。
- `decisions`、`prompts`、`prompts_fts`：保留给回放兼容的决策和提示词数据。

请求头会自动脱敏鉴权敏感字段后再写库。

`prompts` 是提示词的权威数据表。为避免大型 FTS5 虚表的全表扫描阻塞抓包写入，代理请求路径不再同步更新 `prompts_fts`；现有全文搜索索引会保留，但重建前不包含部署后的新抓包。

## 抓包失败暂存与回灌

主数据库保存失败时，代理会把完整请求、响应和解析结果原子写入暂存目录，然后继续返回 `200`。默认目录是 `<数据库路径>.capture_spool`，例如：

```text
alpha_backtest_lab.sqlite.capture_spool/
├── pending/
└── replayed/
```

可以在启动前覆盖目录：

```bash
export ALPHA_PROXY_CAPTURE_SPOOL_DIR=/data/alpha-capture-spool
```

日志出现 `capture persisted to fallback spool` 表示 HTTP 响应已经正常返回，但主库抓包需要回灌。先确认数据库写入延迟已经恢复，或选择低流量时间，再检查和回灌：

```bash
find alpha_backtest_lab.sqlite.capture_spool/pending -maxdepth 1 -name '*.json' -type f | wc -l
python scripts/replay_capture_spool.py \
  --db alpha_backtest_lab.sqlite \
  --spool-dir alpha_backtest_lab.sqlite.capture_spool
```

命令逐条处理 `pending/`，成功提交数据库后把原文件移动到 `replayed/`；失败文件保留不动，并使命令退出码为 `1`。可以用 `--limit N` 限制本次尝试的文件数。汇总输出区分 `attempted`、`replayed`、`failed`、`skipped` 和 `remaining`。

回灌采用“至少一次”语义：如果进程恰好在数据库提交后、移动文件前退出，下一次可能写入可识别的重复记录，但不会主动丢弃未确认数据。本功能不会自动删除 `replayed/` 中的文件。

暂存文件权限为 `0600`，目录权限为 `0700`，但文件内容仍包含完整提示词、请求和响应。不要把暂存目录复制进 Git、普通日志目录或不受控的备份位置。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

当前测试覆盖解析器、严格路由、鉴权、health/models 审计、请求体大小限制、capture 延迟、Vergex 响应、nofx 响应、debug fallback、SQLite 写入和后台启动命令。
