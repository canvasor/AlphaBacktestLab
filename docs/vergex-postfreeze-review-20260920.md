# 2026-09-20 post-freeze 损益归因与代码审阅

## 结论

本轮完成三份既有报告的只读归因及有限范围代码审阅。没有新增 LLM 调用，没有重新跑回测，没有读取源行情数据库，也没有修改冻结参数或原始报告。继续研究模式。

- **AI500 LLM 不是单纯被费用拖累。** 净亏 688.29，记录手续费 227.12、滑点 82.59；固定成交路径加回二者仍亏 378.58。四个等长时间段均亏。此观察不能证明换参数会改善。
- **HugeIncrease 的接近平本高度依赖不可验证退出。** 71 笔 data_gap_exit 净贡献 +475.39，其余 75 笔净贡献 -477.74。不能把断档平仓收益当作稳健证据。
- **AI500 代码并未胜出为合格策略。** 7 笔全部做空，净亏 101.15；交易太少，盈利门槛失败。
- 确认并修复一个文件路径隔离漏项；没有发现账本加总不一致或滑点重复扣除。对警告/挂单和覆盖率的审阅限制见下文。

## 证据与复现

源目录：`reports/vergex/post-freeze-20260914/`。

读取 `hugeincrease-code.json`、`ai500-code.json`、`ai500-llm.json`，生成独立归因：`attribution-20260920.json`。归因文件记录每份输入的 SHA-256、完整 symbol/方向/退出原因/退出日期/等长时间分段聚合、错误样本以及账本核对结果。

工具：`scripts/analyze_vergex_postfreeze_reports.py`。仅读取大小受限的 JSON 报告，不访问 SQLite 或 provider；拒绝覆盖已有归因文件。复现时指定一个尚不存在的输出路径：

```bash
.venv/bin/python scripts/analyze_vergex_postfreeze_reports.py \
  --report-dir reports/vergex/post-freeze-20260914 \
  --output /tmp/vergex-attribution-new.json
```

所有金额均为模拟账户报告的计价单位（初始权益 10000），不是实盘收益。按 trade leg 加总，并同时统计唯一 position_id；本轮三个账户均无拆分导致的 trade/position 数差异。

## 损益与成本

| 账本归因 | HugeIncrease 代码 | AI500 代码 | AI500 LLM |
|---|---:|---:|---:|
| 净损益 | -2.35 | -101.15 | -688.29 |
| 手续费 | 439.81 | 7.25 | 227.12 |
| 记录滑点 | 159.93 | 2.64 | 82.59 |
| 加回手续费、滑点的固定路径损益 | +597.38 | -91.26 | -378.58 |
| 再扣一份成本的固定路径损益 | -602.09 | -111.03 | -998.01 |

账户的 gross_pnl 来自已经含滑点的成交价，`net = gross - entry_fee - exit_fee`。上表成本敏感性固定原成交和决策路径，不是重新模拟零成本或双倍成本后产生的新交易路径。三份报告均核对 net、fees、slippage 和账户汇总一致。

## AI500 LLM 亏损分布

### 退出原因与方向

| 退出原因 | 笔数 | 净损益 |
|---|---:|---:|
| stop_loss | 56 | -1927.24 |
| take_profit | 14 | +1228.16 |
| model_close | 1 | -4.90 |
| data_gap_exit | 6 | +15.68 |

72 笔多单合计 -499.28，5 笔空单合计 -189.02。止损笔数占 56/77（72.73%），是账本的主要负贡献；这不是关于未来止损参数的优化建议。

最大净亏 symbol：PROMUSDT -216.98、FFUSDT -172.87、UAIUSDT -163.88、ETHFIUSDT -130.55、INJUSDT -104.75。盈利主要来自 MAGMAUSDT +87.71、BULLAUSDT +85.75、USELESSUSDT +54.89、BTWUSDT +52.56、HEMIUSDT +42.51。亏损跨多个 symbol，不是一个损失标的就能解释。

### 时间稳定性

按报告请求窗口等分为四段，以**退出时间**归属，不按交易数等分；精确 UTC 边界见归因 JSON。跨段持仓的全部损益归到退出段，这不是分段权益收益率。

| 段 | HugeIncrease 笔数/净损益 | AI500 代码笔数/净损益 | AI500 LLM 笔数/净损益 |
|---|---:|---:|---:|
| Q1 | 29 / +253.58 | 1 / -4.48 | 7 / -48.12 |
| Q2 | 39 / +272.86 | 3 / -35.52 | 24 / -330.77 |
| Q3 | 42 / -259.97 | 3 / -61.15 | 22 / -54.01 |
| Q4 | 36 / -268.81 | 0 / 0.00 | 24 / -255.40 |

HugeIncrease 窗口与 AI500 不同，因此三列 Q1 等标签不是相同日历区间。AI500 两账户窗口完全相同。

## HugeIncrease 的连续性问题

146 笔中 71 笔断档退出（48.63%），这些退出净贡献 +475.39；stop_loss 33 笔 -1271.75、take_profit 16 笔 +1028.41、model_close 26 笔 -234.39。后两时间段亏损，多单合计 +580.60、空单 -582.95。ONTUSDT 单标的净亏 -778.47，AKEUSDT 净盈 +348.16。

“其余交易净亏 -477.74”只是既有账本分组：不表示删除断档交易后重新运行仍会得到同样结果，其余退出价格也未经过独立外部验证。维持 `blocked_by_unverifiable_exits` 研究结论，不启动持续账户。

## 数据与响应错误：全量计数和样本必须区分

- AI500：4114 请求、26 解析失败。保存 26 条错误，完整覆盖本轮解析失败；其中 missing_current_price 20、invalid_ohlc_bounds 4、missing_forming_period 2。
- HugeIncrease：8861 请求、316 解析失败，但仅保存前 50 条；这 50 条为 invalid_market_value 24、invalid_ohlc_bounds 20、missing_symbols 6。不能外推为全部 316 条的比例。
- AI500 LLM：1629 次结果、30 次 invalid_responses，仅保存前 20 条错误。这 20 条包括 19 次 symbol_not_available、1 次 invalid_leverage；剩余 10 条的分类无法从该报告直接还原。
- LLM 错误保留上限见 `alpha_backtest_lab/vergex/llm.py` 的 `_record_error`；解析错误上限在 `counterfactual.py`。后续应先增加独立错误类别计数，再保留有限示例，以兼顾内存和可审计性。
- AI500 的 missing_current_price 必须针对原始请求进一步确认具体格式/内容。本次没有读取 SQLite，不能将这 20 条直接认定为无效源行情或 parser 缺陷。

## 代码审阅记录

范围：未提交的 post-freeze 入口、parser/执行拦截、比较脚本、后台控制器，并追踪相关 account/LLM 调用顺序。不是整个仓库的全面审计，也不是 Claude 审阅结果。

### 已修复：报告、缓存和输入路径未完全隔离

原 `resolve_postfreeze` 只检查 output 与部分输入的冲突。若 output 与一个尚不存在的 cache 路径相同，启动可成功，最后 JSON 报告会覆盖刚建立的 SQLite 缓存；若 cache 指向源数据库，还可能由 ReplayCache 尝试写入缓存表。

现在统一校验 output/cache/comparison_output 解析后的路径互不相同，且不与数据库、manifest、冻结报告、冻结候选、comparison_code_report 重合。符号链接别名通过 resolve 处理。覆盖缺省字段及冲突场景的测试已加入 `tests/test_vergex_postfreeze.py`。

本轮保存的实际路径互不相同，该修复不改变已有结果。保护仍非通用文件安全沙箱：未解决硬链接别名或并发创建的竞争，不支持并发写同一输出；继续遵守单任务独立路径要求。

### 下一次回放前的重点事项

1. **覆盖率诊断缺口。** `counterfactual.py` 会跳过未知 system prompt 版本；两个 runner 的 `_prompt_data_gate_for_window` 只以白名单版本为分母。可能出现部分新版本被跳过而已选版本 parse_ratio 仍通过。当前报告中两种已审查版本都纳入，已有代码/LLM 时间线一致；未来应增加未知版本和完整窗口覆盖检查，而不是自动扩充白名单。
2. **WARNING 与挂单时序需明确。** `counterfactual.py` 先 `account.advance`，再处理当前决策并拦截新 open/add；`account.py:_process_orders` 按已完成 K 线处理先前挂单，未接收当前 excluded 集合。因此新警告并不自动撤掉既有挂单。不能直接用当前警告追溯阻止更早 K 线成交，否则会引入时间穿越；需要有时间戳的规则和测试后另版验证，尚未量化本轮受影响交易数。
3. **LLM 错误语义需核对。** `llm.py` 将 excluded symbol 从 candidate_symbols 移除，并对整个响应逐 action 验证，任一错误使整条响应失效。一个针对 excluded、未持仓 symbol 的 watch/hold 也可能引发 symbol_not_available；当前错误样本不足以判定对应 action，应结合缓存/原始上下文核实。不得悄悄调整冻结工具协议来规避错误。
4. **输出完整性和预算耗尽。** 初始校验不等于最终原子防覆盖；写报告时可再启用 refuse_overwrite。max-decisions 可以截断窗口，provider budget 耗尽后 policy 可返回空动作继续走行情。未来报告应显式区分完整回放、预算截断及无调用继续推进。当前运行未报告预算耗尽，2044 决策低于 5000 上限。
5. **后台可观测性。** 当前控制器状态主要说明进程是否存在，不记录工作进程的最终退出码；成功需结合最终报告及日志检查。不要把 not-running 当成成功，也不要把长脚本完成前日志安静当成停止。缓存大小检查目前主要在运行前后，非逐调用实时硬上限。

上述待办不证明本轮亏损由实现错误导致。交易规则变化需单独版本和对照；原始历史结果继续保留。

## 验证与后续顺序

2026-09-20：归因账本守恒核对通过；140 项 Vergex 测试通过；`git diff --check` 通过。新增 `tests/test_vergex_attribution.py` 覆盖成本分解不重复扣滑点、等长退出时间段、账本不一致拒绝、部分退出不重复计 position。

下一步优先：补全不改交易规则的覆盖率/错误分类诊断，随后对 AI500 20 条缺价请求和已保存无效响应做有界只读核对；再决定是否有必要建立独立兼容修正版回放。HugeIncrease 继续暂停 LLM。不要依据这些已见数据改冻结参数后重新称其为 OOS。
