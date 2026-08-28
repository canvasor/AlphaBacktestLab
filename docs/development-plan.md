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

## 2026-08-24 Static 时间分层复核

为避免 Stage 2 只覆盖开发区间开头约 10 小时，提交 `3b0afc3` 增加了时间分层
研究模式。该模式仍顺序更新全部行情和模拟账户状态，但只在开发区间 40 个等距
时间锚点调用 LLM，不读取 frozen OOS。

- 开发窗口：2026-05-23 至 2026-07-24；40/40 锚点命中，遗漏 0。
- 数据扫描：15,731 条请求，15,701 条有效，parse ratio 99.82%；使用只读、
  keyset 分批扫描，观察到 4,596 个 15m 决策 bar。
- 1024 输出上限：40 次真实调用中 28 次有效，12 次因
  `finish_reason=length` 截断，有效率 70%，不满足 LLM gate。
- 4096 输出上限：40/40 有效，40/40 `finish_reason=stop`，错误 0；实际输入
  247,654 tokens、输出 33,935 tokens，总计 281,589 tokens。
- 4096 版 40 次动作全部为 `watch`，开仓 0、成交 0；LLM 有效率与 prompt
  数据 gate 通过，但收益、交易数、PF 和 2 倍成本 gate 均未通过。
- 报告：`reports/vergex/static-llm-stratified-40.json` 和
  `reports/vergex/static-llm-stratified-40-4096.json`。

据此将 Vergex LLM 回测默认输出上限设为 4096。Static 保持研究模式，不启动
4,596 次开发区间全量 LLM 调用，也不读取 frozen OOS。下一次扩大调用前，必须先在
开发区间冻结一个能提高有效入场候选密度、且不使用 OOS 信息的新假设。

### 2026-08-25 Static 候选密集采样预检

为验证 Static 的全 `watch` 是随机时间采样造成，还是模型本身拒绝入场，新增了仅限
开发区间的两遍式候选采样。第一遍按 keyset 只读流式扫描，用 1h 区间边缘、15m
反转 K 线、prompt 已捕获的机构净流入/OI 变化和近似 RR 筛选候选；每个时间分层只
保留最接近中点的一条，内存上限为 O(分层数)。第二遍仍顺序重建完整行情和独立 LLM
模拟账户，只在精确命中的候选时间调用模型。候选探针不读取账户、订单、未来分层或
frozen OOS，也不把代码策略交易结果注入 LLM。

- 预检窗口：2026-05-23 至 2026-07-24，仅 development research。
- 扫描 15,817 条请求，解析 15,787 条，parse ratio 99.81%；观察到 4,641 个
  决策 bar，其中 2,406 个通过宽松候选探针。
- 50/50 个时间分层均选中候选，空分层 0；覆盖 2026-05-24 至 2026-07-23。
- 预检模型调用为 0；正式验证固定为 50 次调用、4096 输出上限和 50 MiB cache。
- 该模式明确属于诊断研究，即使结果较好也不能通过部署 gate；先验证响应有效率、
  开仓与成交，再决定是否值得冻结新假设或运行更大样本。

### 2026-08-25 Static 候选密集 LLM 结果

50 次正式调用完成后发现，反事实引擎原先会在决策预算耗尽后的下一个决策 bar
立即停止，导致最后一笔持仓按 `end_of_data` 提前强平。`8a07470` 为引擎增加了默认
关闭的尾部行情排空选项；显式采样研究启用后，停止调用策略但继续推进行情和账户到
开发窗口末尾。完整回归为 261 项通过。

- v1 报告 `reports/vergex/static-llm-candidates-50.json` 仅保留为问题证据，其中
  `end_of_data` 交易结果作废，不能用于收益判断。
- 最终报告 `reports/vergex/static-llm-candidates-50-v2.json` 基于干净提交
  `8a07470`；50/50 候选命中，50/50 响应有效，50/50 `finish_reason=stop`，错误 0。
- v2 全部 50 条响应命中本地 cache，新增网络调用 0；原始调用累计使用输入
  309,513、输出 45,189、总计 354,702 tokens。
- 动作分布为 49 次 `watch`、1 次 `open_long`。唯一的 SOLUSDC 多单在
  2026-07-23 16:45 入场，18:00 触发止损；净亏 29.17，收益 -0.292%，PF 0，
  2 倍成本压力收益 -0.366%，最大回撤 0.292%。
- 排空阶段额外推进 37 个决策 bar，最后行情时间从 v1 的 2026-07-23 17:40
  延伸到 2026-07-24 05:05，确认止损不是窗口截尾造成。
- LLM 有效率和 prompt 数据 gate 通过，但交易数、正收益、PF、2 倍成本和 frozen
  OOS gate 均未通过。候选探针在 4,641 个决策 bar 中选出 2,406 个，仍过于宽松，
  未形成有区分度的入场假设。

因此停止 Static 全量 LLM 扩大调用，不读取 frozen OOS，也不启动 Static 持续模拟盘。
下一轮若继续研究，应先离线归类 49 个 `watch` 的拒绝原因并冻结更窄的候选定义，
然后重新从 10 至 50 次开发区验证开始；不得依据当前 OOS 调整阈值。

### 2026-08-26 Static watch 分类与候选探针 v2

使用 `scripts/analyze_vergex_watch_reasons.py` 对上一轮 50 条本地 cache 响应做了
确定性离线分类，没有新增 LLM 调用，也没有读取 OOS。分析严格校验报告候选、决策
样本和 cache 顺序及动作一一对应，只在候选 symbol 的 reasoning 段落中匹配原因，
输出不保存模型原始 reasoning。

- 源报告 SHA256：`110000b18eb28084a30338b5c9fbf3ffabc1fe1db0128aa3f2c70b00d9379d7b`。
- 分类报告：`reports/vergex/static-llm-candidates-50-watch-reasons.json`，SHA256
  `60dd66d20d3ab0aee0544bb441bb61752cb4bd255e8239d95a0c8b4bbe935781`。
- 49 条 `watch` 的互斥主因：区间边缘不匹配 17，确认不足 14，趋势或 EMA
  状态不符 13，reasoning 缺失 3，仅 ATR 扩张 1，未归类 1。
- 多标签计数为确认不足 30、趋势或 EMA 状态不符 18、区间边缘不匹配 17、
  ATR 扩张 8。候选 symbol 与模型实际评估 symbol 一致 31/50（62%）。

据此冻结独立的 `static-range-candidate-probe-v2`，仅通过新命令
`--research-static-candidates-v2` 启用；原 v1 命令、报告模式和默认常量保持不变。
v2 要求当前价同时位于 12/24/48 根 1h 已完成区间内，至少两个窗口位于同一侧
25% 边缘且没有反向边缘票；1h 和 4h EMA20/50 gap 及 EMA20 slope 均满足冻结
盘整阈值；15m K 线、RSI turn、MACD 改善、已捕获的 netflow/OI 中至少两项确认。
ATR 收缩不作硬过滤，因为 Static prompt 只表述为偏好；近似 RR 仍使用冻结的 36h
区间、止损 buffer 和最低 RR。所有序列继续限制为 512 根，数据库按只读 keyset
批次扫描。每个开发时间分层选择确认数最多、3/3 边缘一致优先、边缘更深的候选，
分层中点只用于平局；候选探针不读取账户或订单。

零调用预检扫描 15,817 条请求、4,641 个决策 bar，找到 77 个候选 bar；10 个
时间分层覆盖 7 个，空 3 个，范围从 2026-05-28 到 2026-07-21，包含 BNB、ETH、
SOL 及多空两侧。7 个选中 request ID 与上一轮 50 个样本不重合，上一轮唯一开仓
也未被 v2 选中，因此下一批是新的开发期诊断而非复现旧答案。最终预检报告为
`reports/vergex/static-llm-candidates-v2-quality-10-preflight.json`，SHA256
`a7fd825bfb0cec258e6c91180fad628045c7a8deed4f3f7de2954752e29c46af`；模型身份、
数据库指纹和 prompt 数据 gate 均通过，provider 调用预算及实际调用均为 0。

下一步固定运行这 7 个真实请求，不通过放宽规则或改变窗口来凑满 10 条。只有响应
有效率达到 100%、`finish_reason=stop`、prompt 低于 10,000 tokens 且产生新的合理
开仓，才进入 30-50 次开发区扩大验证；否则停止 Static v2，不读取 frozen OOS。

### 2026-08-26 Static 候选探针 v2 LLM 结果

7 个新样本在干净提交 `f8a1ee7` 上以 logout-safe 后台作业完成。报告
`reports/vergex/static-llm-candidates-v2-novel-7.json` 的 SHA256 为
`8970bc3a0ff8b6c56de2c36fbb3b278d58a6e6737ea12dec5d8a7866cc5605bc`；36 KiB
cache 的 SHA256 为 `f76946395121382740670009f221dee5c2b38e9edef38f3635ba82a5e1bdf302`。

- 7/7 响应有效，7/7 `finish_reason=stop`，provider 调用 7、错误 0；模型为
  `deepseek-v4-flash:cloud`、thinking disabled。
- 平均估算 prompt 9,087 tokens，最大 9,378，低于 10,000 硬上限；实际输入
  42,850、输出 5,229、总计 48,079 tokens。
- 动作全部为 `watch`，开仓和成交均为 0，收益 0；LLM 有效率、prompt 数据和
  最大回撤检查通过，但交易数、正收益、PF 和 2 倍成本检查失败。
- 模型的 `watch` symbol 仅 1/7 与探针候选一致。零调用分类报告
  `reports/vergex/static-llm-candidates-v2-novel-7-watch-reasons.json` 的 SHA256 为
  `0ab5811887781bf341fd846c1b8fb1448abb2d9d49fc187624fe012fd33590da`；候选 symbol
  段落的互斥主因是区间边缘不匹配 2、确认不足 2、reasoning 缺失 2、未归类 1。

因此 Static v2 不进入 30-50 次扩大验证，不读取 frozen OOS，也不启动持续模拟盘。
若以后重开该研究方向，应把“市场时点筛选”和“多标的 LLM 实际关注对象”作为两个
独立问题：先冻结显式候选聚焦的新版 prompt/策略版本并重新做零调用预检，不能在
当前 v2 上继续放宽市场阈值或把已有开发响应当作独立收益证据。

### 2026-08-27 Static 候选聚焦 LLM v3 设计

Static v2 的市场探针已经把 4,641 个决策 bar 收窄到 77 个，但 7 次新调用中仅
1 次模型实际 `watch` 的 symbol 与探针候选一致。为单独验证“模型没有聚焦候选”
这一失败机制，新增 `vergex-llm-strategy-v3`；它不改变候选探针、代码策略、账户、
撮合、成本或风险管理，也不复用已有 v1/v2 cache key。

- v3 仅允许 `static`、`--research-development-only` 和
  `--research-static-candidates-v2` 同时启用；不能用于 frozen OOS、其他代理、staged
  扩大脚本或持续模拟盘。
- selector 只在当前 market time 已实际命中后暴露不可变 focus。policy 再校验
  request ID、market time、授权 symbol、side、有限 edge depth 和精确来源版本
  `static-range-candidate-probe-v2`；任一不一致都在 provider 调用前失败关闭。
- 用户 JSON 增加 `vergex-static-focus-v1` 结构化 `research_focus`。其中 symbol、
  side、evidence 和 edge depth 都来自当前及历史已完成行情，只是待 LLM 独立验证的
  假设，不是强制开仓信号。
- prompt 的 `symbols` 只保留 focus symbol，以及管理已有持仓/挂单所必需的 symbol。
  flat 时 `watch/open` 工具 schema 仅枚举 focus symbol，并且只提供探针 side 对应的
  开仓工具；条件不满足必须 watch focus，不能反向开仓或改看其他标的。
- 新 system prompt 要求完整复核 12/24/48h range、1h/4h EMA 盘整、区间 25% 边缘
  和至少两项反转确认。ATR 收缩仍为偏好而非硬条件，仓位、止损和目标继续由确定性
  Static range 风控覆盖。

验证 gate 固定为：先用原 10 分层零调用预检确认仍选中同一组 7 个开发样本；随后
最多运行 7 次新 provider 调用。只有 7/7 响应有效、7/7 `finish_reason=stop`、focus
symbol 对齐 100%、最大估算 prompt 少于 10,000 tokens 且至少产生 1 次合理开仓，
才允许进入 30-50 次开发区扩大验证。没有开仓则停止 v3，不读取 frozen OOS。

### 2026-08-27 Static 候选聚焦 LLM v3 小批结果

零调用预检在干净提交 `a73d711` 上精确复现 v2 基线：扫描 15,817 条请求、4,641
个决策 bar，仍得到 77 个候选 bar 和相同 7 个 request ID；报告
`reports/vergex/static-focus-v3-preflight.json` 的 SHA256 为
`afcc4d100dcf5af005757fd6b690684214a478ac15a674e02d231ec5bd0a4649`，provider
预算及实际调用均为 0。

随后同一提交上的 logout-safe 小批作业完成 7 次新调用。报告
`reports/vergex/static-focus-v3-novel-7.json` 的 SHA256 为
`ab0d290affd061502a03145c3fef5022b580dbee87097993f96fa397bfc47671`；cache 的
SHA256 为 `54d81b1139bfe57a3bd7368a666f2cbbc6061c71cdae15663c1a17b8aa4a1ebb`。

- 模型身份为 `deepseek-v4-flash:cloud`，thinking disabled；7/7 响应有效、7/7
  `finish_reason=stop`、错误 0，7/7 action symbol 与 focus symbol 对齐。
- 动作为 `open_long` 2、`open_short` 1、`watch` 4。一个 SOLUSDC 开仓因确定性
  风险预算被拒；BNBUSDT 多单和 BNBUSDC 空单实际成交并分别止损、止盈。
- 2 笔成交净收益 38.3597，收益率 0.3836%，PF 3.1527，最大回撤 0.3231%，2 倍
  成本压力收益率 0.2345%；该结果仅是开发期诊断，样本数不足以支持部署。
- 平均估算 prompt 3,677 tokens，最大 3,752；实际输入 14,609、输出 4,082、总计
  18,691 tokens。相较 v2 同 7 个时点的 48,079 tokens，总 token 下降 61.1%。

小批 gate 全部通过，因此允许进入 30-50 个开发样本的扩大验证。扩大验证仍不得
读取 frozen OOS；若有效率低于 98%、focus 对齐不是 100%、交易样本不足，或收益、
PF、回撤、2 倍成本任一失败，则保持研究模式并停止 Static v3。

初次以 50 个时间层预检时，77 个候选 bar 因时间聚集仅覆盖 16 层，不满足 30-50
样本 gate，因此没有发起 provider 调用。扩大验证改用独立参数
`--research-static-candidates-v2-expansion`：它只允许 Static v3、development-only
和 30-50 个决策，将完整候选序列按 market time 排序后取等距候选分位中点。该方法
不看未来收益、不放宽 probe v2 条件，也不改变原分层 selector；仍需先做零调用预检
冻结实际 request ID，再按该数量设置真实调用硬上限。

### 2026-08-27 Static 候选聚焦 LLM v3 扩大结果

量化扩大预检在干净提交 `7cdfbfe` 上从相同 77 个候选 bar 中选出 50 个唯一 market
time，覆盖 6 个 symbol、23 个 long 和 27 个 short；provider 调用为 0。预检报告
`reports/vergex/static-focus-v3-quantile-50-preflight.json` 的 SHA256 为
`e91120443bbc2a8875c394a102e5569f25a960253ead2d1843fad0ec0ec270e5`。

同一提交上的 logout-safe 扩大作业随后完成 50 次新调用。报告
`reports/vergex/static-focus-v3-quantile-50.json` 的 SHA256 为
`ae552486331b58da0e3905495f216f846f4a36ddab5ecbc2c98ec7b7b8a09d8a`；50 条响应
cache 的 SHA256 为 `40ca12657d37c6741daeddf9b520ffadc30ef97b21bf85f478a0df6b8114f6df`。

- 模型为 `deepseek-v4-flash:cloud`、thinking disabled；50/50 响应有效，50/50
  `finish_reason=stop`，provider 错误 0，action symbol 与 focus symbol 50/50 对齐。
- 动作为 `watch` 40、`hold` 3、`open_long` 3、`open_short` 4；最终成交 6 笔，另有
  1 个 SOLUSDC 开仓因确定性风险预算被拒。胜率 33.33%，仅 2 笔盈利。
- 净收益 -9.1637，收益率 -0.0916%，PF 0.9236，最大回撤 0.7598%；2 倍成本压力
  收益率 -0.5418%。正收益、PF、2 倍成本和最少交易数 gate 均失败。
- 平均估算 prompt 3,665 tokens，最大 3,754；实际输入 104,498、输出 24,298、
  总计 128,796 tokens，均在预算内。
- 两批 cache 有一个完全相同的 prompt key，对应 request `14181`。7 样本批次返回
  `open_long`，50 样本批次返回 `watch`，说明该 Ollama Cloud 模型即使 temperature=0
  仍不能假定逐请求确定性；后续 LLM 策略 gate 必须增加重复调用一致性统计。

因此 Static v3 扩大验证失败并停止：不读取 frozen OOS，不进入持续模拟盘，也不根据
本次开发收益继续调 prompt 或候选阈值。v3 代码与报告作为研究证据保留；若以后重开，
应先设计跨时间簇的独立样本和重复一致性 gate，而不是继续消耗额度扩大同类候选。

### 2026-08-28 GLM 5.3 Flash 同样本对比

`.env` 切换到 `glm-5.3-flash:cloud` 后，新增
`--research-model-comparison` 作为显式隔离授权。该参数只允许 development-only
Static v3 candidate v2 研究；报告仍记录生产 `model_identity_gate.passed=false`，
staged 和 forward 的 DeepSeek 限制没有放宽。

第一轮复用与 DeepSeek 完全相同的 7 个 request ID，输出上限 4,096。报告
`reports/vergex/static-focus-v3-glm53-novel-7.json` 的 SHA256 为
`96542c3410d4257a9e4f62d8ab1048072f1d700cbb9413dbef48b847b14cd21d`；结果仅
1/7 有效，5 次 `finish_reason=length`，另 1 次 `stop` 缺少有效 telemetry。截断响应
均把约 11-13k 字符推理写入普通 content，说明 Ollama `think:false` 没有阻止该模型
长篇输出；总 token 为 36,399，未产生交易。

为排除单纯输出上限不足，又以 8,192 上限续跑同一 7 样本。最终报告
`reports/vergex/static-focus-v3-glm53-output8192-7.json` 的 SHA256 为
`008a48328c9b333ca9b7096d55bf2ba6244647a652e2f82fa95f501f645e0e49`；cache 的
SHA256 为 `5050899bec39becde6d68b02047b36baa4ae67b547620994e5a0d71ca8986a24`。

- 6/7 有效，仍有 1 次耗尽 8,192 completion tokens 后截断，未达到 98% gate。
- 总 token 51,946，是 DeepSeek 同 7 样本 18,691 的 2.78 倍；单次 completion 为
  2,710-8,192 tokens，显著高于现有预算目标。
- 有效动作为 `open_long` 2、`watch` 4；两笔成交全部止损，收益率 -0.3467%，PF 0，
  2 倍成本压力收益率 -0.4962%。小样本收益仅作兼容性诊断，不作模型能力排名。

因此 `glm-5.3-flash:cloud` 在当前 Ollama native tools 协议和 Static v3 prompt 下不
进入 50 样本扩大验证，也不允许用于 forward。若以后继续评估，应先开发该模型专用
的短输出/tool-only 适配并通过 schema 与 token gate，不能只继续提高输出上限。
