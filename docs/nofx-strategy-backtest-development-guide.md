# NOFX 策略开发与回测指导书

日期：2026-08-06

## 1. 结论与状态

本轮已经完成 NOFX 数据审计、代码策略回测闭环和 LLM 回放闭环。系统可以运行，但当前代码策略没有通过样本外上线门槛，不能直接用于实盘。

关键结论：

- 数据库大小为 23,151,210,496 bytes，审计时磁盘仅剩约 8.3 GiB。
- 全库有 91,061 条 LLM 请求；NOFX 只有 `Nofx/Kronos` 6,293 条。
- NOFX 覆盖 2026-05-23 10:21:44 UTC 至 2026-07-17 13:01:24 UTC，约 55 天，不是完整自然月的 2 个月。
- 6,293 条 NOFX prompt 全部解析成功，共重建 43,227 根唯一 K 线，币种为 BSB、HYPE、LAB、SUI、ZEC。
- 已捕获响应全部是 capture 安全响应，只包含 `wait`/`hold`，可以验证协议，不能证明 LLM 策略收益。
- 样本内选择的代码策略全样本收益为 +2.31%，但样本外收益为 -1.96%，因此判定为未通过。

## 2. 数据源约束

### 2.1 只读策略

源库必须始终以 SQLite `mode=ro` 和 `PRAGMA query_only=ON` 打开。不得为回测修改、VACUUM 或迁移这份 23GB 采集库。

读取流程：

1. 使用 `idx_proxy_llm_agent_time` 只扫描 `Nofx/Kronos` 的 ID 和时间元数据。
2. 每批最多读取 16 条大 prompt，可配置范围为 1-128。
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

最终结果：

| 窗口 | 收益 | 最大回撤 | 交易数 | 胜率 | Profit Factor |
| --- | ---: | ---: | ---: | ---: | ---: |
| 样本内，至 2026-06-30 22:15 UTC | +4.36% | 3.24% | 39 | 33.33% | 1.353 |
| 样本外 | -1.96% | 2.31% | 17 | 17.65% | 0.594 |
| 全样本 | +2.31% | 3.54% | 56 | 28.57% | 1.133 |

样本外 Profit Factor 小于 1，策略不得进入 live 阶段。下一轮应优先改进信号定义或增加独立市场数据，而不是继续扩大当前小样本参数网格。

## 5. LLM 回放规范

LLM 输出必须包含 `<decision>`，内部必须是 JSON 数组。校验器强制：

- action 只能是 `open_long`、`open_short`、`close_long`、`close_short`、`hold`、`wait`。
- symbol 必须属于该请求的候选集。
- 一次最多一个开仓动作。
- 开仓必须提供数值型 leverage、position size、stop loss、take profit、confidence 和 risk。
- confidence 不低于 84，leverage 不高于 2，仓位不高于捕获账户权益的 50%。
- 止损和止盈方向正确，收益风险比不低于 3.0。

当前 LLM 回测是 stateless signal replay：用模型开仓信号和止损/止盈进入同一执行引擎，退出使用止损、止盈或时间退出。它尚未把模拟持仓反写进后续历史 prompt，因此不能把它宣称为完整的 counterfactual agent 回测。

真实模型回放必须显式使用 `--provider openai`，单次最多 200 请求，并使用独立小型 SQLite 缓存。不得自动对 6,293 条 prompt 发起付费请求。

## 6. 运行命令

快速数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --max-requests 20
```

完整数据审计：

```bash
.venv/bin/python scripts/audit_nofx_data.py --output /tmp/nofx_audit.json
```

默认机械策略：

```bash
.venv/bin/python scripts/run_nofx_code_backtest.py --output /tmp/nofx_code_default.json
```

固定候选策略：

```bash
.venv/bin/python scripts/run_nofx_code_backtest.py \
  --minimum-supporting-signals 3 \
  --volume-ratio 1.5 \
  --atr-stop-multiple 0.8 \
  --reward-risk 3.2 \
  --max-trades-per-day 1 \
  --output /tmp/nofx_code_candidate.json
```

零成本回放 capture 响应：

```bash
.venv/bin/python scripts/run_nofx_llm_backtest.py \
  --provider captured \
  --max-requests 200 \
  --output /tmp/nofx_llm_captured.json
```

受控真实模型回放：

```bash
export LLM_API_BASE='https://provider.example/v1'
export LLM_API_KEY='replace-me'
export LLM_MODEL='model-name'
.venv/bin/python scripts/run_nofx_llm_backtest.py \
  --provider openai \
  --max-requests 20 \
  --cache nofx_llm_replay_cache.sqlite \
  --output /tmp/nofx_llm_model.json
```

完整测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## 7. 上线门槛

代码策略或 LLM 策略进入模拟盘前必须同时满足：

- 数据解析错误为 0。
- 样本外至少 30 笔交易；当前候选只有 17 笔，不满足。
- 样本外 Profit Factor 大于 1.1。
- 样本外最大回撤低于预设风险预算。
- 手续费和滑点压力测试后仍为正收益。
- 相邻时间切分或 walk-forward 结果方向一致。
- LLM 路径完成 counterfactual 持仓注入，并记录模型、prompt 版本、token 和原始输出。

当前结论：研究与回测基础设施通过，策略上线门槛未通过。

## 8. 后续开发顺序

1. 增加独立交易所 15m K 线作为价格真值，量化 prompt K 线修订偏差。
2. 增加 walk-forward 和手续费/滑点敏感性报告，不继续盲目扩网格。
3. 为 LLM replay 注入模拟账户、持仓和未实现盈亏，形成 stateful counterfactual prompt。
4. 在独立验证窗积累至少 30-50 笔交易后重新审批模拟盘。
5. 通过模拟盘后再设计 live signal，不复用 capture 代理请求线程执行回测或交易。
