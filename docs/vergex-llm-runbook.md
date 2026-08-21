# Vergex LLM 回测运行手册

## 当前结论

截至 2026-08-21，AI500 v2 开发期回放通过除“冻结 OOS 窗口”外的诊断 gate，允许进入后续数据上的持续影子验证，但仍禁止真实下单。Nexus 和旧 AI500 策略继续保持研究模式。AI500 的外部行情审计已通过；Nexus 报告完整性通过，23 个交易币种中 18 个通过，整体仍未通过。

| 代理/模式 | 样本 | 收益 | PF | 结论 |
|---|---:|---:|---:|---|
| AI500 代码冻结 OOS | 1 笔 | +0.018% | 无 | 样本不足 |
| Nexus 代码冻结 OOS | 101 笔 | -1.618% | 0.855 | 不通过 |
| AI500 LLM 前 40 决策 | 1 笔 | -0.457% | 0.000 | schema 38/40，不通过 |
| Nexus LLM 前 40 决策 | 1 笔 | +1.139% | 无 | 仅 1 笔且响应不完整，不通过 |
| AI500 LLM v2 开发期 | 118 笔 | +12.112% | 1.426 | 仅进入前向影子验证 |

LLM 小批结果只用于协议和行为验证，不能与完整冻结 OOS 收益直接等价比较。两批实际模型均为 `deepseek-v4-flash:cloud`，thinking 关闭。

AI500 的 40 决策探索批次早于最终 `vergex-llm-tools-v2` 精简工具协议；为遵守“不自动追加预算”，未用新协议重复付费调用。Nexus 批次使用最终协议。两者的报告均记录 `git_dirty=true`，只作为研发证据，不作为可复现基线。

## 前置条件

项目根目录 `.env` 必须配置非空的：

```text
LLM_OLLAMA_KEY
LLM_OLLAMA_BASE
LLM_OLLAMA_MODEL=deepseek-v4-flash:cloud
```

运行器只接受 `deepseek-v4-flash[:tag]`，不会回退到 Claude 或其他模型。API key 不写报告、不进入缓存键摘要。

数据库以 `mode=ro` 和 `query_only=ON` 打开，正文 batch 默认 4、硬上限 8。LLM 缓存位于 `/tmp/vergex_llm_stages`，每个文件上限 50 MiB；`reports/` 为本地实验产物，不提交 Git。

## 无网络检查

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --preflight
```

将 `ai500` 和报告路径替换为 `Nexus` / `reports/vergex/nexus-walkforward.json` 即可检查 Nexus。preflight 校验数据库身份、冻结版本、OOS 边界、模型、缓存和预算，不发网络请求。

## 代码冻结 OOS 回测

代码策略使用独立入口，不加载 LLM 配置、不发网络请求，报告中只包含 `code` 账户：

```bash
.venv/bin/python scripts/run_vergex_code_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent Nexus \
  --walkforward-report reports/vergex/nexus-walkforward.json \
  --max-decisions 40 \
  --output reports/vergex/nexus-code-only-40.json
```

省略 `--max-decisions` 即运行完整冻结 OOS。要与 LLM 报告比较时，两边必须使用相同的
`--max-decisions`；代码全量 OOS 与 LLM 前 40 次决策不能直接择优。

## LLM 单批回测

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent Nexus \
  --walkforward-report reports/vergex/nexus-walkforward.json \
  --max-decisions 10 \
  --max-provider-calls 10 \
  --cache /tmp/vergex_nexus_llm.sqlite \
  --execute-llm \
  --output reports/vergex/nexus-llm-only-10.json
```

该入口只推进 `llm` 账户。模型选择方向和动作；数量、ATR 止损、目标和 0.5% 风险预算
由确定性风控代码约束。重新运行相同参数会优先使用缓存。`--mode` 参数已移除，避免
一次运行同时生成代码和 LLM 结果。

`--llm-strategy-version` 显式选择策略提示词。默认 `vergex-llm-strategy-v1` 用于复现旧报告；
`vergex-llm-strategy-v2` 是 AI500 的对称多周期趋势研究版。v2 只有在所需周期的 EMA、MACD
和 RSI 已全部形成时才调用模型，预热期只累计历史并记为 `warmup_skips`，不判断方向、不开仓、
不消耗接口请求。LLM schema 有效率以 `provider_eligible_decisions` 为分母，不把无调用预热算成
无效响应。

## 两阶段运行

```bash
.venv/bin/python scripts/run_vergex_llm_staged.py \
  --db alpha_backtest_lab.sqlite \
  --agent Nexus \
  --walkforward-report reports/vergex/nexus-walkforward.json \
  --output-dir reports/vergex_llm_stages \
  --cache-dir /tmp/vergex_llm_stages \
  --execute-llm
```

第一阶段最多 10 次 HTTP 尝试。只有模型身份、10/10 完成、schema 有效率至少 98%、无长度截断、实际平均输入不超过 10,000 token 且遥测完整时，才进入第二阶段。第二阶段重放前 10 条缓存并最多新增 30 次 HTTP 尝试；重试也消耗预算。失败后停止，不自动增加预算。

两个阶段生成的都是 LLM-only 报告，不执行代码策略。早于本次拆分生成的历史
`reports/vergex_llm_stages` 报告包含混合模式元数据，只保留为研发证据，不能输入新的比较器。

输出文件：

- `reports/vergex_llm_stages/<agent>/stage1_schema.json`
- `reports/vergex_llm_stages/<agent>/stage2_behavior.json`
- `reports/vergex_llm_stages/<agent>/manifest.json`

## 独立比较与择优

代码和 LLM 都完成后，再离线比较两份报告：

```bash
.venv/bin/python scripts/compare_vergex_reports.py \
  --code-report reports/vergex/nexus-code-only-40.json \
  --llm-report reports/vergex_llm_stages/nexus/stage2_behavior.json \
  --output reports/vergex/nexus-code-llm-comparison-40.json
```

比较器不运行策略、不调用模型，只读取小型 JSON 报告。它会拒绝旧的混合报告，以及代理、
数据库 SHA、冻结版本、OOS 边界、决策数、账户配置或时间线 SHA 不一致的报告。只有各自
部署 gate 已通过的候选才参与收益择优；都未通过时 `winner` 为 `null`，系统保持研究模式。

## 全历史研究回放

需要扩大 LLM 行为和交易样本时，可以显式运行冻结版本范围内的全部历史。该模式包含开发期，
因此无论收益如何都会写入 `frozen_oos_window=false` 并强制禁止部署，也不能输入 OOS 比较器：

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --research-full-history \
  --max-decisions 5000 \
  --max-provider-calls 15000 \
  --max-estimated-prompt-tokens 12000 \
  --max-output-tokens 2048 \
  --cache /tmp/vergex_llm_full/ai500-full-history.sqlite \
  --execute-llm \
  --output reports/vergex/ai500-llm-research-full-history.json
```

报告仍只包含 `llm` 账户。这个结果用于诊断跨版本稳定性、积累交易样本和决定下一版研究方向，
不能替代冻结 OOS 或真正的后续前向数据。

截至 2026-08-20，AI500 全历史研究回放已经完成。报告仅保存在本地
`reports/vergex/ai500-llm-research-full-history.json`，SHA-256 为
`74ccc1af4b95344ab78c0af2aeffa20960f3e5f6e0ce5ee04fdfdba00e10fbd6`。
3,137 个决策产生 170 笔已平仓交易，收益 -10.310%、PF 0.744、最大回撤 11.079%，
双倍成本收益 -13.567%；虽然 LLM 有效率为 98.06%，但所有收益 gate 均失败。该结果否定
当前 AI500 LLM 策略的跨历史稳定性，不得因短窗口 OOS 盈利而进入持续模拟盘。

## v2 开发期回放

新策略必须先使用开发期，不读取冻结 OOS：

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --research-development-only \
  --llm-strategy-version vergex-llm-strategy-v2 \
  --max-decisions 5000 \
  --max-provider-calls 5000 \
  --max-estimated-prompt-tokens 15000 \
  --max-output-tokens 2048 \
  --cache /tmp/vergex_llm_v2/ai500-development.sqlite \
  --execute-llm \
  --output reports/vergex/ai500-llm-v2-development.json
```

15,000 是按字符数计算的保守本地估算上限，不是实际 token 目标。第一批真实响应显示估算约为
实际输入的 1.5 倍；实际平均输入仍要求不超过 10,000 token。开发期报告始终强制
`frozen_oos_window=false`，只能选择一个候选进入未来数据验证，不能直接部署。

长任务应使用退出 SSH 后仍存活的控制器。`start` 后无需保持当前 shell；状态和日志路径会打印：

```bash
.venv/bin/python scripts/run_vergex_llm_job.py start \
  --name ai500-v2-development -- \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --research-development-only \
  --llm-strategy-version vergex-llm-strategy-v2 \
  --max-decisions 5000 \
  --max-provider-calls 5000 \
  --max-estimated-prompt-tokens 15000 \
  --max-output-tokens 2048 \
  --cache /tmp/vergex_llm_v2/ai500-development.sqlite \
  --execute-llm \
  --output reports/vergex/ai500-llm-v2-development.json

.venv/bin/python scripts/run_vergex_llm_job.py status --name ai500-v2-development
.venv/bin/python scripts/run_vergex_llm_job.py stop --name ai500-v2-development
```

## AI500 v2 持续前向影子账户

前向服务只处理 `--forward-start` 之后新捕获的请求。代码策略和 LLM 策略共享同一条只含已闭合
K 线的行情时间线，但各自拥有独立余额、持仓、挂单、成交、成本和权益曲线；任一账户的动作不会
进入另一账户。服务只做反事实影子撮合，报告始终记录 `real_order_execution=false` 和
`deployment_allowed=false`。

候选固定为 `reports/vergex/ai500-llm-v2-development.json`，SHA-256 必须为
`8b997ea06af1ab1a6782286634dc120d5c25feff23f094d1c20bc46e77ae9585`。运行器同时冻结
walk-forward prompt 版本、策略参数、账户参数、模型、thinking 和 token 上限；未知 prompt 版本会
立即停机，不能与原样本混算。

首次启动前用当前 UTC 时间生成且永久保留一个前向起点。长任务必须由后台控制器启动：

```bash
FORWARD_START="2026-08-21T14:00:00+00:00"

.venv/bin/python scripts/run_vergex_forward_job.py start \
  --name ai500-v2-forward -- \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --candidate-report reports/vergex/ai500-llm-v2-development.json \
  --candidate-sha256 8b997ea06af1ab1a6782286634dc120d5c25feff23f094d1c20bc46e77ae9585 \
  --forward-start "$FORWARD_START" \
  --state reports/vergex/forward/ai500-v2-state.json \
  --report reports/vergex/forward/ai500-v2-report.json \
  --cache reports/vergex/forward/ai500-v2-cache.sqlite \
  --batch-size 4 \
  --max-provider-calls 9000 \
  --max-estimated-prompt-tokens 15000 \
  --max-output-tokens 2048 \
  --llm-thinking-mode disabled \
  --execute-llm

.venv/bin/python scripts/run_vergex_forward_job.py status --name ai500-v2-forward
.venv/bin/python scripts/run_vergex_forward_job.py stop --name ai500-v2-forward
```

重启时必须使用 metadata 中完全相同的命令和 `FORWARD_START`；状态契约不一致会拒绝恢复。
数据库始终通过只读、`query_only`、keyset 游标和最多 8 条正文的 batch 读取。每个完整 batch 后
原子替换状态与报告；批处理中异常时保留上一完整检查点，并利用 LLM 缓存重放。可用空间低于
2 GiB、缓存超过 50 MiB、LLM 预算耗尽或 prompt 版本漂移都会 fail closed 停机。

前向择优至少需要连续观察 14 天且候选账户至少 50 笔已平仓交易，并同时满足：收益为正、
PF 至少 1.1、最大回撤不超过 10%、双倍成本收益为正；LLM 还要求 schema 有效率至少 98%。
通过后报告只会给出 `manual_review_for_promotion`，不能自动接真实交易。

## 部署 gate

代码或 LLM 候选都必须同时满足：至少 30 笔已平仓交易、收益为正、PF 至少 1.1、最大回撤不超过 10%、双倍成本仍为正。LLM 还必须达到至少 98% schema 有效率。行情采用 `captured_prompt_only` 模式：只使用数据库中 Agent 当时实际可见的数据，不用外部 K 线补齐、插值或扩大历史窗口。

先用冻结 OOS replay 生成外部行情审计。命令默认只打印预算，只有显式加入
`--execute-network` 才会读取 Binance 官方 USD-M 归档；ZIP 只在内存中按大小上限解压，
数据库始终以只读、keyset、正文批次不超过 8 条的方式流式读取：

```bash
.venv/bin/python scripts/audit_vergex_external_market.py \
  --db alpha_backtest_lab.sqlite \
  --oos-replay-report reports/vergex/ai500-oos-replay.json \
  --output reports/vergex/external-market/ai500-binance-usdm.json \
  --execute-network
```

外部报告可以传给预检或分阶段 LLM 回测，但只作为来源差异诊断，不参与部署 gate：

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --external-audit reports/vergex/external-market/ai500-binance-usdm.json \
  --preflight
```

硬数据门禁来自冻结 walk-forward 报告的 `data_gate`：数据库身份和版本必须匹配、OOS
请求必须存在、prompt 解析率必须至少 98%，且首见闭合 K 线时间线不得使用未来数据。
缺失行情保持缺失，相应信号跳过，不允许从 Binance 或其他交易所回填。外部审计只比较
动态候选池在 prompt 中实际出现的时刻，用来发现可能的聚合源、价格缩放或修订差异；
审计失败会记录在 `external_market_diagnostic`，但不会因为第三方源不透明而误杀策略。

## 审查清单

交给独立代码审查时重点检查：

1. `RollingMarketState.observe` 后的 prompt 是否只含决策时点已闭合 K 线。
2. 紧凑 builder 是否完全不读取捕获账户、绩效、持仓和挂单字典。
3. Ollama 原生 `tools` / `message.tool_calls` / `think=false` 映射及缓存键隔离。
4. LLM 开仓的 ATR sizing、下一根执行周期开盘成交和账户风险拒单。
5. `max_provider_calls` 是否把重试计入硬预算，stage gate 是否对缺失响应 fail closed。
6. 代码/LLM 是否共享冻结 split、版本 allowlist、账户配置和时间线。

审查不应放宽当前部署结论。任何新增付费复验应作为新的显式批次保留独立报告。
