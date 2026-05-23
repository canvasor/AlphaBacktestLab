# 开发计划：LLM 代理拆分

日期：2026-05-23

## 目标

把 LLM 代理从 `VergexStrategyAnalysis` 拆到当前独立仓库，让原仓库继续专注策略分析和回测报告。新仓库负责平台 LLM 请求采集、回放数据归一化、未来代码/LLM 回测，以及实盘信号服务。

## 本轮范围

1. 将代理包迁移到 `alpha_backtest_lab/proxy`。
2. 将启动脚本命名为 `scripts/run_proxy.py` 和 `scripts/run_proxy_job.py`。
3. 更新 imports 和测试，使其使用 `alpha_backtest_lab.proxy`。
4. 支持平台/Agent 路由：
   - `/vergex/nexus/v1/chat/completions`
   - `/nofx/kronos/v1/chat/completions`
   - `/{platform}/{agent}/v1/models`
   - 根路径 `/healthz` 用于服务监控
5. 平台名、Agent 名、模型名分别存储。
6. 主环境变量迁移为 `ALPHA_PROXY_*`，同时保留 `VERGEX_PROXY_*` fallback 兼容。
7. 保留 `debug` 模式，通过 `LLM_API_KEY`、`LLM_API_BASE`、`LLM_MODEL` 透传到上游模型。
8. 保持 `capture` 模式确定性、安全、无上游 token 消耗。
9. 增加 Vergex 与 nofx 的 capture 响应兼容：Vergex 返回安全 `watch`/中文等待，nofx 返回 XML 包裹的 JSON 决策。
10. 增加 capture 响应延迟配置，默认 15-30 秒。
11. 更新当前操作文档和后续路线图。
12. 从 `VergexStrategyAnalysis` 清理已迁移的代理代码和文档。

## 验收标准

- `python3 -m unittest discover -s tests -v` 通过。
- `scripts/run_proxy.py --help` 可以通过路径直接运行。
- `/{platform}/{agent}/v1/chat/completions` 写入规范化的 `platform_name` 和 `agent_name`。
- `/{platform}/{agent}/v1/models` 是唯一平台侧 models 路径。
- `/healthz` 返回固定健康检查响应，并按配置鉴权和审计。
- 非白名单路径返回 `403`，且 `403` 不落库。
- 可通过 `ALPHA_PROXY_API_KEY` 强制鉴权。
- `capture` 模式不请求上游 LLM。
- Vergex 和 nofx capture 响应符合各自平台消费格式。
- 原仓库不再维护 LLM 代理源码、测试和文档。

## 延后工作

以下工作延后，先让代理稳定采集真实数据：

- 代码策略参数网格的 schema migration。
- nofx 策略 JSON 导入。
- 回测编排。
- LLM 回放/回测任务。
- 实盘交易信号生成。
- 当前后台脚本之外的生产部署自动化。
