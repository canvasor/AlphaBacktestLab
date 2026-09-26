# AlphaBacktestLab 跨 session 接手文档

最后更新：2026-09-26 UTC。项目根目录：`/home/administrator/AlphaBacktestLab`。

这是当前 Vergex 研究工作的主接手入口。新 session 先读 `AGENTS.md` 和本文，再检查工作区及实际任务状态。旧文档的历史运行状态不能覆盖本文的最新结论；后续修改应同步更新本文。本文中的“完成”指已有代码或报告，“待做”是后续计划，不表示已运行。

## 0. 切换 session 时的最新状态（2026-09-26）

**用户最新决定：严格清洗过于苛刻，剩余样本缺乏研究意义；停止继续清洗与回测。** 原库、工具和结果保留，派生库不替代原库。下文“下一步”仅是历史建议，不能据此自动恢复任务。当前收尾是提交代码和文档，未推送远端；实际提交状态以 Git 为准。

后续用户要求删除无用清洗库，已删除 `reports/vergex/clean-continuity-20260926/clean-replay.sqlite`（约 127 MB）；不自动重新生成。下文清洗库的生成与校验描述均为删除前历史记录。原库及历史回测报告/LLM 缓存保留；审计索引、manifest 和小日志保留用于复核。清洗工具与索引文档此前已提交 `5a577bf`。

导航：[文档索引](README.md) · [本轮脚本说明](../scripts/README.md) · [清洗最终结论](vergex-clean-continuity-20260926.md)。

### 最新任务已完成：数据清洗与最长连续区间

用户要求排除新版本/不连续数据，寻找 AI500 与 HugeIncrease 最长连续段。已只读审计全量 44,045 条请求（AI500 10,357、HugeIncrease 33,688），源库约 8.38 GB，末日仍为 2026-09-12。原库保留，清洗结果另存。详见 [清洗报告](vergex-clean-continuity-20260926.md)。

目录 `reports/vergex/clean-continuity-20260926/`：权威报告 `audit-verified.json`、逐请求索引 `audit.rows.sqlite`、清洗库 `clean-replay.sqlite`（1214 条、约 127 MB）、清洗清单 `clean-replay.manifest.json`。旧 `audit.json` 的连续段受端点过滤错误影响，已修复并由 verified 文件替代，不用旧文件结论。审计任务 `continuity-clean-20260926`（历史 PID 2749160）和成功导出任务 `continuity-export-verified-20260926`（历史 PID 2749600）均再次查为 not-running，产物完整；日志均在 `logs/vergex_research_jobs/vergex_research_<任务名>.log`。失败的首个 export 已安全退出，不重启。使用 keyset batch=4、nice=10，零模型调用。

清洗口径：排除首次在 8 月 28 日起出现的新版；其余历史版本分别比较，单段 system prompt 一致，最大间隔 30 分钟、解析成功、无 WARNING、market time 不倒退，拒绝行直接切段。AI500 正常约 15 分钟，10 分钟仅作敏感性对照；tools/plain 交替保留而不当作新版。最长严格段 UTC：AI500 05-28 18:02:26 → 06-01 03:18:35（644 条，3 天 9 小时 16 分）；HugeIncrease 06-06 11:50:31 → 06-07 11:40:56（570 条，23 小时 50 分）。这是各自最长，不是共同窗口，也不是冻结候选的新 OOS。

验收：清洗库逐行复制一致、完整性检查通过；独立重读清洗库计算两 Agent 行摘要，与 manifest 精确一致。166 项 Vergex 测试通过。本轮脚本、测试、控制器、文档索引及停止决定一并纳入收尾提交，提交状态以 Git 为准。**请求连续仍不能保证持仓 symbol 行情连续**；两段都存在候选轮换和 symbol 缺席，未启动回测。持仓级覆盖核查仅保留为未来研究建议，不继续执行。

**有限回放和 price-quality-v1 代码对照均已完成；当前无需等待或重启任务。** 本次仅核对状态、整理交接，没有启动新回测或模型调用。第 7 节按历史阶段记录进展，其中早期“下一步”“尚未实施”已被后续完成记录取代；当前执行计划以本节为准。

- 已完成：显式时间窗与冻结契约、新 prompt 兼容、HugeIncrease 代码回放、AI500 代码/LLM 对照、损益归因、错误样本/缓存诊断、WARNING 时序测试、独立 price-quality-v1 实现及两个代码对照。
- 基线结果：HugeIncrease 收益 -0.0235%；AI500 代码 -1.0115%、LLM -6.8829%。v1 结果：HugeIncrease -0.4415%、断档退出 68 次（47.55%）；AI500 收益及 7 笔交易不变。均未通过研究门槛，不具备部署结论。
- 2026-09-26 新增完成：v1 契约审阅与 HugeIncrease 数据连续性/无效 OHLC 来源核查（零 LLM 调用、只读有界、未改库与历史报告），证据见 `docs/vergex-hugeincrease-continuity-20260926.md`。316 次解析失败已逐类溯源（坏 OHLC 行 168、零最小名义值 74、非标 symbol 标题 34、fallback 38、缺 forming 2）；断档退出仍 68/143（47.55%），维持 `blocked_by_unverifiable_exits` 结论，未过门槛。
- 今天实际复核：基线四份最终报告、归因报告、错误审计报告、LLM 缓存，以及 v1 两份代码报告和比较报告均存在；两个 v1 控制器与 AI500 LLM 控制器均为 `not-running`。这是指定任务状态核对，不是机器全部进程审计；未重查数据库覆盖范围或报告内容哈希。
- 本次独立复核时开发已提交至 `08df561`（Vergex post-freeze replay, price-quality-v1, and continuity diagnostics），检查开始时 `git status --short` 为空。下文“尚未提交”为历史阶段记录。本次复核仅更新本文，形成新的未提交文档改动；未核验远端推送或报告/数据库备份。
- 最近测试证据（2026-09-26 重跑）：161 项全量 Vergex 测试通过（`python -m unittest discover -s tests -p 'test_vergex*.py'`，0.4s），`git diff --check` 通过。含新增比较测试与 price-quality 专项测试在内的一次性全量运行。
- 环境仍有 `bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`；本次更新已有文件的 apply_patch 也失败，需使用经审批的沙箱外写入。不要把工具故障当作代码回归。

### 独立完成情况复核（2026-09-26）

- 实际重跑全部 Vergex 测试：161 项通过（0.423s）。抽查 v1 的行情过滤、历史成交后撤单顺序与专用比较契约，代码实现存在；这不是全仓逐行审计或实盘验收。
- 实际读取基线四份最终报告及 v1 三份报告。连续性诊断文档引用的 HugeIncrease 基线、v1、比较报告三个 SHA-256 均与文件一致。两个 v1 任务及 AI500 LLM 控制器均为 `not-running`。
- 有限回放与 v1 开发完成可以确认；研究结果仍不合格：HugeIncrease v1 收益 -0.4415%、68/143 次断档退出；AI500 代码 -1.0115%、LLM -6.8829%。报告均禁止部署。
- 连续性文档已记录 P0-1/P0-2/P0-3 完成。但本次没有重新扫描源库或复算其逐笔关联与冲突统计，因此这些细项仍是既有诊断结论，不能表述为本次独立复现。文档中的“执行面影响有限”等解释不构成策略可部署证据。
- 当前不再自动重复第 2、3 项。下一步若要求独立诊断验收，应先检查逐笔关联、统计脚本/机器可读产物是否持久保存并可复现，再按只读有界方式核对；如要推进策略研究，须另立新数据窗口或新候选，仍保留冻结结果。

### 历史接手计划（第 2、3 项现已完成，不再重复执行）

1. 先读 `AGENTS.md`、本文及 `docs/vergex-price-quality-v1.md`；执行 `git status --short` 保留未提交内容，按第 6 节和下方命令核查指定任务状态。不要重复运行已完成批次。
2. 审阅 v1 执行契约、专用比较工具与现有证据。默认仍为 legacy；v1 仅启用在独立代码研究。尤其核对历史 K 线成交与当前 WARNING 生效顺序、可靠报价时钟和挂单撤销证据。
3. 下一项实质研究是 HugeIncrease 数据连续性与无效 OHLC 来源核查。先从 v1 报告的 `parse_error_counts`、断档退出交易和已有错误审计入手，再按需有界只读检索源请求。v1 已有完整解析失败计数：invalid_ohlc_bounds 168、invalid_market_value 74、stale_price_fallback 38、missing_symbols 34、missing_forming_period 2（合计 316）。需区分源数据异常、解析拒绝与实际缺失执行 K 线，不能简单将其认定为同一个原因。
4. 诊断产物保存到独立新文件，记录输入报告 SHA、查询范围/上限、样本是否截断及结论限制，更新本文。验收重点是解释断档/无效 OHLC 的证据与尚未解决的问题，不放宽校验或调参求过关。若预计超过 10 分钟，先检查资源，使用后台控制器、单任务 nice=10，并验证日志进展。
5. 暂不启动新付费 LLM 对照、持续模拟盘或部署。AI500 模型仍固定 `deepseek-v4-flash:cloud`；HugeIncrease LLM 继续暂停。新窗口或策略假设需独立契约、预算和未见数据依据；旧响应重建严格 cache-only，miss 即停。

v1 状态命令（其历史 PID、日志和报告见第 7 节第四轮）：

```bash
.venv/bin/python scripts/run_vergex_research_job.py status --name hugeincrease-quality-v1-20260920
.venv/bin/python scripts/run_vergex_research_job.py status --name ai500-quality-v1-20260920
```

### 实现与审阅入口

- 窗口、冻结与报告隔离：`alpha_backtest_lab/vergex/postfreeze.py`、`configs/vergex/post-freeze-20260914.json`、两个 backtest runner 和两个 job controller。
- 价格/时序/诊断：`alpha_backtest_lab/vergex/{parser,account,counterfactual,llm,price_quality}.py`；`scripts/compare_vergex_reports.py` 与 `scripts/compare_vergex_price_quality.py`。
- 独立诊断脚本：`scripts/analyze_vergex_postfreeze_reports.py`、`scripts/audit_vergex_saved_errors.py`。
- 新增测试：`tests/test_vergex_{postfreeze,attribution,diagnostics,warning_timing,price_quality}.py`。花括号仅为文件组简写。
- 阅读顺序：本文 → [v1 契约与对照](vergex-price-quality-v1.md) → [时序验证](vergex-warning-timing-20260920.md) → [错误诊断](vergex-diagnostics-20260920.md) → [报告归因](vergex-postfreeze-review-20260920.md)。`docs/vergex-focus-candidates.md` 和 `handoff-2026-09-14.md` 用于历史背景，不能覆盖本文当前状态。

## 1. 项目背景与目标

AlphaBacktestLab 是独立的 AI 交易实验项目，支持平台请求/提示词/行情采集、只读回放、策略回测和代码/LLM 反事实比较。采集代理提供 OpenAI 兼容接口；常规 capture 返回确定性安全响应，不消耗上游模型 token。Vergex Agent 名称与模型名称是不同身份。

仓库还包含 NOFX、其他 Vergex Agent、采集服务和历史研究，但当前工作只聚焦 `ai500` 和 `hugeincrease`。当前目标是验证冻结候选在新增、未用于选参的数据上的表现，而不是追求开发期高收益。使用同一请求时间线、独立账户、费用/滑点及双倍成本压力测试，检查收益、回撤、响应有效率和行情连续性，保留可复核证据。

长期方向包括实盘信号生成；它不是当前已授权执行目标。本轮始终保持研究模式，不启动持续模拟盘，不自动部署。

## 2. 用户需求、范围和运行约束

- 先 HugeIncrease 冻结代码回放，再 AI500 冻结代码与 LLM 同窗比较。此顺序已完成。
- AI500 模型固定 `deepseek-v4-flash:cloud`，保留冻结 strategy v2 / tools v2；HugeIncrease LLM 暂停。
- `Nexus`、`highoi`、`static` 暂停新增研究；保留其代码、测试、报告，不删除、不改写历史结论。
- 新数据必须显式指定起止时间，有限批量运行；新报告独立保存。不得覆盖冻结报告或据本轮结果回改冻结参数。
- SQLite 只读/query-only、keyset 分批读取；请求体 batch 默认 4、上限 8，不把整库加载进内存。缺失行情不做外部回填，不通过放宽 OHLC 校验美化结果。
- 单任务、低优先级运行；后台控制器使用 nice=10。过去资源约 3.1 GiB 可用内存、18 GiB 可用磁盘，仅是旧观察，启动新任务前重新检查。
- 预计超过 10 分钟的任务必须 logout-safe。使用仓库 start/status/stop 控制器，提供任务名、PID、日志和报告路径，启动后确认进程存在及日志/缓存推进。
- SSH/session 中断不等于任务停止。先查控制器及记录 PID，避免重复启动；旧 PID 只用于历史定位，不能直接据此杀进程。
- 用户已授权推荐方案下的常规中间步骤。不要反复询问已授权操作；实际环境要求的沙箱提权仍须通过审批机制。新增费用任务不能仅因阅读本文就自动启动。
- 用户希望工作可由 Claude Opus 4.6 审阅；本轮尚未有该审阅结果，也未委派其他 agent。

## 3. 已完成工作与实现位置

| 工作 | 状态与代码位置 |
|---|---|
| 有限 post-freeze 入口 | `scripts/run_vergex_code_backtest.py`、`scripts/run_vergex_llm_backtest.py` 新增 `--post-freeze-start`、`--post-freeze-end`、`--post-freeze-manifest`；end 排他 |
| 窗口/冻结契约校验 | `alpha_backtest_lab/vergex/postfreeze.py` 校验时间、独立输出、manifest、冻结报告 SHA、AI500 候选 SHA 和运行参数；强制研究模式 |
| 新版 prompt 白名单 | `configs/vergex/post-freeze-20260914.json` 独立记录，不扩写历史 OOS 白名单 |
| 价格警告兼容 | `alpha_backtest_lab/vergex/parser.py` 读取 overview 价格和 WARNING，禁止缺失 overview 时回退取 forming price，警告 symbol 纳入 excluded |
| 执行端拦截 | `alpha_backtest_lab/vergex/counterfactual.py` 拦截 excluded symbol 的 open_long/open_short/add_position，并记录价格警告计数 |
| 后台控制器 | `scripts/run_vergex_research_job.py`、`scripts/run_vergex_llm_job.py` 低优先级运行；LLM 启动存活检查、报告/缓存路径输出 |
| 自动比较 | LLM runner 的 `--comparison-code-report`、`--comparison-output`；`scripts/compare_vergex_reports.py` 校验窗口、数据库元数据、白名单、冻结参数、时间线和数据计数 |
| 回归测试 | `tests/test_vergex_postfreeze.py` 覆盖窗口隔离、拒绝覆盖、价格警告及比较研究门禁；既有 Vergex 测试也已运行 |

2026-08-28 新旧 system prompt 的实际差异仅为中文输出要求扩展，策略/风险文本不变。但 user prompt 的价格行新增 stale/degraded 警告。旧解析器可能跳过带警告的价格行，取到后续 forming price；本轮修复此问题。该修复影响新回放行为，历史报告不重写。

AI500 当前默认工具协议原为 v3，冻结候选为 v2。预检曾正确拒绝不一致；现在从 SHA 校验后的候选读取 v2 协议。AI500 参数：估计输入 token 上限 15000、输出 token 上限 2048、thinking disabled、recent decision bars=6、决策上限 5000、网络调用上限 5000。最后两个是本轮预算，不等于实际调用量。

验证记录：2026-09-14，137 项 Vergex 测试通过，`git diff --check` 通过。2026-09-20 后续已完成报告归因、路径隔离修复和 140 项测试；未重新跑回测，详见第 7 节。工作区含本轮未提交代码/配置/测试和文档，不能当成干净基线，也不能 reset/clean 丢弃。

## 4. 数据边界与冻结依据

数据库：`alpha_backtest_lab.sqlite`。上次检查为替换后的 AI500/HugeIncrease 两 Agent 数据，末日 2026-09-12。截至本次 2026-09-26 交接，没有重新全库核验，不能把交接日期当成数据截止日期。

| 候选 | 本轮窗口（UTC，左闭右开） | 冻结依据 |
|---|---|---|
| HugeIncrease 代码 | `[2026-08-28T00:00:00Z, 2026-09-13T00:00:00Z)` | 保守采用 8 月 28 日研究收敛日期；参数来自 `reports/vergex/hugeincrease-walkforward.json` |
| AI500 代码/LLM | `[2026-08-21T14:10:04Z, 2026-09-13T00:00:00Z)` | 沿用旧前向契约起点；代码参数来自 `reports/vergex/ai500-walkforward.json`；LLM 候选为 `reports/vergex/ai500-llm-v2-development.json` |

AI500 候选 SHA-256：`8b997ea06af1ab1a6782286634dc120d5c25feff23f094d1c20bc46e77ae9585`。各 walk-forward SHA 和新增允许版本以独立 manifest 为准。

数据库替换后，旧 OOS 的请求数及首尾 ID 通过边界匹配，loader 标记为 `append_only_oos_boundary`。这不是全量内容哈希一致性证明，不能宣称所有旧记录内容未变。

## 5. 基线回放结果：已完成（v1 最新结果见第 0、7 节）

2026-09-15 已确认正常结束、比较报告生成；2026-09-20 再次复核 LLM 控制器 `not-running`，四份最终报告均存在。本轮不需要继续等待或重启。

| 指标 | HugeIncrease 代码 | AI500 代码 | AI500 LLM |
|---|---:|---:|---:|
| 请求数 | 8861 | 4114 | 4114 |
| 解析成功数 | 8545 | 4088 | 4088 |
| 解析率 | 96.43% | 99.37% | 99.37% |
| 交易数 | 146 | 7 | 77 |
| 收益 | -0.0235% | -1.0115% | -6.8829% |
| Profit Factor | 0.9987 | 0.1241 | 0.6516 |
| 最大回撤 | 7.0892% | 1.3815% | 9.2414% |
| 双倍成本收益 | -6.0209% | -1.1103% | -9.9801% |
| 数据断档退出 | 71（48.63%） | 0 | 6（7.79%） |

AI500 LLM：2044 个决策请求，415 次 warmup skip，1629 次 provider 调用/结果；1599 个有效响应、30 个无效响应，有效率 98.16%。响应有效不代表策略盈利。

比较报告通过相同冻结契约、请求时间线、决策数和独立账户检查。AI500 LLM 本窗口亏损及回撤均大于代码；代码只有 7 笔，不能据此认定代码候选已稳健。两者收益/成本等门槛失败，无 eligible candidate，winner=null，deployment_allowed=false。

HugeIncrease 仍受不可验证退出阻塞：断档退出占 48.63%，远高于 10% 诊断阈值，且双倍成本亏损。错误样本包括 missing_symbols、invalid_market_value、invalid_ohlc_bounds；这是报告保留的有限错误样本，不是全部错误分类统计。不要为了通过门槛直接放宽解析。

历史开发期 AI500 LLM 曾收益约 +12.11%，但利润高度集中于 LABUSDT，不能替代本轮亏损的新数据证据。历史 HugeIncrease 高 PF 也受大量断档退出影响。完整历史背景见 `docs/vergex-focus-candidates.md`，其历史章节不是当前执行指令。

## 6. 报告、缓存与任务索引

最终目录：`reports/vergex/post-freeze-20260914/`。

- `hugeincrease-code.json`：HugeIncrease 最终代码报告。
- `ai500-code.json`：AI500 最终代码报告。
- `ai500-llm-preflight.json`：无调用预检记录，不是最终结果。
- `ai500-llm.json`：AI500 最终 LLM 报告。
- `ai500-comparison.json`：AI500 最终同窗比较报告。
- `ai500-llm-cache.sqlite`：本轮模型响应缓存，保留用于复现，不要删除。

| 历史任务名 | 历史 PID | 任务记录/日志前缀 |
|---|---:|---|
| `hugeincrease-postfreeze-20260914` | 2648873 | `logs/vergex_research_jobs/vergex_research_hugeincrease-postfreeze-20260914` |
| `ai500-code-postfreeze-20260914` | 2649158 | `logs/vergex_research_jobs/vergex_research_ai500-code-postfreeze-20260914` |
| `ai500-llm-postfreeze-20260914` | 2649404 | `logs/vergex_llm_jobs/vergex_llm_ai500-llm-postfreeze-20260914` |

各前缀加 `.json` 为元数据（含完整实际命令），加 `.log` 为日志。这三个任务均已完成；2026-09-20 只对 LLM 控制器再查了实时状态，不代表审计过机器全部其他进程。

只读检查命令（在项目根目录）：

```bash
git status --short
.venv/bin/python scripts/run_vergex_llm_job.py status --name ai500-llm-postfreeze-20260914
.venv/bin/python scripts/run_vergex_research_job.py status --name hugeincrease-postfreeze-20260914
.venv/bin/python scripts/run_vergex_research_job.py status --name ai500-code-postfreeze-20260914
```

控制器 `not-running` 返回非零码是正常语义，需结合最终报告和日志判断是否完成。不要把 exit code 1 一概当作回测失败。

必要验证命令：

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_vergex*.py'
git diff --check
```

历史报告/缓存可能受 `.gitignore` 排除；本地存在不等于已提交或已在远端备份。切换同一机器的 session 可直接读取；迁移机器前另行检查数据库、报告、缓存和未提交文件的备份。

## 7. 分阶段历史进度（当前待办以第 0 节为准）

已完成第一轮报告归因和有限代码审阅，详见 [归因与审阅记录](vergex-postfreeze-review-20260920.md)。机器可读证据：`reports/vergex/post-freeze-20260914/attribution-20260920.json`，工具：`scripts/analyze_vergex_postfreeze_reports.py`。没有新增 LLM 调用、没有重新回测或读取源数据库。

AI500 LLM 四个等长退出时间段均亏，固定成交路径加回费用/滑点仍亏 378.58。HugeIncrease 断档退出合计 +475.39，其余退出 -477.74，仅为账本分组，不是删除断档后的回测结果。完整错误分类受样本截断限制。

已修复 post-freeze output/cache/comparison 与输入路径的隔离漏项；不改变交易规则和历史结果。2026-09-20 更新验证为 140 项 Vergex 测试通过、git diff --check 通过，三份账本守恒检查通过。新增归因工具/测试/审阅文档仍未提交。

下一步优先补全未知版本/窗口覆盖和全量错误分类计数，再对 AI500 20 条 missing_current_price 原始请求及无效响应做有界核对。WARNING 对已有挂单的时间语义待审；不可直接用当前警告追溯更早成交。具体发现、证据限制和待办顺序见审阅文档。不要重复执行已完成回放。

### 第二轮更新：覆盖率与错误源核对已完成

详见 [第二轮诊断记录](vergex-diagnostics-20260920.md)。新增证据 `reports/vergex/post-freeze-20260914/error-audit-20260920.json`，工具 `scripts/audit_vergex_saved_errors.py`。只读逐主键检查 39 条错误样本、keyset 每批 4 条核对 1629 条缓存，零 LLM 调用、未回放账户。

20 条 missing_current_price 均有 kline_close_fallback 非实时价格注释；现单独分类 stale_price_fallback，仍跳过以保持交易行为。19 条 symbol_not_available 样本中，17 条 symbol 不在源行情列表，2 条带 WARNING。缓存语法失败 2 条，其余历史无效原因涉及上下文；缓存没有 request ID/prompt，不能猜测逐条映射。

代码/LLM 的 post-freeze 门禁已增加未知版本、窗口源耗尽/计数一致、provider 预算未耗尽检查；新增完整 parse_error_counts 和可保存/恢复的 LLM error_code_*，保留有限错误示例。146 项 Vergex 测试通过，git diff --check 通过。补丁尚未提交，历史参数/结果保持不变。

下一步转为 WARNING/非实时价格对已有挂单和持仓的时间语义验证，及未来请求与缓存关联审计设计。若重建历史无效 action，必须 cache-only 且 miss 即停，不自动新增网络请求。本轮未接纳回退价格为实时行情。

### 第三轮更新：警告/挂单/持仓时序已验证

详见 [第三轮时序记录](vergex-warning-timing-20260920.md)，新增 `tests/test_vergex_warning_timing.py` 七项测试。153 项 Vergex 测试通过，git diff --check 通过。没有修改交易实现、数据库、冻结参数或历史报告，没有模型调用或真实数据回放。

确认：当前警告不追溯取消更早成交；合法平仓、减仓、止损仍执行，新 add 被拒绝。但警告前未成交的开仓单不自动撤销，后来仍可能成交；显式 cancel 可阻止。WARNING 价格仍更新 mark 和最近价格时间，不能称为全链路降级行情隔离。stale_price_fallback 整条解析拒绝时不推进账户，后续合法快照可补到历史 K 线；未量化旧报告受影响交易数。

下一步优先建立独立、版本化的价格质量执行契约：不回改早先成交，警告生效后取消剩余开/加仓挂单，保留减仓保护，分离请求时间与可靠价格/执行K线时间；细则和合成测试在第三轮文档中。此新契约尚未实施或启用，会改变交易路径，需独立结果，不能静默替代冻结回放。若进行旧响应重建，继续严格 cache-only、miss 即停。

### 第四轮更新：price-quality-v1 实现和代码对照已全部完成

用户已授权独立价格质量契约与 HugeIncrease→AI500 代码对照。实现和结果详见 [price-quality-v1 文档](vergex-price-quality-v1.md)。显式开关 `--price-quality-policy price-quality-v1` 只在 focused post-freeze 代码研究启用，默认 legacy 不变；旧报价警告不回改已发生成交，取消剩余开/加仓挂单，保留减仓保护，降级 mark 不刷新正常报价时间，迟到 K 线不倒退价格时间。非实时 fallback 仍拒绝。

新报告目录 `reports/vergex/price-quality-v1-20260920/`，两个代码报告及 `comparison.json` 均已生成。HugeIncrease 任务 `hugeincrease-quality-v1-20260920` / 历史 PID 2694660，AI500 任务 `ai500-quality-v1-20260920` / 历史 PID 2695523，均已确认结束；日志和完整命令在 `logs/vergex_research_jobs/vergex_research_<任务名>.log/.json`。没有新 LLM 任务。

HugeIncrease：143 笔，收益 -0.4415%，回撤 7.1855%，双倍成本 -6.4036%，68 次断档退出（47.55%）；取消 9 个旧开仓单、忽略 514 次降级 mark。AI500：7 笔，收益仍 -1.0115%，完整交易列表与 legacy 相同，回撤从 1.3815% 降至 1.2394%，忽略 464 次降级 mark。两者仍未过研究门槛。

专用比较确认旧/新请求时间线、窗口和冻结参数一致，仅作已见数据的兼容性诊断，不是新 OOS。普通代码/LLM 比较拒绝不同价格质量契约。159 项全量测试通过，随后新增两个比较测试，8 项专项测试通过；diff 格式检查通过。改动尚未提交，历史报告未覆盖。

下一步：审阅 v1 契约/证据，优先核对 HugeIncrease 连续性与无效 OHLC 的来源；不因 v1 完成自动启动付费 LLM 对照或持续模拟盘。此前“第三轮尚未实现”的叙述仅是历史阶段记录，以本节为准。

### 第五轮更新：v1 审阅与 HugeIncrease 连续性核查已完成（2026-09-26）

详见 [连续性核查记录](vergex-hugeincrease-continuity-20260926.md)。v1 契约审阅确认引擎先结算历史 K 线再取消未成交挂单、无前视；比较工具拒绝跨契约/部署选择。有界只读源核查（单主键 fetch、小范围聚合、nice=10，零 LLM 调用）确认：168 invalid_ohlc_bounds 为源坏 OHLC 行且跨请求持久（如 CYSUSDT/1h `H<O`、PROMPTUSDT/15m `L>min(O,H,C)`，均超 0.5% 容差）；74 invalid_market_value 来自零最小名义值（ZKUSDT/DOGSUSDT/BICOUSDT，窗口内 76 条）；34 missing_symbols 与空候选精确对应（14 条中文 `龙虾USDT`、20 条单字符基底如 4USDT）；38 stale_price_fallback 整条拒绝。68 笔断档退出（执行周期 5m、阈值 30 分钟）分散全窗口、非末端堆积；MAGMAUSDT 反例证明 symbol 未消失亦可断档；请求失败率 3.57% 不能直接解释 47.55% 断档占比，两者不等同。`market_conflicting_candles=25903` 与坏行持久一致，首见保留、不覆盖。维持 `blocked_by_unverifiable_exits`，未过门槛。2026-09-26 后续完成 P0-2：真实解析器重跑窗口 8861 条（只读有界，分类计数与报告 316 精确一致），定位 2 笔 `missing_forming_period` 为请求 143443/143444（2026-09-02T01:39:26Z，HEMIUSDT/15m，全文 6 个 section 均无 forming 块，源模板缺失）；同批 40 条无 forming 请求分类为 38 fallback + 2 缺 forming，与报告计数一致。P0-1（2026-09-26 同日完成）：单遍只读重解析 8861 条 + 逐笔复刻引擎时钟，68 笔 proximate 触发为缺席 61、WARNING 无新 bar 3、整条解析失败 4（PnL +287.84/+78.52/+64.32，合计 +430.69，账本分组）；间隔 2100s/1801s 由 30 分钟阈值 + 5 分钟请求节拍解释；4 笔长间隔由解析失败冻结时钟解释；68/68 退出时刻请求均不含该 symbol。主因是候选轮换，维持 `blocked_by_unverifiable_exits`。P0-3（2026-09-26 同日完成）：单遍重解析复核计数器精确一致；25903 冲突中 25879 涉价格、24 纯量，<1% 占 97.4%，≥1% 仅 676 笔；5m 执行相关 1416 笔（5.5%）；回放首见保留、不覆盖，执行面影响有限。P0-1/P0-2/P0-3 全部闭环：断档主因候选轮换、解析失败为次因、K 线修订多为小幅重报。维持 `blocked_by_unverifiable_exits`，未过门槛。历史报告/参数/未提交改动均保留，未启动新任务。

### 长期计划与本轮状态


1. **归因本轮失败（首轮已完成），不重复花费模型额度。** 读取既有 trade/policy/data 记录，按时间段、symbol、退出原因分解 AI500 LLM 损益、费用、断档和无效响应；分析 HugeIncrease 71 笔断档退出及解析失败分布。新增归因报告写到新文件，保留原始证据。
2. **审阅本轮未提交补丁（首轮已完成，仍有专项待核对）。** 检查 post-freeze 校验、SHA 绑定、模型/tools v2 继承、价格警告对开/加/减仓及待成交订单的语义、比较契约、后台恢复和输出隔离；这些是待审阅项目，不代表已有确定缺陷。相关变更后运行必要测试。保留可供 Claude 审阅的 diff，不擅自提交/推送或删除工作区改动。
3. **数据质量解释优先。** HugeIncrease 的不可验证退出需降到诊断阈值以下才可重新评估；边界一致性与内容一致性要分别说明。若需要数据库分析，用有界只读 keyset；长分析任务也要后台运行。
4. **有新数据后再准备新有限窗口。** 先查真实覆盖范围、旧边界、prompt 版本及格式。白名单必须经审查，不能自动接纳任意新版本。明确新 start/end、预算、新 job name 和独立 output/cache；先 preflight，再按单任务顺序执行。旧窗口终点只是请求过滤边界，不代表之后已有数据。
5. **若形成新策略假设，另立开发候选。** 不对这次已观察到的 post-freeze 数据调参后再称其为未见样本；新候选需独立版本和后续未见验证窗口。当前没有已批准的新参数方案、部署方案或新增模型扩量计划。

默认下一步以本节最新“第四轮更新”为准；若用户只问状态，就报告已完成，不启动新回测。用户要求更换研究方向时以新指令为准。

## 8. 新任务复现与恢复注意事项

具体历史命令优先读取任务 metadata，避免手工遗漏 tools v2、token 参数、窗口或比较参数。不能原样重跑已经产出最终报告的任务：post-freeze 入口拒绝已有 output，这是有意保护。

准备新批次时：代码用 `scripts/run_vergex_research_job.py start --script code-backtest`；LLM 用 `scripts/run_vergex_llm_job.py start`，通过 `--` 传递 runner 参数。LLM 必须显式 `--execute-llm`、`--cache`、`--output`；比较需 `--comparison-code-report` 和 `--comparison-output` 成对传入。代码与 LLM 的 max-decisions 等比较字段需一致。

若未来任务中断，先确认确实停止。仅在最终输出尚未生成且冻结配置/代码仍匹配时，才能用同参数和同缓存恢复重建账户；不要覆盖已完成报告。缓存重建不等于完整进程状态 checkpoint。

`.env` 中运行所需变量为 `LLM_OLLAMA_BASE`、`LLM_OLLAMA_KEY`、`LLM_OLLAMA_MODEL`；不要把密钥写进文档、日志或对话。AI500 post-freeze 会强制检查精确模型名。

## 9. 环境问题与接手方式

截至 2026-09-26，普通沙箱命令仍可能报：`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`。部分已批准读命令可运行。此前 apply_patch 新建文件曾成功，但更新已有文件及提权 apply_patch 仍失败；经用户审批的沙箱外 Python 普通文件写入成功完成开发。这是工具环境问题，不是项目测试失败。

先尝试正常工具；遇到实际沙箱失败按环境规则申请相应命令提权，不规避审批、不改机器网络/服务配置。无需为本项目工作重启机器或其他服务。若所有写入路径再度失败，明确记录未落地内容，不声称已修改。

新 session 可以直接发送：

> 请接手 `/home/administrator/AlphaBacktestLab`，先读 `AGENTS.md` 和 `docs/session-handoff.md`。AI500/HugeIncrease 有限回放、归因诊断和 price-quality-v1 代码对照均已完成，结果未通过研究门槛。保留冻结参数、历史报告及未提交改动，按本文第 0 节继续：先审阅 v1 证据，再核查 HugeIncrease 数据连续性与无效 OHLC 来源。不要重复回测，不新增付费 LLM 调用，不启动持续模拟盘。

以后每轮结束更新本文的日期、完成/待做项、实际任务状态、报告路径、测试记录和阻塞；历史明细保留在旧交接或研究文档，避免多份互相冲突的“当前状态”。
