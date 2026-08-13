# NOFX 策略开发与回测指导书

日期：2026-08-13

## 1. 结论与状态

本轮已经完成 NOFX 数据审计、状态化模拟账户、代码策略回测和 LLM 反事实回测闭环。系统可以运行，但代码和 LLM 两种模式都没有通过部署门槛，不能直接用于实盘或模拟盘选优。

关键结论：

- 数据库大小为 23,151,210,496 bytes，审计时磁盘仅剩约 8.3 GiB。
- 全库有 91,061 条 LLM 请求；NOFX 只有 `Nofx/Kronos` 6,293 条。
- NOFX 覆盖 2026-05-23 10:21:44 UTC 至 2026-07-17 13:01:24 UTC，约 55 天，不是完整自然月的 2 个月。
- 6,293 条 NOFX prompt 全部解析成功，共重建 43,227 根唯一 K 线，币种为 BSB、HYPE、LAB、SUI、ZEC。
- 已捕获响应全部是 capture 安全响应，只包含 `wait`/`hold`，可以验证协议，不能证明 LLM 策略收益。
- 状态化代码策略全样本收益为 +2.09%，但 2 倍交易成本压力下为 -1.18%。
- 2026-07-01 00:13:30 UTC 后的样本外收益为 -1.04%，Profit Factor 为 0.769，只有 17 笔交易。
- 真实 LLM 小批验证严格发出 3 次 HTTP 请求，2 次有效、1 次因收益风险比不足被拒绝，未产生交易；单次 prompt 约 4.3 万 token，不应直接扩大为全量付费回放。
- 比较器没有选出 winner；当前可交付的是可复现研究方案，不是可上线策略。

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
6. 参数只在前 70% 时间样本选择；后 30% 样本只允许做一次最终验证，不反向调参。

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

### 4.2 固定候选参数

样本内网格目标为：`收益率 - 0.5 * 最大回撤`，且至少 20 笔样本内交易。固定候选参数：

```text
minimum_supporting_signals = 3
volume_ratio = 1.5
atr_stop_multiple = 0.8
reward_risk = 3.2
max_trades_per_day = 1
risk_fraction = 0.005
max_notional_fraction = 0.5
```

状态化执行引擎最终结果：

| 窗口 | 收益 | 最大回撤 | 交易数 | 胜率 | Profit Factor |
| --- | ---: | ---: | ---: | ---: | ---: |
| 样本外，自 2026-07-01 00:13:30 UTC | -1.045% | 2.085% | 17 | 23.53% | 0.769 |
| 全样本 | +2.093% | 4.358% | 56 | 28.57% | 1.121 |

全样本在 2 倍手续费和滑点下收益为 -1.180%，样本外 Profit Factor 小于 1，策略不得进入模拟盘或 live 阶段。下一轮应优先改进信号定义或增加独立市场数据，而不是继续扩大当前小样本参数网格。

## 5. LLM 回放规范

LLM 输出必须包含 `<decision>`，内部必须是 JSON 数组。校验器强制：

- action 只能是 `open_long`、`open_short`、`close_long`、`close_short`、`hold`、`wait`。
- symbol 必须属于该请求的候选集。
- 一次最多一个开仓动作。
- 开仓必须提供数值型 leverage、position size、stop loss、take profit、confidence 和 risk。
- confidence 不低于 84，leverage 不高于 2，仓位不高于模拟账户权益的 50%。
- 止损和止盈方向正确，收益风险比不低于 3.0。

当前 LLM 回测是 stateful counterfactual replay：每个决策点都把模拟权益、余额、已实现/未实现盈亏、保证金、持仓方向、数量、入场价、标记价、杠杆和止盈止损反写到后续历史 prompt。模型的开仓和平仓动作经同一校验器进入模拟账户，成交规则与代码模式一致。

真实模型回放必须显式使用 `--provider openai --execute-llm`。`--max-provider-calls` 是实际 HTTP 尝试的硬上限，重试也占额度；相同 model、参数、system prompt 和注入后 user prompt 使用独立 SQLite 缓存，文件权限为 `0600`。中断后用相同参数和缓存重跑，会由缓存确定性重建账户而不重复付费。

本次真实 smoke test 使用 `.env` 中的 `deepseek-v4-flash`，3 次调用共消耗 135,075 token，其中 prompt 129,461、completion 5,614。有效率 66.7%，交易数为 0，不满足 98% 有效率和最少 30 笔交易门槛，因此按成本刹车规则停止扩容。

## 6. 运行命令

快速数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --max-requests 20
```

完整数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --output /tmp/nofx_audit.json
```

统一入口的样本外代码回测：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode code \
  --window out-of-sample \
  --batch-size 4 \
  --output /tmp/nofx_counterfactual_code_oos.json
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

真实模型预检，不发网络请求且不显示密钥：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode compare \
  --provider openai \
  --preflight
```

受控真实 LLM 与代码对照；脚本自动读取项目根目录 `.env`：

```bash
.venv/bin/python scripts/run_nofx_counterfactual.py \
  --mode compare \
  --provider openai \
  --window out-of-sample \
  --max-provider-calls 10 \
  --max-requests 50 \
  --cache /tmp/nofx_llm_counterfactual_cache.sqlite \
  --max-cache-mib 64 \
  --execute-llm \
  --output /tmp/nofx_counterfactual_compare.json
```

若预算耗尽，命令以状态码 3 结束并仍写出阶段报告。这是受控停止，不是回测崩溃。扩大调用前必须先审批上一批的有效率、开仓数和 token 消耗。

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

当前结论：研究与回测基础设施通过，策略上线门槛未通过。

## 8. 后续开发顺序

1. 增加独立交易所 15m K 线作为价格真值，量化 prompt K 线修订偏差。
2. 对代码信号做 walk-forward，不继续在当前 OOS 窗口反向调参。
3. 缩短 LLM 市场上下文或使用结构化特征摘要，把单次 prompt 从约 4.3 万 token 降到可控范围，再审批下一批真实回放。
4. 在独立验证窗积累至少 30-50 笔交易且通过所有 gate 后，才重新审批模拟盘。
5. 通过模拟盘后再设计 live signal，不复用 capture 代理请求线程执行回测或交易。
