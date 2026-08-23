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

## 2026-08-23 Static 阶段结论

本阶段已完成 Static/Kronos 的数据适配、独立代码策略、walk-forward、LLM
压缩输入和分阶段反事实验证。Static 与 AI500、Nexus、HugeIncrease、HighOI
保持独立 profile、策略配置、prompt 分支和运行入口。

### 已冻结实现

- `7d2b6cb`：Static prompt 数据适配和版本 manifest 支持。
- `7c6bfa9`：固定币种区间反转代码策略及 walk-forward 接线。
- `fb46a2e`：Static LLM 区间摘要、白名单和确定性区间风控。
- `1a9e2d3`：Static LLM 每个决策只允许一个 tool call。
- 完整测试：253 项通过。

### 数据与代码策略

- 数据范围：2026-05-23 至 2026-08-04；仅读 SQLite、keyset 分批，单序列最多
  保留 512 根 K 线。
- 冻结 OOS 数据 gate：382/383 条有效，parse ratio 99.74%，通过。
- 四折验证 baseline：22 笔，复合收益 -0.84%，PF 0.80，正收益折 2/4。
- 冻结 OOS 最终配置 `selective`：0 笔成交，策略 gate 未通过。
- 不允许根据已查看的 OOS ablation 回头调参；Static 代码策略保持研究模式。
- 报告：`reports/vergex/static-walkforward.json`。

### LLM 分阶段验证

- 模型固定为 `deepseek-v4-flash:cloud`，thinking 关闭，策略版本为
  `vergex-llm-strategy-v1`。
- prompt 使用 12/24/48 根 1h 区间的结构化摘要，不嵌入完整历史；固定币种为
  ETH、BNB、SOL、HYPE、ZEC 的 USDT/USDC 交易对。
- Stage 1 最终结果：10/10 valid，10/10 `finish_reason=stop`，无错误；推荐的
  输出长尾上限为 4096。
- Stage 2 累计结果：40/40 valid，10 次 cache hit、30 次新调用；实际 prompt
  平均约 6,140 tokens，40 次全部为 `watch`，开仓 0、成交 0。
- Stage 2 行为 gate 未通过，停止 50、800 和全量 LLM 回测，不读取 frozen OOS。
- 报告：`reports/vergex/static-llm-stage1-single-4096.json` 和
  `reports/vergex/static-llm-stage2-40.json`。

### 后续 gate

Static 当前没有可部署候选。只有在开发区间提出并冻结新的、非 OOS 驱动的策略
假设后，才允许重新从 10 次 schema 验证开始；在产生实际成交前不得启动全量 LLM
回测或持续模拟盘。
