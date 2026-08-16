# NOFX 策略开发与回测指导书

日期：2026-08-15

## 1. 结论与状态

本轮已经完成 NOFX 数据审计、状态化模拟账户、compact LLM 输入、代码策略 walk-forward、执行成本/延迟压力测试、分阶段 LLM gate 和独立 15m 行情核对。系统可以运行，但代码和 LLM 两种模式都没有通过部署门槛，不能启动持续模拟盘。

关键结论：

- 数据库大小为 23,151,210,496 bytes，审计时磁盘仅剩约 8.3 GiB。
- 全库有 91,061 条 LLM 请求；NOFX 只有 `Nofx/Kronos` 6,293 条。
- NOFX 覆盖 2026-05-23 10:21:44 UTC 至 2026-07-17 13:01:24 UTC，约 55 天，不是完整自然月的 2 个月。
- 6,293 条 NOFX prompt 全部解析成功，共重建 43,227 根唯一 K 线，币种为 BSB、HYPE、LAB、SUI、ZEC。
- 已捕获响应全部是 capture 安全响应，只包含 `wait`/`hold`，可以验证协议，不能证明 LLM 策略收益。
- 4 折 walk-forward 共 36 笔互不重叠验证交易；基准复合收益 +0.20%，Profit Factor 1.028，仅 2/4 折为正。
- 2 倍费用/滑点为 -3.66%，15 分钟延迟为 -2.90%，二者叠加为 -4.65%；代码策略 gate 失败。
- 100 个 OOS prompt 的 compact 审计无解析、候选、价格或未来数据错误；保守估算从 51.5k 降到 5.54k token，实际模型输入约 3.76k token。
- 旧兼容代理未透传 DeepSeek 非思考开关；现已改用 Ollama Cloud 原生 `/api/chat`，`think: false` 生效，模型为 `deepseek-v4-flash:cloud`。
- 原生 provider 的 schema 阶段 10/10 有效，行为阶段累计 40/40 有效，平均实际输入约 3.76k token，14 次开仓动作，无截断和意外 thinking。
- LLM 回放最终只形成 2 笔已平仓交易，两笔均止损：收益 -0.688%，PF 0，2 倍成本收益 -0.837%；LLM 策略部署 gate 失败。
- OOS 的 HYPE/SUI/ZEC 共 4,734 根 prompt 15m K 线全部匹配 Hyperliquid 同时间戳数据；收盘偏差 P95 为 8.78/12.07/14.08 bps，独立价格 gate 通过。
- 前 40 个同决策点的 code/LLM 对照中，code 为 +0.155%、PF 1.368，LLM 为 -0.688%、PF 0；两者都只有 2 笔，部署 winner 为空。
- 当前可交付的是可复现、自动停损的研究方案，不是可上线策略。

## 2. 数据源约束

### 2.1 只读策略

源库必须始终以 SQLite `mode=ro` 和 `PRAGMA query_only=ON` 打开。不得为回测修改、VACUUM 或迁移这份 23GB 采集库。

读取流程：

1. 使用 `idx_proxy_llm_agent_time` 只扫描 `Nofx/Kronos` 的 ID 和时间元数据。
2. 统一反事实入口默认每批读取 4 条大 prompt，底层允许配置 1-128。
3. 每条 prompt 解析后立即丢弃原始大文本，只在内存保留去重 K 线。
4. 不生成全量 prompt 副本或行情中间库；JSON 报告默认只有几十到几百 KiB。

### 2.2 已知数据问题

- 历史 `market_timestamp` 全为空。原因是旧代理只识别 `Timestamp:`，而 NOFX 使用 `Time:`。新代码已修复未来采集，历史回测直接从 prompt 的 `Time:` 读取。
- 每个 prompt 带 30 根历史 K 线和一根 `<- current` K 线。当前 K 线必须排除。
- 相邻快照会修订少量刚收盘 K 线。相同 `(symbol, timeframe, timestamp)` 冲突时保留“收盘后第一次观测值”，避免使用后续修订信息。
- 首个 prompt 自带采集开始前的历史 K 线。这些 K 线只允许用于指标热身，不允许产生历史信号。
- BSB 在 6 月底后停止供数。待成交信号 20 分钟失效；已持仓超过 60 分钟无新 K 线则以最后可见价格强制 `data_gap_exit`。
- README 记录的本机 `~/nofx/nofx` 和 `~/nofx/strategies` 在当前机器不存在，因此本轮以数据库内真实 system prompt 为权威策略来源。

## 3. 无未来函数契约

任何代码策略和 LLM 策略都必须满足：

1. 指标只用明确完成的 K 线重算，不直接信任 prompt 中当前 K 线的指标值。
2. K 线首次观测时间距离收盘超过 20 分钟时，只作历史热身，不生成信号。
3. 信号时间使用请求实际 `created_at`，成交发生在其后的第一根 15m K 线开盘。
4. 同一 K 线同时触发止损和止盈时，保守地先执行止损。
5. 手续费和滑点双边计入，默认分别为 5.5 bps 和 2 bps。
6. 参数只在每个 21 天滚动训练窗选择，紧随其后的 8 天验证窗只做评估；4 个验证窗互不重叠，不根据验证结果反向调参。

### 3.1 状态化执行链

```text
只读 SQLite -> prompt parser -> bounded rolling timeline
                                   |-> code policy -> simulated account
                                   |-> LLM policy  -> simulated account
                                                   -> deployment gates
```

- `source.py` 使用 `(created_at, id)` keyset 分页，不使用随数据量变慢的 OFFSET。
- `timeline.py` 每个币种/周期最多保留 512 根 K 线，冲突时保留第一次收盘后观测值。
- 两种 policy 共用同一行情时间线，但各自持有独立账户，防止相互污染。
- `prompt.py` 只替换一个 `Account:` 行和一个 `Current Positions:` 块；数量不精确时 fail closed。
- `account.py` 只用 15m bar 成交和管理仓位，下一根未来 15m 开盘成交，同 bar 止损优先。

## 4. 代码策略规范

### 4.1 规则来源

真实 `Kronos` prompt 的核心规则是：

- 15m 与 30m 同向。
- EMA20、MACD、RSI、成交量至少两个支持；候选策略要求三者全部支持。
- 1h 不能明显反向，4h 不能是强单边反向趋势。
- 最多一仓，正常每天 0-2 笔；候选策略收紧为每天 1 笔。
- 止损不超过约 1.2 ATR，收益风险比至少 3.2。
- 名义仓位不超过权益 50%，单笔风险预算 0.5% 权益。

### 4.2 Walk-forward 选择与结果

每折只在 21 天训练窗内比较三个预先固定的候选：`strict`、`balanced` 和 `confirmation_2`。候选先满足至少 10 笔、正收益、Profit Factor 不低于 1，再按 `收益率 - 0.5 * 最大回撤` 排序。随后参数冻结，在紧邻的 8 天验证窗测试。四个验证窗互不重叠，共覆盖 32 天。

四折都由训练数据独立选择 `strict`，且每折训练选择 gate 均通过：

```text
minimum_supporting_signals = 3
volume_ratio = 1.5
atr_stop_multiple = 0.8
reward_risk = 3.2
max_trades_per_day = 1
risk_fraction = 0.005
max_notional_fraction = 0.5
```

聚合验证结果：

| 场景 | 复合收益 | Profit Factor | 最差单折回撤 | 正收益折 | 交易数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 基准：5.5/2 bps 费用/滑点 | +0.200% | 1.028 | 3.706% | 2/4 | 36 |
| 2 倍成本：11/4 bps | -3.660% | 0.702 | 3.961% | 2/4 | 36 |
| 基准成本 + 15m 延迟 | -2.898% | 0.741 | 4.119% | 2/4 | 36 |
| 2 倍成本 + 15m 延迟 | -4.647% | 0.623 | 4.422% | 0/4 | 36 |

基准只通过交易数、收益方向和回撤检查，没有通过 PF 1.1 与至少 3/4 折为正；全部压力场景失败。策略保持研究模式。独立交易所 15m 价格核对结果见 5.1 节；价格数据质量通过不改变收益 gate 的失败结论。

## 5. LLM 回放规范

LLM 输出必须包含 `<decision>`，内部必须是 JSON 数组。校验器强制：

- action 只能是 `open_long`、`open_short`、`close_long`、`close_short`、`hold`、`wait`。
- symbol 必须属于该请求的候选集。
- 一次最多一个开仓动作。
- compact 模式开仓只要求模型提供 symbol、action、confidence 和 leverage；confidence 不低于 84，leverage 必须在 `(0, 2]`。
- compact 模式忽略模型额外生成的仓位、止损、止盈和风险数值，防止模型算术误差绕过统一风险层。
- full/captured 模式仍要求数值型 position size、stop loss、take profit 和 risk，并校验 50% 名义仓位上限、方向和至少 3.0 的收益风险比。
- 所有模式都保留一次最多一个开仓、候选标的、账户忙碌和每日交易次数校验。

当前 LLM 回测是 stateful counterfactual replay：每个决策点都把模拟权益、余额、已实现/未实现盈亏、保证金、持仓方向、数量、入场价、标记价、杠杆和止盈止损反写到后续历史 prompt。模型的开仓和平仓动作经同一校验器进入模拟账户，成交规则与代码模式一致。compact 模式在信号时只传入最新已完成 15m K 线的 ATR；账户在未来实际成交价上按实际权益计算 0.5% 风险预算、0.8 ATR 止损、3.2R 止盈和 50% 名义仓位上限。

compact 模式不再传 30 根原始 K 线。它对每个候选保留当前价、OI、funding，以及 15m/30m/1h/4h 的最新 OHLCV、EMA20/EMA50、EMA20 slope、MACD、RSI14、ATR14/ATR%、成交量比、一根收益率和最近 6 根已完成 15m K 线。系统 prompt 也改为无捕获账户数值的固定契约，模拟账户是唯一账户真值。

真实模型回放必须显式使用网络 provider 和 `--execute-llm`。DeepSeek 官方兼容接口使用 `--provider openai`；Ollama Cloud 使用 `--provider ollama`，原生请求发送到 `/api/chat` 并把 thinking 模式映射为 `think: false/true`。`--max-provider-calls` 是实际 HTTP 尝试的硬上限，重试也占额度；`--max-decisions` 是正常结束的决策数上限。相同 provider、endpoint、model、thinking 模式、生成参数、system prompt 和 user prompt 使用独立 SQLite 缓存，权限为 `0600`。

`--decision-cadence new-15m` 保持原始逐个 15m 决策点模式；`utc-daily` 仍流式推进全部行情和账户事件，但每个 UTC 日只在第一个有效决策点调用一次 policy。分阶段入口默认使用 `utc-daily`，并在任何网络调用前用只读索引计算可用日期上限。

本轮 100 个 OOS prompt 的零网络审计结果：

| 输入 | 平均字符 | 保守 token 估算 | 最大估算 |
| --- | ---: | ---: | ---: |
| 原始 full | 77,192 | 51,462 | 51,740 |
| compact | 8,303 | 5,535 | 5,582 |

候选集合、当前价和完成 K 线时间全部一致，未来特征错误为 0。最终真实批次的 provider 实际 prompt token 平均为 3,764。

旧兼容代理的三次相互隔离诊断批次如下。前两次定位 stale system prompt，第三次确认代理没有透传 thinking 开关：

| 批次 | 有效响应 | 平均输入 token | 平均输出 token | 结论 |
| --- | ---: | ---: | ---: | --- |
| 原 system + compact user，1,200 输出上限 | 3/10 | 5,758 | 1,069 | 7 次 length |
| compact system，1,200 输出上限 | 0/10 | 3,764 | 1,200 | 10 次 length |
| 请求 `thinking=disabled`，800 输出上限 | 0/10 | 3,764 | 800 | 代理未透传开关，10 次 length |

旧代理总计 30 次调用，均使用独立缓存；该结果不再作为当前 Ollama provider 的 gate 结论。

改用 Ollama Cloud 原生协议后，先执行了两轮 10-call 校准。校准暴露了模型收益风险比小数运算和 50% 仓位边界误差，因此没有放松安全校验，而是将 compact 模式的数值风险管理移入确定性账户。最终独立批次结果：

| 阶段 | 有效响应 | 平均实际输入 token | 最大估算 token | 开仓动作 | gate |
| --- | ---: | ---: | ---: | ---: | --- |
| schema | 10/10 | 3,740.70 | 5,545 | 2 | 通过 |
| behavior，累计 | 40/40 | 3,759.97 | 5,545 | 14 | 通过 |

累计用量为 150,399 输入 token 和 5,406 输出 token。账户只完成 2 笔交易，最终权益 9,931.24，收益 -0.688%，最大回撤 0.688%，PF 0，2 倍成本收益 -0.837%。该批次在当时的 schema 和行为扩展 gate 下通过，但旧报告没有保存后来加固要求的完整响应计数，因此不能通过当前 provider evidence gate；交易样本数、收益、PF 和成本压力部署 gate 也失败。可复现报告位于 `reports/nofx_llm_stages_ollama_v3/`。

上述 40-call 批次使用 `new-15m`，决策集中在少数日期，只适合验证协议和输出行为。当前 OOS 从 2026-07-01 至 2026-07-17 只有 17 个 UTC 日，在每日最多一笔的约束下理论上最多 17 笔；新的 daily capacity gate 对 40 次计划返回 `insufficient_utc_days`，且不会创建缓存或调用 LLM。

### 5.1 独立 15m 行情核对

独立来源使用 Hyperliquid mainnet 的公开 `candleSnapshot` 接口。接口一次只请求 OOS 的有界时间窗，不持久化外部全量 K 线；数据库侧继续用只读 keyset 批次流式解析。官方接口说明见 [Hyperliquid Info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint)。

仅接受交易所元数据中的精确 symbol 映射：`HYPEUSDT -> HYPE`、`SUIUSDT -> SUI`、`ZECUSDT -> ZEC`。BSB 和 LAB 在该永续集合中没有精确映射，因此报告为 unsupported，不猜测替代币种。

OOS 为 2026-07-01 00:00 至 2026-07-17 13:01 UTC。实际只发出 3 次公开行情请求，并流式处理 495 条 prompt：

| 币种 | 匹配 K 线 | 内部覆盖率 | Close P95 偏差 | Close 最大偏差 |
| --- | ---: | ---: | ---: | ---: |
| HYPE | 1,578 | 100% | 8.776 bps | 36.313 bps |
| SUI | 1,578 | 100% | 12.070 bps | 34.591 bps |
| ZEC | 1,578 | 100% | 14.081 bps | 40.672 bps |

预先固定的精确映射范围 gate 是：逐币种至少 100 根，内部与外部时间戳覆盖率都至少 98%，prompt 解析率至少 98%，close P95 不高于 50 bps，close 最大偏差不高于 200 bps。三个币种全部通过，实际 prompt 解析率为 100%，外部连续覆盖率均为 99.37%。外部时间窗每币种比 prompt 多 10 根连续 K 线，prompt 内部没有任何时间戳缺少外部参考。跨场所成交量口径差异较大，只报告 internal/external 比率，不参与 gate，也不覆盖 prompt 原值。

该结论只排除了明显的 prompt 价格修订偏差和时间错位，不证明策略有收益，不允许绕过 walk-forward、成本压力或交易样本数门槛。

### 5.2 Code/LLM 同窗离线决策

旧 V3 行为批次的安全 cache key 已被后续 `ollama-native-chat-v2` 加固版本主动失效，因此不迁移旧键，也不为比较重发模型请求。对照方法是在同一 OOS 起点、`new-15m` cadence 和 40 决策上限下单独重跑 code，再将 code 报告、已冻结的 LLM 报告和独立行情审计报告离线合并。合并器逐项要求 engine、split、账户/策略参数、44 条请求、40 个决策和最后 request id `71897` 完全相同，并比较完整有序决策 request ID 序列的 SHA-256；聚合计数相同但任一中间决策点不同也会 fail closed。

| 模式 | 交易数 | 收益 | PF | 2 倍成本收益 | 最大回撤 |
| --- | ---: | ---: | ---: | ---: | ---: |
| code | 2 | +0.155% | 1.368 | +0.005% | 0.421% |
| LLM | 2 | -0.688% | 0 | -0.837% | 0.688% |

短窗描述性领先是 code，但它不是部署 winner，因为两者都远少于 30 笔。旧 V3 报告虽然有 40/40 有效响应，却没有保存加固后要求的 `complete_responses` 计数，离线合并器按 fail-closed 判定 provider evidence 未通过；不得从旧缓存补写或推断该字段。HYPE/SUI/ZEC 的价格一致性 gate 已通过，但 BSB/LAB 没有独立精确映射，所以完整候选 universe 的部署前置条件也未通过。最终 action 为 `remain_in_research_mode`。

## 6. 运行命令

快速数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --max-requests 20
```

完整数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --output /tmp/nofx_audit.json
```

compact prompt 的 100 样本零网络审计：

```bash
.venv/bin/python scripts/audit_nofx_prompt_compression.py \
  --max-decision-prompts 100 \
  --output /tmp/nofx_prompt_compression.json
```

OOS 独立 15m 价格核对；默认最多 6 次 HTTP 尝试，当前精确映射只计划 3 次：

```bash
.venv/bin/python scripts/audit_nofx_external_15m.py \
  --window out-of-sample \
  --batch-size 4 \
  --max-network-calls 6 \
  --execute-network \
  --output /tmp/nofx_external_15m_oos.json
```

四折代码策略 walk-forward：

```bash
.venv/bin/python scripts/run_nofx_walkforward.py \
  --batch-size 4 \
  --train-days 21 \
  --validation-days 8 \
  --folds 4 \
  --output /tmp/nofx_walkforward.json
```

统一入口的样本外代码回测：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode code \
  --window out-of-sample \
  --batch-size 4 \
  --output /tmp/nofx_counterfactual_code_oos.json
```

与已冻结的前 40 个 LLM 决策构造完全同窗的 code 报告：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode code \
  --window out-of-sample \
  --decision-cadence new-15m \
  --max-decisions 40 \
  --batch-size 4 \
  --output /tmp/nofx_code_first40.json
```

离线校验三个报告的时间线、数据质量、provider 证据和部署 gate；该命令不读取大数据库，也不调用 LLM：

```bash
.venv/bin/python scripts/compare_nofx_reports.py \
  --code-report /tmp/nofx_code_first40.json \
  --llm-report reports/nofx_llm_stages_ollama_v3/stage2_behavior.json \
  --external-audit /tmp/nofx_external_15m_oos.json \
  --output /tmp/nofx_code_llm_decision.json
```

全窗口代码回测：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode code \
  --window full \
  --batch-size 4 \
  --output /tmp/nofx_counterfactual_code_full.json
```

零成本的 capture 响应状态化回放与代码对照：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode compare \
  --provider captured \
  --window out-of-sample \
  --output /tmp/nofx_counterfactual_captured.json
```

Ollama Cloud 配置使用独立环境变量：

```dotenv
LLM_OLLAMA_KEY=your_ollama_api_key
LLM_OLLAMA_BASE=https://ollama.com/v1
LLM_OLLAMA_MODEL=deepseek-v4-flash:cloud
```

Ollama provider 会把尾部 `/v1` 规范化为 Cloud host，再请求原生 `/api/chat`。真实模型预检不发网络请求且不显示密钥：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode compare \
  --provider ollama \
  --preflight
```

单批精确 10 个 LLM 决策；脚本自动读取项目根目录 `.env`：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode llm \
  --provider ollama \
  --window out-of-sample \
  --max-decisions 10 \
  --max-provider-calls 10 \
  --llm-prompt-mode compact \
  --llm-thinking-mode disabled \
  --cache /tmp/nofx_llm_counterfactual_cache.sqlite \
  --max-cache-mib 64 \
  --execute-llm \
  --output /tmp/nofx_counterfactual_llm_stage1.json
```

推荐使用自动 gate 的分阶段入口。默认 daily cadence 会先检查 OOS 是否至少覆盖计划所需的 40 个 UTC 日；不足时零网络调用停止。容量足够时先跑 10 次，只有样本数完整、有效率至少 98%、token 和原生响应遥测完整且没有 length 截断时，才复制第一阶段缓存并允许额外 30 次；第二阶段还要求至少产生一次有效开仓：

```bash
.venv/bin/python scripts/run_nofx_llm_staged.py \
  --execute-llm \
  --output-dir reports/nofx_llm_stages \
  --provider ollama \
  --decision-cadence utc-daily \
  --cache-dir /tmp/nofx_llm_stages
```

每阶段都有独立报告和缓存，硬预算不会自动增加。stage gate 要求实际决策数严格等于计划数；Ollama 还要求每个响应都有 `done=true`、合法 `done_reason` 和正数 token 计数。若 provider 先耗尽 HTTP 尝试，统一入口仍以状态码 3 结束并写出报告。

完整测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## 7. 上线门槛

代码策略或 LLM 策略进入模拟盘前必须同时满足：

- 数据解析错误为 0。
- 样本外至少 30 笔交易；当前候选只有 17 笔，不满足。
- 样本外 Profit Factor 大于 1.1。
- 样本外最大回撤不高于 10%。
- 手续费和滑点压力测试后仍为正收益。
- LLM 决策有效率不低于 98%。
- 相邻时间切分或 walk-forward 结果方向一致。
- LLM 路径记录模型、注入后的 prompt 缓存键、token 和校验错误。
- Ollama 报告记录完整响应计数、合法结束原因和正数 token 遥测；缺失字段不能从旧缓存推断。
- 部署所含全部候选币种都有精确独立行情映射，或策略显式排除未核验币种；只提交候选全集的子集审计不能通过。

当前结论：研究与回测基础设施及当前 Ollama provider 实现已通过测试；旧 V3 报告的加固遥测证据不完整，代码策略和 LLM 策略的部署 gate 也均未通过，持续模拟盘未开发且不得启动。

## 8. 后续开发顺序

1. 已冻结 Ollama schema/provider 基线；后续运行复用缓存并为每批设置独立 HTTP 硬预算。
2. 已接入 Hyperliquid 15m 独立价格审计；保持精确 symbol 映射和有界请求，不能用外部成交量覆盖 prompt。
3. 为 BSB/LAB 接入精确独立来源，或在下一版策略中预先排除它们；不能使用猜测映射。
4. 根据 walk-forward 和两笔 LLM 止损的失败原因重新定义信号候选，不使用本轮验证窗调参。
5. 先累计至少 40 个可用 UTC 日，再在新的独立 OOS 时间切片扩充 LLM 研究；保持每日交易上限，不为凑样本放松账户风控。
6. 代码与 LLM 分别积累至少 30-50 笔独立验证交易且通过全部 gate 后，才开发持续模拟账户服务。
7. 通过持续模拟盘后再设计 live signal，不复用 capture 代理请求线程执行回测或交易。
