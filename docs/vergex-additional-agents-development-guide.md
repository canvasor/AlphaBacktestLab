# Vergex 新增代理开发与回测记录

> 阶段状态（2026-08-28）：新增代理的首轮开发已经结束。当前研究已收敛到
> `ai500` LLM 与 `hugeincrease` 代码策略，`Nexus`、`highoi`、`static` 暂停。
> 最新选择、质量风险和复现命令以 `docs/vergex-focus-candidates.md` 为准。

## 范围与顺序

本阶段按 `hugeincrease`、`highoi`、`static` 的顺序逐项开发。每个代理独立完成数据审计、版本和切分冻结、代码策略 walk-forward、LLM 分阶段回测、同窗口比较及独立提交后，才进入下一项。现有 `ai500` 和 `Nexus` 的 profile、策略与冻结报告不得被新增代理的默认分支覆盖。

数据库是实时节点复制到开发节点的只读快照。当前覆盖约 74 个 UTC 日，截止 2026-08-04。没有新数据不构成开发阻塞，但所有结果必须标记为快照研究结果。SQLite 读取继续使用只读/query-only、索引范围和 keyset 小批次，不把全库载入内存。

## HugeIncrease 完成状态

HugeIncrease 已完成首轮开发，代码入口与 LLM 入口均使用显式代理分支，不回退到 AI500 或 Nexus。主要提交如下：

- `b330f62`：独立 HugeIncrease regime 代码策略、profile、walk-forward 候选与 LLM v1 prompt。
- `3a2fcd6`：零成交量历史的有界处理。
- `41d5d4e`：HugeIncrease LLM 回测与分阶段入口。
- `7e8da70`：LLM 开发窗口严格截止 `development_end`，不读取 embargo/OOS。
- `d22a550`：动态 symbol enum，约束模型只选择当期合法候选/持仓符号。
- `8a4a1ad`：有持仓或挂单时从工具 schema 移除开仓动作。
- `04cad99`：冻结代码策略的严格开发集同窗口模式。

当前完整测试为 244 项通过。

### 数据与冻结边界

- 版本 manifest SHA-256：`4c5bdca25517a1954bad052d2a763893a786fb3c4053e20c59ecc1dc84aa527d`。
- split manifest SHA-256：`8c3a08e850dbf8af1b3fca62a026cd6bb04372d909238c1906981dcdfd060be5`。
- 开发期：2026-05-23 10:11:21 UTC 至 2026-07-26 19:06:08 UTC。
- embargo：20 小时。
- 冻结 OOS：2026-07-27 15:06:08 UTC 至 2026-08-04 15:06:08 UTC。

冻结 OOS 共看到 534 条目标版本请求，498 条成功解析，解析率 93.26%。36 条错误主要是捕获 prompt 中零价格或 OHLC 边界错误，不能用外部行情回填或静默修正，因此 prompt 数据 gate 失败。

### 代码策略 walk-forward

四个训练折均选择 `sensitive` 配置。四折验证合计 131 笔，复合收益 18.41%，PF 3.39，四折全正；双倍成本合计仍为正并通过验证 gate。冻结 OOS 基线为 18 笔、收益 1.50%、PF 3.45、最大回撤 0.28%，双倍成本收益 1.38%。由于 OOS 不足 30 笔且 prompt 解析率未达 98%，策略 gate 与部署 gate 均失败。

OOS 消融显示 `without_range` 与完整策略结果一致，而 `without_trend` 收益 -0.32%、PF 0.86。当前收益主要来自趋势分支；range 分支尚无独立增益证据。

### LLM 协议与分阶段结果

实际 provider 为 Ollama Cloud，模型身份 gate 固定为 `deepseek-v4-flash:cloud`，thinking 关闭。首次 10 次调用因模型引用过期挂单符号和拼错 symbol，只有 8/10 有效。动态 symbol enum 协议修复后重新运行为 10/10 有效，无错误、无截断；累计 40 次为 40/40 有效，完成 2 笔交易，收益 0.69%、PF 2.95。

扩展开发期回测运行 800 个 provider-eligible 决策：793 个有效响应，有效率 99.125%；平均实际 prompt 3,714.50 token，最大估算 5,864 token；19 笔交易，收益 0.48%、PF 1.135、最大回撤 1.99%，双倍成本收益 -0.51%。7 个无效响应包括 2 次多开仓、4 次 hold 参数越界和 1 次 JSON 错误。41 次订单拒绝中，26 次为候选在下一根撮合前消失，15 次为执行时风险预算不足。

### 同窗口选择

800 决策代码与 LLM 使用相同起止时间、版本 allowlist、账户成本和最大驻留 K 线。代码完成 30 笔，收益 2.10%、PF 2.32、最大回撤 1.42%，双倍成本仍为 +1.74%；LLM 只有 19 笔且双倍成本为负。因此 HugeIncrease 当前选择代码模式作为研究候选，LLM 不继续扩量，且不启动持续模拟账户。

机器可读比较文件为 `reports/vergex/hugeincrease-code-llm-comparison-development-800.json`。原始报告位于 `reports/vergex/`，报告目录按仓库规则不纳入 Git。

## 已归档的后续顺序

以下内容是当时的执行顺序，不再是当前待办：HighOI 从独立数据审计开始，不复用 HugeIncrease 的默认策略。先冻结 HighOI 的 system prompt 版本和 74 日 split，再从其 prompt 可见字段定义策略；如果 prompt 只表达“高 OI 候选池”而没有数值 OI/变化率，则候选存在只能作为上游筛选，不得伪造数值信号。完成代码 walk-forward 后，LLM 仍按 10、累计 40、扩大开发样本三阶段执行，并与代码使用相同窗口比较。

HighOI 完成并独立提交后才进入 Static。该顺序已执行完毕，两者现均暂停。任何代理的 prompt 数据 gate、交易数、收益、PF、双倍成本或最大回撤未通过时，只保留研究结果，不启动前向模拟账户。
