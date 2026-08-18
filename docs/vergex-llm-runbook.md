# Vergex LLM 回测运行手册

## 当前结论

截至 2026-08-18，AI500、Nexus 的代码策略和 LLM 小批回测均未通过部署 gate。系统必须保持研究模式，不启动持续模拟账户。AI500 的外部行情审计已通过；Nexus 报告完整性通过，23 个交易币种中 18 个通过，整体仍未通过。

| 代理/模式 | 样本 | 收益 | PF | 结论 |
|---|---:|---:|---:|---|
| AI500 代码冻结 OOS | 1 笔 | +0.018% | 无 | 样本不足 |
| Nexus 代码冻结 OOS | 101 笔 | -1.618% | 0.855 | 不通过 |
| AI500 LLM 前 40 决策 | 1 笔 | -0.457% | 0.000 | schema 38/40，不通过 |
| Nexus LLM 前 40 决策 | 1 笔 | +1.139% | 无 | 仅 1 笔且响应不完整，不通过 |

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

## 单批与比较

```bash
.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite \
  --agent Nexus \
  --walkforward-report reports/vergex/nexus-walkforward.json \
  --mode compare \
  --max-decisions 10 \
  --max-provider-calls 10 \
  --cache /tmp/vergex_nexus_llm.sqlite \
  --execute-llm \
  --output reports/vergex/nexus-llm-compare.json
```

`compare` 在同一时间线、账户、费用、滑点和冻结代码配置上同时推进 code/LLM。模型只选择方向和动作；数量、ATR 止损、目标和 0.5% 风险预算由代码确定。重新运行相同参数会优先使用缓存。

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

输出文件：

- `reports/vergex_llm_stages/<agent>/stage1_schema.json`
- `reports/vergex_llm_stages/<agent>/stage2_behavior.json`
- `reports/vergex_llm_stages/<agent>/manifest.json`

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
