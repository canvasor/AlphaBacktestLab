# 计划：AlphaBacktestLab 代理拆分

## 目标

将 LLM 代理从 `VergexStrategyAnalysis` 迁移到 `AlphaBacktestLab`，显式区分平台和 Agent 身份，并记录后续 nofx 集成、回测和实盘信号模式的演进方向。

## 任务

- [x] 在 `alpha_backtest_lab/proxy` 下创建独立 Python 包结构。
- [x] 迁移 proxy server、parser、response、store、config 和 upstream 模块。
- [x] 将脚本从 `run_llm_proxy*` 重命名为 `run_proxy*`。
- [x] 增加 Vergex 和 nofx 的平台感知路由。
- [x] 将平台名、Agent 名和模型名分开存储。
- [x] 保持 `capture` 模式确定性响应，并保留 `debug` 模式上游透传能力。
- [x] 为 parser、server、store、responses、upstream 和 scripts 增加测试。
- [x] 编写 README、平台集成说明和路线图。
- [ ] 从 `VergexStrategyAnalysis` 清理已迁移的代理代码和文档。
- [ ] 在两个仓库中执行最终验证。
- [ ] 提交两个仓库的收尾改动。

## 说明

该计划故意不在本轮实现回测和实盘交易引擎。代理需要先采集足够的平台真实数据，后续引擎再基于已保存的 prompt 和行情快照构建。
