# Vergex AI500 / Nexus 回测开发指导书

> 状态：已批准并实施；当前结论为研究模式，禁止持续模拟盘
>
> 编制日期：2026-08-16；实施记录更新：2026-08-18
>
> 实施约束：代码和小批 LLM 已完成；行情采用 `captured_prompt_only`，缺失数据不回填；外部行情仅作可选诊断，任何新增付费预算或部署动作仍需单独 gate。

## 1. 目标与结论

本项目将在不破坏现有 NOFX 回测基线的前提下，为 Vergex 平台的 `ai500` 和 `Nexus` 两个代理建立可复现的代码策略与 LLM 反事实回测能力，并在统一成本、滑点、延迟和样本外口径下进行比较。

核心结论如下：

1. Vergex 与 NOFX 可以复用请求流读取、K 线时间线、成本模型、缓存、报告和准入门槛等基础设施。
2. Vergex 不能直接套用 NOFX 的 prompt 解析、单持仓账户和动作协议。它具有动态候选币池、多持仓/订单工具、不同决策周期及独立的账户段落，必须建立平台适配层。
3. `ai500` 和 `Nexus` 也不能混为一个策略。二者应共享执行框架，但分别冻结 prompt 版本、特征、决策周期、策略规则和风险上限。
4. 历史 capture 中的 `watch` 或普通文本响应只是代理捕获模式的安全响应，不是历史策略标签，不能据此计算策略收益。策略收益必须来自代码策略重放或真实 LLM 反事实调用。
5. 首版优先完成代码策略和 walk-forward；LLM 只在数据、时间线和账户会计通过门槛后，按 10 次和 30-50 次两阶段小批量验证，禁止直接全量调用。

### 1.1 当前实施结果

- 数据范围已冻结到 2026-05-23 至 2026-08-04；数据库全程使用只读 URI、keyset 和正文 batch 4。
- AI500 walk-forward 验证收益 `-3.00%`、PF `0.438`；冻结 OOS 仅 1 笔，收益 `+0.018%`，统计无效。
- Nexus walk-forward 验证收益 `-4.19%`、PF `0.878`；冻结 OOS 101 笔，收益 `-1.62%`、PF `0.855`，双倍成本 `-3.96%`。
- 两个代码策略都未通过收益与稳定性 gate；AI500 外部诊断通过，Nexus 因聚合源口径和部分币种观察样本不足仅作差异记录，不影响 prompt 原生回测。
- Ollama preflight 明确锁定 `deepseek-v4-flash:cloud`，未使用 Claude；thinking 关闭。
- AI500 LLM stage1 最终缓存重放为 10/10 有效；stage2 为 38/40 有效、4 个开仓动作，因 2 次长度截断停在研究模式。
- Nexus LLM stage1 为 10/10 有效；stage2 在 30 次 HTTP 尝试预算内得到 38/40 响应，其中 36 有效，包含一次多开仓违规、一次网络超时和两次预算硬停止。
- 小批结果均不具备 30-50 笔已平仓交易，不能据此择优或启动持续模拟盘。探索报告位于本地 `reports/`，不纳入 Git。

## 2. 范围与非目标

### 2.1 本期范围

- 对 `Vergex/ai500` 和 `Vergex/Nexus` 请求进行资源受控的只读读取、协议识别和结构化解析。
- 构建无未来数据的首见 K 线时间线，并明确已闭合 K 线与当前形成中 K 线。
- 建立支持 Vergex 工具协议的多持仓模拟账户。
- 实现两个独立的代码策略：AI500 反转策略、Nexus 趋势配置策略。
- 建立滚动 walk-forward、成本/滑点/延迟压力测试及可选外部行情差异诊断。
- 建立工具调用型 LLM 反事实回测、缓存、token/预算控制和分阶段门槛。
- 输出代码策略、LLM 策略及基线策略的同口径比较报告，并按硬性 gate 决定是否进入持续模拟盘。

### 2.2 非目标

- 本期不连接真实交易账户，不下真实订单。
- 不修改或重新启动现有捕获代理。
- 不迁移、复制、压缩或 `VACUUM` 22 GB 主数据库。
- 不把历史 capture 响应当作真实交易决策标签。
- 不在样本外数据上反复调参。
- 不因单次收益较好就启动持续模拟盘。
- 不把 AI500 与 Nexus 合并成同一个策略配置。

## 3. 已确认的数据事实

数据库为 `alpha_backtest_lab.sqlite`，当前约 22 GB。以下结果来自索引约束查询和“每个 UTC 日首条请求、每代理最多 74 条”的分层样本审计，不代表全量 prompt 解析率；实施阶段仍需用流式方式生成正式审计报告。

| 平台/代理 | 请求数 | 时间范围 | 日抽样 | 请求/响应 JSON | 主要协议 |
|---|---:|---|---:|---:|---|
| Vergex/ai500 | 4,863 | 2026-05-23 19:06:38 至 2026-08-04 14:57:13 UTC | 74 | 74/74 | 早期普通响应，后期工具调用 |
| Vergex/Nexus | 14,451 | 2026-05-23 10:21:31 至 2026-08-04 15:13:26 UTC | 74 | 74/74 | 早期普通响应，后期工具调用 |

AI500 样本特征：

- 73/74 为实际市场请求，1 条为早期探针请求。
- 73/74 含时间、币种、K 线、账户、AI500、OI、净流和 RSI 标记；49/74 含较新版本的 MACD、布林带、资金费率标记。
- system prompt 长度中位数约 1,837 字符，user prompt 中位数约 33,382 字符，最大原始请求约 80,992 字符。
- 31/74 携带现代工具 schema，捕获响应为 `watch` 工具调用；其余 43 条属于旧协议普通响应。
- 最新请求的主要周期为 `15m/1h/4h`，接口为 `/vergex/ai500/v1/chat/completions`，请求模型为 `deepseek-v4-flash`。
- 日抽样中发现 4 个 system prompt 哈希版本。

Nexus 样本特征：

- 74/74 含时间、币种、K 线、账户及 AI500 信号标记；50/74 含较新指标。
- system prompt 长度中位数约 1,267 字符，user prompt 中位数约 23,451 字符，最大原始请求约 41,082 字符。
- 29/74 携带现代工具 schema，捕获响应为 `watch` 工具调用；其余 45 条属于旧协议普通响应。
- 最新请求的主要周期为 `5m/15m/1h`，接口为 `/vergex/nexus/v1/chat/completions`，请求模型为 `deepseek-v4-flash`。
- 日抽样中发现 3 个 system prompt 哈希版本。

两个代理的共同事实：

- 候选币池动态变化，不能沿用 NOFX 的固定币种列表。
- 最新 prompt 包含账户摘要、绩效、市场数据、AI500 Smart Score、现价、最小下单量、多个周期各 30 根已闭合 K 线和当前形成中的周期。
- 形成中的周期被显式单列，可以构造无未来数据时间线，但必须从指标计算和信号确认中排除。
- capture 内账户数据存在“余额变化但收益和交易数为零”等不一致，不具备权威性。反事实回测必须整体替换账户、绩效、持仓和挂单区块，不能局部拼接。
- 工具协议经历了版本演进，必须记录原始 system prompt 哈希、归一化策略版本和工具 schema 哈希，禁止静默混用。

## 4. 兼容架构

### 4.1 复用边界

下列能力抽取为平台无关组件，并通过兼容导出保持现有 NOFX API 和结果不变：

- SQLite 只读、按 `(created_at, id)` 游标翻页的请求源。
- Candle、时间周期、符号快照和数据统计模型。
- “首次观察到的已闭合 K 线”时间线。
- 费用、滑点、延迟场景定义。
- 报告、缓存、预算控制和 gate 计算。

下列能力保持 Vergex 专用：

- Markdown prompt 解析和版本识别。
- 动态候选币池及 AI500 score/最小下单量等字段。
- `ai500` 与 `Nexus` 的代理画像和代码策略。
- 工具调用动作解析。
- 多持仓、多挂单账户及加减仓/更新止损止盈。
- prompt 账户状态注入和 Vergex 工具 schema 注入。

### 4.2 计划文件结构

| 文件 | 责任 |
|---|---|
| `alpha_backtest_lab/capture/source.py` | 通用 `CapturedRequestSource`；严格代理身份、只读连接、游标翻页、批量上限和覆盖统计 |
| `alpha_backtest_lab/market/models.py` | 通用 Candle、TimeframeSnapshot、SymbolMarketSnapshot、DatasetStats；支持 `5m/15m/30m/1h/4h/1d` |
| `alpha_backtest_lab/market/timeline.py` | 平台无关首见闭合 K 线时间线和冲突统计 |
| `alpha_backtest_lab/vergex/models.py` | VergexRequest、VergexSnapshot、AgentProfile、候选币/score/OI/净流/版本元数据 |
| `alpha_backtest_lab/vergex/source.py` | 固定 `platform=Vergex`、代理精确匹配的请求源包装器 |
| `alpha_backtest_lab/vergex/parser.py` | 账户、绩效、币种、周期 K 线、形成中周期及可选持仓/挂单解析 |
| `alpha_backtest_lab/vergex/profiles.py` | AI500/Nexus 周期、杠杆、prompt 家族、必需特征和策略版本 |
| `alpha_backtest_lab/vergex/actions.py` | `tool_calls`/旧式 `function_call` 的严格解析、校验和规范化 |
| `alpha_backtest_lab/vergex/account.py` | 多持仓、多订单模拟账户、稳定 ID、撮合、部分平仓和风险限制 |
| `alpha_backtest_lab/vergex/prompt.py` | 完整替换账户/绩效/持仓/订单区块，冻结工具协议 |
| `alpha_backtest_lab/vergex/compact_prompt.py` | 行情特征压缩和 token 估计 |
| `alpha_backtest_lab/vergex/strategy.py` | Ai500ReversalStrategy、NexusTrendStrategy 及配置 |
| `alpha_backtest_lab/vergex/counterfactual.py` | 决策时间线、动态候选池、代码/LLM 决策与模拟账户编排 |
| `alpha_backtest_lab/vergex/llm.py` | Ollama Cloud 工具调用、thinking 策略、缓存键和调用遥测 |
| `alpha_backtest_lab/vergex/walkforward.py` | 训练/验证/OOS 冻结、参数选择和压力场景 |
| `alpha_backtest_lab/vergex/external_market.py` | 可选外部行情映射及逐笔差异诊断；不得回填策略数据 |
| `alpha_backtest_lab/vergex/frozen.py` | 代码和 LLM 入口共享的冻结报告、数据库身份及 prompt 数据 gate 校验 |
| `alpha_backtest_lab/vergex/gates.py` | 单候选部署 gate；代码和 LLM 分别判定，外部行情只作诊断 |
| `scripts/compare_vergex_reports.py` | 对两份独立同窗报告执行严格可比性校验和离线择优 |

新增 CLI：

- `scripts/audit_vergex_data.py`
- `scripts/run_vergex_counterfactual.py`
- `scripts/run_vergex_walkforward.py`
- `scripts/run_vergex_code_backtest.py`
- `scripts/run_vergex_llm_backtest.py`
- `scripts/run_vergex_llm_staged.py`
- `scripts/audit_vergex_external_market.py`
- `scripts/compare_vergex_reports.py`

测试 fixture 只保存脱敏的小型样本，放在 `tests/fixtures/vergex/`；测试模块与上述职责一一对应。实现完成后更新 `README.md`、平台集成说明和 `docs/roadmap.md`。

## 5. 数据读取与资源红线

所有实现必须遵守以下规则：

1. 数据库以 URI 只读模式打开，并执行 `PRAGMA query_only=ON`。
2. 查询必须使用现有代理时间索引，过滤 `platform`、`agent_name` 和时间范围；分页只允许使用 `(created_at, id)` keyset，禁止 `OFFSET` 深翻页。
3. prompt 正文批量上限默认 4 条、硬上限 8 条；单次解析后的 K 线保留上限默认 512 根。
4. 禁止在主库上执行正文全表聚合、无边界 `COUNT(DISTINCT prompt_hash)`、无索引排序、数据库全量复制和 `VACUUM`。
5. 结构审计默认每 UTC 日抽 1 条；正式解析率使用流式计数器，不把 prompt 全量放入内存。
6. 每个报告默认不超过 10 MiB，硬上限 64 MiB；缓存采用内容寻址、原子写入，敏感临时文件仅放 `/tmp` 且权限 `0600`。
7. 启动任务前检查可用磁盘；低于 6 GiB 禁止生成新缓存，低于 4 GiB 立即停止非必要写入。
8. 网络请求必须显式传入 `--allow-network` 和预算参数；默认离线、缓存优先。
9. 每个长任务必须支持 `--start/--end/--max-requests/--batch-size/--resume`，并定期输出轻量 checkpoint。

## 6. Parser 与无未来数据契约

### 6.1 解析内容

解析器必须识别并保存：

- 市场时间戳、代理身份、endpoint、请求 model 和捕获时间。
- system prompt 原始哈希、归一化策略哈希、工具 schema 哈希。
- Account Summary、Performance Statistics、Current Positions、Open Orders；后两者允许缺失但必须记录缺失状态。
- 每个候选币的 AI500 Smart Score、现价、最小下单量及可用的资金费率、OI、净流、RSI、MACD、布林带等字段。
- 每周期 30 根已闭合 OHLCV 行和显式标识的当前形成中周期。
- 原始动态候选顺序及被排除币种。

### 6.2 时间规则

- 只有 `close_time <= decision_time` 的已闭合 K 线可以参与特征和信号。
- 当前形成中周期只用于模拟下一次可观察状态，不能进入当次指标确认。
- prompt 内只有月日时间时，选择不晚于 market timestamp 的最近合法年份；必须覆盖跨年测试。
- 相同 `(symbol, timeframe, open_time)` 首次出现的已闭合版本进入时间线；后续冲突值单独计数，不覆盖历史事实。
- 下单信号在决策时生成，最早在下一根执行周期 K 线开盘成交，禁止同根收盘信号同根成交。

### 6.3 严格失败条件

出现下列情况时，该请求不得进入可交易数据集：

- 时间戳缺失、非法或出现未来闭合 K 线。
- OHLCV 含 NaN/Infinity、非正价格、负成交量或 OHLC 关系非法。
- 必需 section 缺失、币种/周期归属不明确或形成中周期被误判为闭合。
- prompt/工具版本未知且未配置显式兼容策略。
- 账户区块无法精确替换一次，或替换后残留原始资金/持仓状态。

解析失败必须携带稳定 reason code，报告按代理、日期、prompt 版本和原因聚合。

## 7. Vergex 动作与模拟账户

### 7.1 支持的工具

现代协议支持以下工具及必需参数：

| 工具 | 必需参数 |
|---|---|
| `hold` | `symbol`, `side` |
| `watch` | `symbol` |
| `open_long` / `open_short` | `symbol`, `quantity`, `leverage` |
| `close_position` | `symbol`, `side`, `position_id` |
| `add_position` | `symbol`, `side`, `quantity`, `leverage` |
| `reduce_position` | `symbol`, `side`, `quantity`, `position_id` |
| `update_stop_loss` | `symbol`, `side`, `value`, `position_id` |
| `update_take_profit` | `symbol`, `side`, `value`, `position_id` |
| `cancel_order` | `order_id` |

解析器同时兼容标准 `tool_calls` 和旧式 `function_call`，但未知动作、缺参、重复 JSON key、非有限数值、非候选币种、错误 position/order ID、超杠杆或超敞口一律 fail closed，不做猜测性修复。

### 7.2 账户模型

Vergex 新建独立的组合账户，避免大范围改写已验证的 NOFX 单持仓账户：

- `positions: dict[position_id, Position]`，允许多个币种同时持仓。
- `pending_orders: dict[order_id, Order]`，ID 由决策 ID 和序号稳定生成，保证重跑一致。
- 支持开仓、加仓、部分减仓、全部平仓、更新止损/止盈和取消订单。
- 手续费和滑点在每次成交时计入；已实现盈亏、未实现盈亏、保证金和净值分开记账。
- 同一根 K 线同时触发止损和止盈时使用保守的“止损优先”，报告记录歧义次数。
- 市价动作默认下一根执行周期 K 线开盘成交；延迟压力测试增加 1 根和 2 根延迟。
- 数量必须满足最小下单量和可用保证金；拒单写入事件日志，不静默缩量，除非策略明确使用预先定义的 sizing 函数。

首版冻结的推荐风险默认值：

| 参数 | 默认值 |
|---|---:|
| 初始权益 | 10,000 USDT（标准化比较） |
| 单边手续费 | 5.5 bps |
| 基础滑点 | 2 bps |
| 每笔初始风险 | 净值的 0.5% |
| 账户总名义杠杆上限 | 2.0x |
| 最大同时持仓数 | 3 |
| 每决策最多新增持仓 | 1 |
| AI500 单仓杠杆上限 | 5x |
| Nexus 单仓杠杆上限 | 3x |

所有默认值进入报告和配置哈希，不能在 OOS 结果出来后修改。若数据库 prompt 的明确规则比表中更严格，以 prompt 版本规则为准。

## 8. 代码策略规范

### 8.1 AI500 反转策略

首版严格复现最新 system prompt 的“顶部/底部反转，四类信号任意两类确认”思想：

1. RSI 极值/背离：4h 与 1h RSI 超买或超卖及价格背离。
2. K 线反转与量能：已闭合 K 线的反转形态和成交量放大。
3. 布林带/EMA20 回归：突破极值后重新收回布林带或 EMA20。
4. OI/净流确认：价格与 OI 背离，或净流方向发生明确转换。

初版阈值在 IS 前一次冻结为配置，例如 RSI `70/30`、成交量相对过去 20 根中位数 `>=1.5`、影线/实体比、EMA20/布林带回收容差。最终值只允许通过训练窗口选择，选择空间、目标函数和随机种子必须预先写入 manifest。

执行规则：

- 决策周期 15m，确认仅使用闭合的 15m/1h/4h 数据。
- 顶部反转开空，底部反转开多；被排除币种不得交易。
- 入场在下一根 15m 开盘；硬止损放在反转结构外并受 ATR 下限保护。
- 第一目标为 2R，触发后减仓一半并将剩余止损移动到保本；剩余仓位按 1h 已闭合结构追踪退出。
- 多候选同时触发时使用确定性评分排序，并受账户持仓/敞口限制。

### 8.2 Nexus 趋势配置策略

首版按最新 system prompt 实现低频、质量资产、趋势持有逻辑：

- 仅交易当前动态 AI500 候选币；AI500 score 首版用于候选排序，不凭空发明 score 入场阈值。
- 首版为 long-only，除非某个明确的 system prompt 版本显式允许开空；不同语义版本不得混跑。
- 1h 已闭合 K 线为主信号：收盘位于 EMA20 上方、EMA20 斜率为正且趋势过滤通过时考虑入场。
- 下一根 5m 开盘执行；持有期间仅使用已闭合 1h 数据判断趋势。
- 1h 出现明确 bearish close 或趋势过滤失效时退出；止损和风险 sizing 仍由账户风控强制执行。
- 决策节流避免同一 1h 信号反复加仓；加仓必须是显式配置且通过独立消融测试，首版默认关闭。

### 8.3 基线与消融

每个代理至少比较：

- 不交易基线。
- 简单趋势/均值回归基线。
- 完整代码策略。
- 去掉单类特征的消融版本。
- 通过 LLM gate 后的 LLM 策略。

报告必须同时展示成交数、收益、PF、最大回撤、胜率、期望值、换手、手续费、滑点、拒单和数据缺失率，禁止只按总收益择优。

## 9. 版本、样本切分与 walk-forward

### 9.1 版本冻结

每条结果必须绑定：

- 数据库文件指纹及只读快照时间。
- 代理、请求 ID 范围和市场时间范围。
- 原始 system prompt SHA-256。
- 归一化策略规则 SHA-256。
- tools schema SHA-256。
- parser、账户和策略配置 SHA-256。
- 代码 git commit。

同一报告不静默混合 prompt 版本。先对最新、数据最多且工具协议完整的版本进行主回测；旧版本作为分层稳健性结果，不足以形成独立样本时明确标记 `insufficient_sample`。

### 9.2 切分原则

- 首次正式运行时将每代理/版本的具体请求 ID 和时间边界写入 immutable manifest，此后不得因数据库新增数据而漂移。
- 参数选择只使用训练窗口；验证窗口选择配置；OOS 仅运行一次并保留原始结果。
- 推荐滚动窗口为 21 天训练、8 天验证，目标 4 个 folds；若某一 prompt 版本的实际时长不足，由工具计算最大可行 folds 并明确降级，不通过缩短到无统计意义的窗口伪造稳定性。
- 最终保留时间上最后一段未见数据作为 OOS；相邻周期必须设置 purge/embargo，至少覆盖最长指标 lookback 和最大订单延迟。

### 9.3 压力场景

对每个最终候选至少运行：

| 场景 | 手续费 | 滑点 | 执行延迟 |
|---|---:|---:|---:|
| 基础 | 5.5 bps/边 | 2 bps | 下一根开盘 |
| 双倍成本 | 11 bps/边 | 4 bps | 下一根开盘 |
| 延迟 1 | 5.5 bps/边 | 2 bps | 额外 1 根 |
| 延迟 2 + 双倍成本 | 11 bps/边 | 4 bps | 额外 2 根 |

成交量不足时只做报告，不使用未经验证的市场冲击公式美化结果。

## 10. 外部行情差异诊断

Vergex 使用第三方聚合行情，底层可能来自多个交易所，无法把单一交易所定义为硬真值。回测和模拟账户只使用捕获 prompt 中 Agent 当时可见的数据；缺失保持缺失，相应信号跳过。外部行情仅用于诊断可能的聚合源、缩放或修订差异，实施顺序如下：

1. 从回测成交日志提取实际交易过的 `(symbol, timeframe, time range)`，而不是下载所有候选币全历史。
2. 尽可能记录交易所、现货/永续、合约面值和 symbol 映射；映射不唯一时标记为来源不确定，不据此否决策略。
3. 分别核验 AI500 的 15m 和 Nexus 的 5m 执行 K 线，并按需聚合 1h/4h。
4. 计算时间覆盖、缺失、close 偏差、volume 差异和潜在复权/合约差异。

诊断阈值仍报告：可比较 K 线至少 100 根、时间覆盖 `>=98%`、可解析率 `>=98%`、close 偏差 p95 `<=50 bps` 且最大 `<=200 bps`。volume 由于口径可能不同，只报告不作为 gate。这些阈值只衡量外部参考的可信度，不参与策略或部署资格计算，也不得用外部 K 线补齐历史。

## 11. LLM 反事实系统

### 11.1 Prompt 注入

每次反事实决策必须：

- 保留冻结版本 allowlist 作为数据入口边界，但 LLM 使用独立版本化的紧凑 system prompt 与工具 schema。
- 不拼接原始 user prompt；从已解析快照和滚动时间线重新生成完整输入，从结构上杜绝 Account Summary、Performance Statistics、Current Positions、Open Orders 的捕获值泄漏。
- 注入可用保证金、权益、已实现/未实现盈亏、所有持仓、止损止盈和挂单；捕获账户字典不进入 builder。
- 使用当前决策时点可见的动态候选币和闭合 K 线；形成中周期单独标识。
- `decision_id = hash(agent, prompt_version, request_id, simulated_state_hash, provider_config_hash)`，保证缓存和重跑一致。

### 11.2 压缩目标

原始 prompt 最大约 81K 字符，不适合直接大规模调用。压缩版只保留：

- 当前价、AI500 score、最小下单量和候选排序。
- 各关键周期的趋势、EMA、MACD、RSI、ATR、布林带、量能。
- OI、资金费率和净流的当前值、变化和背离摘要。
- 最近必要的反转/趋势 K 线及结构高低点。
- 完整模拟账户、持仓、挂单和工具 schema。

目标为每次 `<=10,000` input tokens，期望区间 5,000-10,000。必须在小型人工金标集上比较原始版与压缩版的方向、动作、币种和风险参数一致性；压缩不能引入未来数据。

### 11.3 Provider 与缓存

默认读取现有 `.env` 中的 Ollama Cloud 配置，模型使用 `deepseek-v4-flash:cloud`（实现时通过官方 Ollama Cloud 文档核实当前模型名和 API 兼容性）。thinking 默认关闭；若 provider 支持的参数形式不同，使用能力探测和明确映射，不静默改用 Claude 或其他模型。

缓存键至少包含 provider、base URL 标识、model、thinking 配置、system prompt 哈希、user prompt 哈希、tools schema 哈希、温度/采样参数和代码版本。缓存中不保存 API key；原始响应、finish reason、usage、tool calls、解析结果和错误类型必须可审计。

### 11.4 分阶段执行

1. 离线 preflight：环境变量、模型名、工具 schema、prompt 大小、缓存目录和预算检查，不发送请求。
2. 第一批 10 个真实请求：只验证 HTTP/JSON/schema/工具调用有效性、thinking 兼容、token 和缓存重放。
3. 第二批 30-50 个请求：验证是否产生合理开仓、风险参数和持仓状态连续性。
4. 只有 schema 有效率 `>=98%`、输入 token 达标、遥测完整且确实产生交易，才允许扩大到冻结的 OOS。

每批单独设置最大请求数、最大 input/output token 和最大预算；任一预算耗尽立即停止，不自动追加。默认不重试不可恢复的 schema 错误；网络类瞬时错误最多指数退避重试 2 次，并计入报告。

### 11.5 旧协议处理

- 代码策略可在所有可解析 prompt 版本上分别运行。
- LLM 主实验先限制在现代 tools schema 数据段。
- 若需测试旧协议，只能显式注入已冻结的当前工具 schema，并将结果标记为 `counterfactual_schema_upgrade`，不得与原生现代协议结果合并。

## 12. Gate 与择优规则

### 12.1 数据 gate

- 请求 JSON、目标 prompt 版本和必需行情字段可解析率均 `>=98%`。
- 未来闭合 K 线计数为 0，时间线单调性测试通过。
- 账户区块替换成功率 100%，不存在原始账户状态泄漏。
- 每个策略/版本具备足够有效天数和候选币覆盖；不足时返回 `insufficient_sample`，不强行给出结论。

### 12.2 策略 gate

进入持续模拟盘前，冻结 OOS 必须同时满足：

- 至少 30-50 笔已平仓交易。
- 总收益为正，Profit Factor `>=1.1`。
- 最大回撤 `<=10%`。
- 双倍成本场景仍为正。
- walk-forward 至少 3/4 folds 收益为正；若不足 4 folds，则不得用该条宣称稳定性。
- prompt 原生数据 gate 通过：OOS 请求存在、解析率 `>=98%`、数据库身份和冻结版本一致；缺失数据未被补齐或插值。

### 12.3 LLM gate

- 工具/schema 有效率 `>=98%`。
- 平均和 p95 input token 均满足预算设计，单次不超过硬上限。
- 未知工具、无效参数、未来数据和账户注入泄漏均为 0。
- OOS 策略 gate 与代码策略完全相同。

### 12.4 最终择优

先淘汰未通过硬 gate 的候选，再按以下顺序选择：

1. 双倍成本 OOS 收益和 PF 的稳定性。
2. 最大回撤与 fold 间离散度。
3. 基础场景收益和期望值。
4. 换手、LLM 成本、故障率和运维复杂度。

代码策略与 LLM 指标接近时，默认选择代码策略；LLM 只有在风险调整后 OOS 表现存在稳定、可重复且覆盖调用成本的提升时胜出。AI500 与 Nexus 允许各自选出不同模式，不强制全平台只保留一个模式。

## 13. 实施阶段与独立提交

### 阶段 0：基线与正式数据审计

- 固化当前 120 项测试基线、git commit、数据库只读指纹和磁盘 preflight。
- 实现资源受控审计 CLI，输出代理、日期、prompt 版本、工具版本和失败原因统计。
- 交付 `reports/vergex/data-audit.json` 与简明 Markdown 报告。

### 阶段 1：共享市场基础设施

- 抽取通用请求源、Candle 和时间线。
- 通过兼容 facade/re-export 保持 NOFX 公共行为和已有结果。
- 增加 5m 周期支持及 NOFX 全量回归测试。

### 阶段 2：Vergex source/parser/profile

- 实现 AI500/Nexus 精确身份读取、版本识别和严格 parser。
- 建立脱敏 fixture、跨年/形成中周期/冲突/非法值测试。
- 用流式正式审计确认数据 gate。

### 阶段 3：动作协议与组合账户

- 实现工具动作校验、多持仓账户、下一根撮合、部分平仓、止损止盈和稳定 ID。
- 建立完整会计不变量、同根歧义、拒单、费用滑点和多币种测试。

### 阶段 4：代码反事实策略

- 分别实现 AI500 反转和 Nexus 趋势策略。
- 输出小时间窗可复现 smoke run，再运行冻结版本的完整代码回测。
- 输出逐笔交易、权益曲线、数据质量和执行事件报告。

### 阶段 5：walk-forward 与外部诊断

- 冻结 split manifest，运行参数选择、消融和压力场景。
- 可选下载/读取实际交易币种所需的外部行情并生成差异报告，不回填回测数据。
- prompt 数据、walk-forward 或策略 gate 未通过时停止在研究模式；外部来源不确定只记录诊断。

### 阶段 6：LLM 压缩与分阶段回测

- 实现账户注入、特征摘要、Ollama 工具调用、thinking 能力适配和内容缓存。
- 依次执行离线 preflight、10 次 schema 批次和 30-50 次行为批次。
- gate 通过后才运行冻结 OOS；预算耗尽或协议失败时自动停止。

### 阶段 7：比较、审查与交付

- 代码和 LLM 使用独立 runner 生成单候选报告；禁止在 LLM runner 中同时执行代码策略。
- 独立比较器先验证同代理、同数据库、同冻结 OOS、同决策数、同账户配置和同时间线，再生成比较报告及机器可读 manifest。
- 完成内部静态检查后交付 Claude Opus 4.6 独立审查，重点检查撮合时序、账户会计、LLM 状态注入、缓存和成本预算；审查意见及处置结果写入交付报告。
- 修复阻断项，完整测试通过后更新文档并提交可复现版本。

每个阶段形成独立 commit，提交信息和报告记录输入 manifest。阶段间自动继续；仅在 prompt 数据硬 gate 失败、需要新增付费预算或可能影响现有 NOFX 结果时停止并报告。外部行情映射歧义只标记诊断，不阻断 prompt 原生回测。

## 14. 测试要求

至少覆盖：

- 数据源只读、身份大小写/精确匹配、keyset 分页、恢复和批量上限。
- AI500/Nexus 各 prompt 版本、旧/新工具协议、探针请求和可选区块。
- 5m/15m/1h/4h 跨日跨年时间推断、形成中周期排除和未来数据拒绝。
- OHLCV 合法性、重复首见和冲突计数。
- 所有工具动作的成功/拒绝路径和 legacy function call。
- 多持仓资金守恒、手续费、滑点、加减仓、止损止盈、同根触发和订单 ID 稳定性。
- 下一根成交、延迟场景和决策重放确定性。
- prompt 四个账户区块精确替换、原始资金不残留、token 上限。
- LLM thinking 映射、工具调用解析、缓存键隔离、预算停止和网络重试。
- walk-forward purge/embargo、OOS 不参与调参及 gate 边界。
- 现有 NOFX 120 项测试持续通过。

## 15. 预定执行命令

以下为已经实现并验证的命令接口：

```bash
.venv/bin/python -m unittest discover -s tests -v

.venv/bin/python scripts/audit_vergex_data.py \
  --db alpha_backtest_lab.sqlite --agents ai500 Nexus \
  --sample-per-day 1 --batch-size 4 --output reports/vergex/data-audit.json

.venv/bin/python scripts/run_vergex_walkforward.py \
  --db alpha_backtest_lab.sqlite --agent ai500 \
  --version-manifest configs/vergex/version-manifest.json \
  --split-manifest configs/vergex/ai500-splits.json --batch-size 4 \
  --output reports/vergex/ai500-walkforward.json

.venv/bin/python scripts/replay_vergex_oos.py \
  --db alpha_backtest_lab.sqlite \
  --walkforward-report reports/vergex/ai500-walkforward.json --batch-size 4 \
  --output reports/vergex/ai500-oos-replay.json

.venv/bin/python scripts/run_vergex_code_backtest.py \
  --db alpha_backtest_lab.sqlite --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json \
  --max-decisions 40 \
  --output reports/vergex/ai500-code-only-40.json

.venv/bin/python scripts/run_vergex_llm_backtest.py \
  --db alpha_backtest_lab.sqlite --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json --preflight

.venv/bin/python scripts/run_vergex_llm_staged.py \
  --db alpha_backtest_lab.sqlite --agent ai500 \
  --walkforward-report reports/vergex/ai500-walkforward.json --execute-llm

.venv/bin/python scripts/compare_vergex_reports.py \
  --code-report reports/vergex/ai500-code-only-40.json \
  --llm-report reports/vergex_llm_stages/ai500/stage2_behavior.json \
  --output reports/vergex/ai500-code-llm-comparison-40.json
```

Nexus 使用同样命令并替换 `--agent Nexus`。比较输入必须有相同的决策上限和时间线；
历史混合模式报告不兼容。命令不得默认启用网络，不得默认扩大请求数。

## 16. 最终交付物

- 可复现的 source/parser/timeline/account/action/strategy/LLM 代码和测试。
- `configs/vergex/` 下冻结的代理画像、策略配置、stress grid 和 split manifests。
- `reports/vergex/data-audit.*`：数据、版本和解析质量。
- `reports/vergex/<agent>-code/`：代码回测、交易日志和账户事件。
- `reports/vergex/walkforward/`：滚动窗口、消融和压力测试。
- `reports/vergex/external-market/`：独立行情核验。
- `reports/vergex/<agent>-llm/`：分阶段调用、token、schema 和 LLM 交易结果。
- `reports/vergex/comparison.*`：同口径比较、gate 状态及最终推荐。
- 更新后的运行文档和持续模拟盘启用/禁用结论。

## 17. 风险与控制

| 风险 | 控制措施 |
|---|---|
| 22 GB 数据库造成磁盘或内存耗尽 | 只读索引查询、keyset、小批次、流式统计、磁盘 preflight、禁止全库临时排序 |
| prompt 和工具协议漂移 | 三类哈希版本化，分版本报告，未知版本 fail closed |
| 形成中 K 线导致未来函数 | 显式分类，只允许闭合 K 线参与决策，下一根成交测试 |
| capture 账户污染反事实状态 | 四个状态区块整体替换和残留值断言 |
| 多持仓会计错误 | 独立账户模型、资金守恒性质测试、逐事件审计日志 |
| 参数过拟合 | split manifest 冻结、仅 IS/validation 选参、OOS 单次运行 |
| LLM 调用昂贵或协议不兼容 | prompt 压缩、离线 preflight、10/30-50 分批、预算硬停、缓存 |
| 动态小币种行情偏差 | 只核验实际成交币种，明确合约映射，未通过则禁止部署 |
| LLM 偶然优于代码 | 同一 OOS/成本口径、多 fold 稳定性和复杂度优先规则 |

## 18. 审批项与默认决策

为避免实施中反复等待，批准本文即视为同时批准以下推荐默认项：

1. 使用标准化初始权益 10,000 USDT、5.5 bps 单边手续费、2 bps 滑点、0.5% 单笔风险、2x 账户总名义杠杆和最多 3 个同时持仓。
2. AI500 使用 15m 执行的双向反转策略，Nexus 使用 5m 执行、1h 决策的 long-only 趋势策略。
3. 主实验优先最新完整 tools schema 版本，旧版本分层报告；LLM 旧协议升级实验不与主结果合并。
4. 使用 `.env` 中的 Ollama Cloud 配置和 `deepseek-v4-flash:cloud`，thinking 默认关闭；禁止自动切换到 Claude。
5. 代码策略和 LLM 使用完全相同的模拟账户、成本、split 和 gate；结果接近时优先代码策略。
6. 实施按阶段 0-7 自动推进，每阶段独立提交；最终交付 Claude Opus 4.6 审查，遇到硬 gate、预算扩容或外部 symbol 歧义才暂停。

审批后第一步从阶段 0 的正式审计和 immutable manifest 开始，不直接跑全量 LLM。可用以下指令批准：

> 批准按此方案实施。
