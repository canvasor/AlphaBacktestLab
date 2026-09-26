# Price quality v1：独立执行契约与代码对照

## 范围

2026-09-20 用户已授权实现独立规则并按 HugeIncrease、AI500 顺序运行同窗代码对照。新入口为：

```text
scripts/run_vergex_code_backtest.py --price-quality-policy price-quality-v1
```

默认仍为 `legacy`。CLI 仅允许在 AI500/HugeIncrease 的 post-freeze 研究窗口显式启用 v1；不开放持续前向或 LLM runner 的新规则调用。报告 `run.price_quality_policy` 与 `data.price_quality.version` 记录执行版本。冻结策略参数不变；这是在已见数据上比较执行规则，不是新的未见 OOS 验证。

## 规则

- 当前快照的 WARNING 不追溯使更早闭合 K 线失效。先按这些 K 线结算已有订单与保护，再取消该警告 symbol 仍未成交的 open_long/open_short/add_position 挂单。
- 取消记录带 request ID、order ID、symbol、动作名、原因、生效时间和规则版本；平仓、减仓与保护意图保留，仍受原有合法性与成交规则约束。
- 被标记的 symbol 持续禁止新开/加仓，直到后续成功解析的正常报价明确恢复。缺失 symbol 或解析失败不算恢复。取消的订单不会因恢复被自动重新创建。
- WARNING current_price 不再进入账户 mark。已完成、通过现有 OHLC 校验的 K 线仍可更新执行价格及保护，不将报价警告自动扩展为全部历史 OHLC 失效。
- 分别记录 `last_request_at`、`last_reliable_quote_at` 和 `last_execution_bar_close_at`。这里“可靠”指符合本契约解析/价格质量条件，不是已通过外部市场验证。
- v1 账户估值不会被迟到的旧完成 K 线倒退到更早的价格时间。新鲜度仍取可用正常报价/完成执行 K 线的时间；警告本身不能刷新该时间。
- 无可靠新价格而达到既有阈值时，仍使用原来的 `data_gap_exit`、最后可见价进行研究结算。它仍是不可验证退出，不能当作可靠实时成交。终止时 `end_of_data` 也不因此变成可验证。
- 非实时 `kline_close_fallback` 请求继续分类拒绝；本版本未将其纳入行情。策略信号输入及保护规则未重新调参。

实现位于 `alpha_backtest_lab/vergex/price_quality.py`，由 counterfactual 有限回放引擎接入。v1 要求账户共享执行周期，避免对多个不同执行周期混记价格时间。质量状态当前只用于有限回放；不提供持久化前向质量 checkpoint，也不修改已有 forward runner。

## 验证

旧规则的七项时序行为测试保留。v1 新测试涵盖警告后挂单取消、先前成交不可回改、平仓/减仓/止损保留、加仓拦截、恢复/缺失区别、降级 mark 不刷新账户新鲜度、迟到 K 线不回退价格时间，以及跨执行契约比较保护。

普通 `scripts/compare_vergex_reports.py` 会拒绝旧 LLM 与新代码规则混合比较。专用 `scripts/compare_vergex_price_quality.py` 要求相同窗口、冻结策略、账户配置、数据库元数据、时间线、白名单和请求/决策数，只输出研究诊断，不选择部署候选。缺少历史执行版本的旧报告按 legacy 解释。

## 代码对照任务

旧基线目录：`reports/vergex/post-freeze-20260914/`。新目录：`reports/vergex/price-quality-v1-20260920/`。旧报告不覆盖。

| Agent | 窗口 UTC，右端排他 | 新任务名 | 新报告 |
|---|---|---|---|
| HugeIncrease | 2026-08-28 00:00:00 至 2026-09-13 00:00:00 | `hugeincrease-quality-v1-20260920` | `hugeincrease-code.json` |
| AI500 | 2026-08-21 14:10:04 至 2026-09-13 00:00:00 | `ai500-quality-v1-20260920` | `ai500-code.json` |

任务使用 research controller、nice=10、只读请求体 batch=4，顺序执行。完整命令与 PID 见 `logs/vergex_research_jobs/vergex_research_<任务名>.json`，进度见同前缀 `.log`。

```bash
.venv/bin/python scripts/run_vergex_research_job.py status --name hugeincrease-quality-v1-20260920
.venv/bin/python scripts/run_vergex_research_job.py status --name ai500-quality-v1-20260920
```

新报告全部完成后：

```bash
.venv/bin/python scripts/compare_vergex_price_quality.py \
  --output reports/vergex/price-quality-v1-20260920/comparison.json
```

工具拒绝覆盖已有比较。源报告 SHA 会保存，入场差异按 symbol/side/entry_at 聚合交易 leg；该差异不是独立因果归因，后续持仓路径也可能变化。

任务最新状态及结果在本文后续更新和 `docs/session-handoff.md` 中记录。本轮不启动任何 LLM 对照。


## 最终结果（2026-09-21 确认）

两项任务均正常完成，控制器显示 not-running，最终报告及 `comparison.json` 已生成。HugeIncrease 历史 PID 2694660，AI500 历史 PID 2695523；不要据旧 PID 重启或停止其他进程。

| 指标 | HugeIncrease legacy | HugeIncrease v1 | AI500 legacy | AI500 v1 |
|---|---:|---:|---:|---:|
| 交易数 | 146 | 143 | 7 | 7 |
| 收益 | -0.0235% | -0.4415% | -1.0115% | -1.0115% |
| 最大回撤 | 7.0892% | 7.1855% | 1.3815% | 1.2394% |
| 双倍成本收益 | -6.0209% | -6.4036% | -1.1103% | -1.1103% |
| 数据断档退出 | 71 | 68 | 0 | 0 |

HugeIncrease 忽略 514 次降级 mark 观察，取消 9 个尚未成交开仓单；净少 3 笔交易，按 symbol/side/entry_at 计移除 5 笔入场、新增 2 笔入场。后续状态依赖使其不等于简单删除 9 笔成交。断档退出仍为 68/143（47.55%），解析率仍为 96.43%，未过门槛。

AI500 忽略 464 次降级 mark 观察，没有触发旧开仓挂单取消；与 legacy 的完整 trades 列表逐项相同。收益及交易不变，回撤降低反映估值路径变化，不能视为策略盈利改善。

新旧相同窗口、冻结参数、账户配置、数据库元数据、白名单和请求时间线/决策数检查均通过。新窗口源读取完整，未见未知版本。HugeIncrease 全量解析错误分类为 invalid_ohlc_bounds 168、invalid_market_value 74、stale_price_fallback 38、missing_symbols 34、missing_forming_period 2，总计 316；不再只靠前 50 个样本猜分布。

验证：159 项全量 Vergex 测试通过；随后增加两个比较契约测试，8 项 price-quality 专项测试全部通过；git diff --check 通过。此处明确区分测试运行批次，不声称增加两项后重跑了整个测试集。

结论：v1 修正了降级价格的执行边界，但没有让候选通过研究门槛。HugeIncrease 仍依赖大量不可验证退出；AI500 代码样本少且亏损。没有启动 LLM 对照、持续模拟盘或部署。旧规则仍是默认，补丁与文档尚未提交。

下一步建议先审阅 v1 契约及对照证据，优先解决 HugeIncrease 行情连续性/无效 OHLC 的来源。现有结果不足以支持直接扩大 LLM 调用；任何后续 LLM 对照需显式预算和独立缓存，不能与 legacy 结果误称同一执行契约。
