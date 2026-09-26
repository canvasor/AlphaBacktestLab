# 文档索引

当前状态以 [session-handoff.md](session-handoff.md) 为准。本文是导航，历史计划不代表待执行指令。

## 当前结论与入口

- [跨 session 接手](session-handoff.md)：背景、约束、阶段状态、任务/报告路径、测试记录。
- [脚本说明](../scripts/README.md)：本轮涉及的脚本、输入输出、副作用、后台控制器及复现入口。
- [严格清洗结果与停止决定](vergex-clean-continuity-20260926.md)：两 Agent 最长区间、筛选规则及局限。用户认为样本过短、方案研究意义不足，已停止继续清洗/回测；原库保留。

当前结论：有限回放及 v1 开发完成，但策略未过门槛；AI500 代码/LLM 收益均负，HugeIncrease 仍有大量不可验证断档退出。严格清洗未解决币种覆盖问题，不作为新的默认研究数据。没有部署方案，也没有正在推进的新回测任务。

## Vergex 证据链

| 文档 | 内容与用途 |
|---|---|
| [焦点候选](vergex-focus-candidates.md) | AI500/HugeIncrease 选择背景、历史冻结依据；部分旧状态以交接文档覆盖 |
| [报告归因](vergex-postfreeze-review-20260920.md) | 新数据损益、成本、退出类型分组及代码审阅 |
| [错误诊断](vergex-diagnostics-20260920.md) | 源请求/缓存样本、解析分类与门禁修复 |
| [WARNING 时序](vergex-warning-timing-20260920.md) | 挂单、历史成交、持仓保护与报价时间语义 |
| [price-quality-v1](vergex-price-quality-v1.md) | 独立执行契约、实现、测试、旧新对照结果 |
| [HugeIncrease 连续性](vergex-hugeincrease-continuity-20260926.md) | OHLC 源异常、断档退出与冲突统计；细项独立复现限制见交接文档 |
| [清洗与最长连续段](vergex-clean-continuity-20260926.md) | 全量请求审计、派生库、校验和严格筛选方案停止决定 |

## 运行手册与历史设计

- [Vergex LLM 手册](vergex-llm-runbook.md)：预检、预算、模型、缓存、后台运行。
- [AI500/Nexus 开发计划](vergex-ai500-nexus-backtest-development-plan.md)：历史设计和回测基础。
- [其他 Agent 开发指南](vergex-additional-agents-development-guide.md)：历史扩展范围，当前不自动恢复研究。
- [NOFX 回测指南](nofx-strategy-backtest-development-guide.md)。
- [平台接入](platform-integrations.md)、[开发计划](development-plan.md)、[路线图](roadmap.md)。
- [早期交接](../handoff-2026-09-14.md)：仅历史参考。

## 历史采集与 prompt 材料

- [代理抽取计划](superpowers/plans/2026-05-23-alpha-backtest-lab-proxy-extraction.md)。
- [采集暂存/FTS 锁设计](superpowers/specs/2026-08-16-capture-spool-fts-lock-design.md) 与 [实施计划](superpowers/plans/2026-08-16-capture-spool-fts-lock.md)。
- NOFX prompt 提取：[proxy](extracted_prompt_logic/nofx_proxy_strategy.md)、[proxyv2](extracted_prompt_logic/nofx_proxyv2_strategy.md)、[stocks](extracted_prompt_logic/nofx_stocks_strategy.md)。

## 文件保留与维护

代码、配置、测试及 Markdown 通过 Git 留存。数据库、缓存、日志、JSON 回测报告多为本地忽略文件；文档记录路径不等于数据已随提交或远端备份。切换同一工作目录可读取；迁移机器需另行备份这些产物。

新增研究文档在此登记；实际任务/决定更新交接文档。旧阶段记录保留日期，避免将已完成或已放弃的计划当成当前待办。
