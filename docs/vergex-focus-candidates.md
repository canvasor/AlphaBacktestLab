# Vergex 两候选收敛与深度审计

当前接手入口：[session-handoff.md](session-handoff.md)。2026-09-20 已复核本轮最终报告；后面的历史章节仅供追溯，不作为当前启动持续前向任务的指令。

## 2026-09-14 有限回放更新

数据库中的 AI500/HugeIncrease 数据已截至 2026-09-12。此前等待新数据的持续前向状态已过时；本轮仅执行有限研究回放。

- HugeIncrease 窗口 `[2026-08-28T00:00:00Z, 2026-09-13T00:00:00Z)`；采用本文件 8 月 28 日研究冻结日期作为保守起点。
- AI500 窗口 `[2026-08-21T14:10:04Z, 2026-09-13T00:00:00Z)`；沿用既有前向契约起点。
- 新白名单与冻结报告 SHA 见 `configs/vergex/post-freeze-20260914.json`。8 月 28 日 system prompt 差异仅为中文输出要求扩展。价格降级 WARNING 保留为元数据并禁止新开/加仓；不放宽 OHLC 校验。
- AI500 仍固定 `deepseek-v4-flash:cloud`、冻结 LLM strategy v2 / tools v2、15000 输入估计 token 上限、2048 输出 token、thinking disabled。
- 入口参数：`--post-freeze-start`、`--post-freeze-end`、`--post-freeze-manifest`；必须新输出路径，所有结果强制研究模式。
- 数据库校验只证明旧 OOS 数量及首尾 ID 一致，不能据此宣称全量内容 append-only 一致。
- 结果独立保存至 `reports/vergex/post-freeze-20260914/`，历史报告及冻结参数未覆盖。

HugeIncrease 已完成：8861 请求、8545 解析成功（96.43%）、146 笔交易，收益 -0.0235%、PF 0.9987、最大回撤 7.0892%、双倍成本收益 -6.0209%。71/146 笔（48.63%）为数据断档退出，仍高于 10% 诊断阈值，继续 blocked。错误样本为候选缺失、无效市场值和 OHLC 边界错误。

AI500 代码已完成：4114 请求、4088 成功解析（99.37%），7 笔交易，收益 -1.0115%，最大回撤 1.3815%，无数据断档退出。

AI500 LLM 已正常完成（2026-09-15 确认，2026-09-20 复核 not-running）。77 笔交易，收益 -6.8829%，PF 0.6516，最大回撤 9.2414%，双倍成本收益 -9.9801%；6 笔数据断档退出。1629 次调用，1599 个有效响应，有效率 98.16%。`ai500-llm.json` 和 `ai500-comparison.json` 均已生成，同窗时间线和冻结契约比较通过，但收益等门槛失败，继续研究模式，无可部署候选。

历史任务名 `ai500-llm-postfreeze-20260914`，历史 PID 2649404。日志为 `logs/vergex_llm_jobs/vergex_llm_ai500-llm-postfreeze-20260914.log`。不要因旧交接中的“运行中”描述重新启动任务。

## 历史范围（以下状态截至 2026-08-28）

截至 2026-08-28，后续研究只保留两个代理，并严格区分执行模式：

1. `ai500`：只研究冻结的 LLM v2 候选，模型固定为
   `deepseek-v4-flash:cloud`，由独立代码/LLM 前向影子账户收集新样本。
2. `hugeincrease`：只保留代码策略候选；LLM 扩量暂停，不再消耗额度。

`Nexus`、`highoi`、`static` 暂停。暂停只表示不继续调参、不发起 LLM 调用、不启动新回测；
其代码、测试和历史报告继续保留，不能删除或改写。

机器可读审计报告为 `reports/vergex/focus-candidates.json`。它只读取既有 JSON 报告，不访问
SQLite，不改变历史回测 gate，也不允许任何候选自动部署。

## 排名与证据

### 1. AI500 / LLM

开发窗口共有 118 笔交易，收益 12.11%，PF 1.43，最大回撤 5.35%，双倍成本收益
7.42%；2385/2419 个响应有效，有效率 98.59%。数据断档退出 8 笔，占 6.78%，通过新增的
10% 连续性诊断阈值。

总收益并不稳定：按成交时间等量切成四段，净 PnL 分别为 864.84、441.33、255.25、
-350.19，最后一段 PF 仅 0.62。`LABUSDT` 的净 PnL 为 1190.89，相当于全部净 PnL 的
98.32%。因此开发期指标只证明存在潜力，不足以证明跨时间和跨 symbol 稳健。

AI500 前向任务继续保留，但当前数据库截止 2026-08-04，而冻结前向起点为
2026-08-21 14:10:04 UTC，所以请求数仍为 0。后台进程只是等待新快照，没有调用 LLM、没有
产生交易。前向证据必须证明最新时段重新盈利，并将最大单一盈利 symbol 对总净利润的贡献降到
50% 以下；这些是研究诊断，不是对旧报告的追溯修改。

### 2. HugeIncrease / 代码

原报告的四折验证为 131 笔、复合收益 18.41%、PF 3.39、四折全正；冻结 OOS 为 18 笔、
收益 1.50%、PF 3.45。LLM 同窗口收益和双倍成本结果均弱于代码，因此继续暂停 LLM。

进一步审计发现，四折验证中 109 笔为 `data_gap_exit`、1 笔为 `end_of_data`，不可验证退出
合计 110/131，占 83.97%。各折仅按 `data_gap_exit` 计算的下限分别为 78.79%、71.43%、
66.67%、96.36%；冻结 OOS 的 18/18 笔全部为数据断档退出。当前回测是在最后一次可见价格上
强制平仓，缺失区间内是否先触发止损或止盈不可知，所以高 PF 不能作为可部署证据。

HugeIncrease 仍排第二，因为趋势信号在所有时间折均有正向表现，但状态降为
`blocked_by_unverifiable_exits`。只有新的 post-freeze 数据把不可验证退出占比降到 10% 以下，
才允许重新评估；在此之前不启动持续账户。

## 复现与状态

重新生成旁路审计：

```bash
.venv/bin/python scripts/audit_vergex_focus_candidates.py \
  --ai500-development reports/vergex/ai500-llm-v2-development.json \
  --ai500-forward reports/vergex/forward/ai500-v2-report.json \
  --hugeincrease-walkforward reports/vergex/hugeincrease-walkforward.json \
  --output reports/vergex/focus-candidates.json
```

检查 logout-safe AI500 前向任务：

```bash
.venv/bin/python scripts/run_vergex_forward_job.py status --name ai500-v2-forward
jq '{data, gates, selection}' reports/vergex/forward/ai500-v2-report.json
```

新快照到达后，先验证数据库仍是旧快照的 append-only 扩展，再观察 AI500 的 `requests_seen`、
报告时间和缓存是否推进。HugeIncrease 只运行冻结代码配置的 post-freeze 验证，不重新选择参数；
任何预计超过 10 分钟的验证必须由仓库后台任务控制器启动，并公开 job name、PID、日志和报告路径。
