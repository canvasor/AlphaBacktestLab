# 路线图

AlphaBacktestLab 按阶段演进。当前仓库先做 capture，因为真实提示词和行情快照是可靠回测与实盘行为的基础数据。

## 阶段 0：代理采集

状态：已实现。

职责：

- 接收 Vergex 和 nofx 的 OpenAI 兼容请求。
- 分别识别 `platform_name`、`agent_name` 和请求模型。
- 持久化原始请求、解析后的提示词、原始响应、响应类型、延迟和错误。
- `capture` 模式返回确定性的安全 `wait`/`watch`/`hold` 响应。
- 仅在 `debug` 模式转发到配置好的上游 LLM。
- 记录 health/models 等集成调试请求。
- 对公网只开放严格白名单路径，其他路径返回 `403`。

## 阶段 1：平台适配器

Vergex 适配：

- 平台 API Base 统一为 `/{platform}/{agent}/v1`。
- 路由中的 Agent 身份优先于 prompt/body/header 中的提示。
- 只接受 `/{platform}/{agent}/v1/chat/completions` 与 `/{platform}/{agent}/v1/models`，不再保留旧兼容路由。
- `capture` 期间继续返回安全 `watch` 或中文等待响应，使 Vergex 可以稳定运行。

nofx 适配：

- 支持 HTTP capture 接入。
- 从 nofx prompt 的 `=== SYMBOL Market Data ===` 段落提取币种。
- 按 nofx 期望返回 `<reasoning>` 与 `<decision>`，并保证 `<decision>` 内 JSON 可解析。
- 后续再读取 `~/nofx/nofx` 和 `~/nofx/strategies/*.json` 做本地策略导入。

## 阶段 2：共享数据模型

计划中的表或等价模型：

- `platforms`：平台注册信息、路由前缀、adapter 名、启用状态。
- `agents`：平台与 Agent 身份。
- `market_snapshots`：标准化后的币种、周期 K 线、指标、资金费率和元数据。
- `strategy_definitions`：策略归属、代码入口或 LLM prompt family、版本、启用状态。
- `strategy_parameters`：参数类型、默认值、边界、枚举值和网格值。
- `strategy_parameter_sets`：一次运行使用的具体参数快照。
- `backtest_runs`：运行元数据、数据窗口、引擎类型、commit hash 和状态。
- `backtest_grid_points`：网格搜索点和参数集合关联。
- `backtest_results`：指标、成交、权益曲线引用和错误状态。
- `llm_prompt_templates`：prompt 版本、响应 schema 和模型要求。
- `llm_backtest_runs`：prompt/model/config 回放元数据。
- `live_signal_requests`：实盘请求输入快照和选定策略参数。
- `live_signals`：归一化输出信号、原始 adapter 响应、校验状态和执行交接状态。

参数表应保存复现代码策略运行所需的全部值。网格搜索必须从持久化参数元数据展开，不能依赖脚本里的硬编码参数。

## 阶段 3：代码策略回测

状态：NOFX 只读回测、模拟账户、时间切分和部署门槛已实现；跨策略持久化参数模型仍待实现。

代码策略应通过配置声明参数，而不是隐式常量。回测任务应：

1. 加载策略定义和参数 schema。
2. 从网格值或命名 preset 生成参数集合。
3. 执行前持久化每一组参数。
4. 在固定行情窗口上运行策略。
5. 为每个网格点持久化指标和失败状态。
6. 按可配置目标指标排序参数集合。

这样类似 `run_backtest_grid --strategy kronos_breakout --window 10d` 的命令才能被 SQLite 查询和复现。

## 阶段 4：LLM 回放/回测

状态：NOFX stateful counterfactual replay 已实现；Vergex 回测和统一运行记录持久化仍待实现。

LLM 回测应使用已采集的平台 prompt，针对 prompt 模板和模型配置做回放。

Vergex 路径：

- 使用 `proxy_llm_requests` 作为源数据。
- 保留原始模型、Agent、prompt 文本、币种和时间戳。
- 在受控运行中替换 prompt 模板或模型配置。
- 按平台要求的 tool/function schema 校验响应。
- 持久化原始 LLM 输出、归一化信号、校验错误和 token/成本元数据。

nofx 路径：

- 从只读采集库分批重放 nofx 风格行情快照。
- 将独立模拟账户和持仓注入每个后续 prompt，并 fail closed 校验替换位置。
- 使用同一 15m 撮合、费用、滑点和风控引擎比较代码与 LLM 模式。
- 通过 HTTP 调用硬预算、`0600` SQLite 缓存和 token 统计控制真实模型成本。
- 后续再从 `~/nofx/strategies/*.json` 导入外部策略定义并持久化运行元数据。

## 阶段 5：实盘信号模式

`live` 模式不能像 `capture` 模式一样只返回固定安全响应。它应：

- 从回测结果中选择已知最优参数集合。
- 从平台 adapter 获取或接收当前行情数据。
- 按策略定义执行代码策略分析或 LLM 分析。
- 按平台信号 schema 校验输出。
- 只返回安全、schema 合规的交易信号。
- 持久化每次实盘输入、选定参数、输出信号和校验结果。

对于 Vergex 实盘，如果某个币种没有有效信号，应返回该币种的 `wait`/`watch` 状态，而不是无必要地调用 LLM。

## 阶段 6：运维

核心行为稳定后的运维工作：

- 用 migration 替代一次性 `CREATE TABLE IF NOT EXISTS` schema 改动。
- 增加采集 prompt 数据的保留和导出任务。
- 增加采集量、token 节省、策略质量的看板或报告。
- 增加代理的 systemd unit 或容器化部署。
- 增加公网 `https://api.example.com` 部署的密钥轮换说明。
