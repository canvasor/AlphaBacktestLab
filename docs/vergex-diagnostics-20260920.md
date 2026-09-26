# 2026-09-20 第二轮：覆盖率诊断与源请求核对

## 完成范围

本轮新增诊断及测试，按主键只读核对 39 条既有错误样本，每批 4 条 keyset 扫描 1629 条现有 LLM 缓存。没有调用模型、没有账户回放、没有修改源数据库或历史报告，继续研究模式。

证据：`reports/vergex/post-freeze-20260914/error-audit-20260920.json`。工具：`scripts/audit_vergex_saved_errors.py`；源请求读取上限 70，缓存扫描上限 5000，SQLite 使用 mode=ro/query_only。结果包括源报告 SHA、请求 ID、user prompt SHA、被核对的 overview 价格行及明确的证据限制；不保存密钥或完整账户 prompt。

## 1. AI500 的 20 条缺价错误实际是什么

20/20 条请求都有 overview 价格，都带如下格式：

```text
- Current Price: 0.0728 (note: not a live price — source kline_close_fallback, up to one interval stale; treat with lower confidence)
```

涉及 TUTUSDT、BTCUSDT、USELESSUSDT、ETHFIUSDT。旧正则只接受裸价格或 WARNING 后缀，因此将这些非实时回退价归为 missing_current_price。这是格式不兼容，不能称为源记录中没有价格。

已增加 `stale_price_fallback` 专门诊断，继续抛出解析异常并跳过，保持已有接受/拒绝行为。没有将回退价当实时 mark，也没有放宽 OHLC、forming-period 校验。历史报告中的 20 条错误名不重写。

若后续接纳此类数据，需先明确回退价的时间、mark/信号用途及持仓处理规则，并以独立兼容版本验证；当前补丁只改错误解释，不改变交易路径。

## 2. 无效模型响应核对

AI500 历史报告共 30 个无效响应，但只保存前 20 个错误样本，其中 19 个 symbol_not_available、1 个 invalid_leverage。

逐个查找这 19 个 symbol_not_available 对应源请求：

- 17 个 symbol 不在当时 `Market Data` 候选列表。
- 2 个 symbol 仍在列表，但 overview 带 WARNING。至少包括 request 126349 的 HEMIUSDT，价格行明确禁止开/加仓。

这说明不能将 19 个错误全部归因于新增 WARNING 兼容逻辑。源请求的账户状态也不是反事实账户状态；本轮没有复建反事实持仓，不能据此推断 action 是 watch、hold 还是 open。

对全部 1629 条缓存内容做 managed-risk **语法**解析：1627 条通过，2 条失败（invalid_leverage 1、invalid_json 1）。这不等于运行时只有 2 个无效响应：候选、持仓、动作数量和 managed-risk 校验在语法解析后执行。

缓存表只保存 cache_key/content/usage_json/created_at，没有 request ID 或请求 prompt。没有按时间顺序猜测对应关系，也没有把缓存语法错误强行关联到某个历史 request。其余错误精确 action 的还原，需要经过验证的 cache-only 账户重建或更完整的未来审计记录；本轮未实施。

## 3. 新增覆盖率与错误分类诊断

### post-freeze 门禁

代码和 LLM runner 在回放开始前用既有时间索引获取窗口内 request_count；引擎用迭代器自然耗尽标志区分正常读完与 max-decisions break。新 `postfreeze_data_gate` 要求：

1. 所有观察到的 system prompt 版本均在显式白名单内，包括解析失败请求的版本。
2. 请求流自然耗尽且 requests_seen 与开始时计数相等。
3. policy 未记录 provider_budget_exhausted。
4. 原有解析率、请求存在等条件仍须通过。

原来只统计白名单版本的 parse_ratio 不再能掩盖未知版本被跳过。即使代码/LLM 两者都截断到同一时间线，新窗口覆盖检查也会独立失败。覆盖信息保存在 gate 的 coverage 字段；未知版本不会自动进入白名单。

此检查只表示已读完开始时数据库中该窗口的请求，不证明数据库内容完全不可变、日历窗口每一时刻都有数据或行情连续。若运行时新增记录导致数量不符，门禁保守失败。冻结 OOS 的历史门禁逻辑不追溯修改。

### 全量分类、有限示例

- counterfactual 新增 `parse_error_counts`，不受前 50 条 errors 示例上限影响。
- LLM `_record_error` 新增 `error_code_*` 计数，结构化动作错误用错误码，其他异常用类名，不把完整动态错误字符串当 key。计数使用已有可保存/恢复的 counter 状态；示例仍最多 20 条。
- 分类统计包括 `_record_error` 收到的预算异常等，不能把所有 error_code 简单相加当作 invalid_responses。旧缓存/报告不会自动补齐缺失计数。

## 4. 验证及剩余工作

146 项 Vergex 测试通过，git diff --check 通过。新增测试覆盖：未知版本同时解析失败时仍被拦截、请求计数/耗尽/预算检查相互独立、非实时回退价专门分类、超过样本上限仍完整计数、max-decisions 不误报耗尽、LLM 分类计数状态保存恢复。

交易策略、冻结参数、模型、tools v2 与原始报告未改变。没有重新生成旧回测收益，诊断补丁不使之前不合格结果变成合格。

剩余优先项：

1. 明确定义 WARNING 与非实时价格对已有挂单/持仓的时间语义，增加针对历史 K 线与当前警告时序的测试，避免用当前信息追溯取消先前成交。
2. 在以后获准的新批次中保存可关联 request ID、缓存键和动作验证类别的有限审计信息，避免只能从 20 个样本猜测无效响应原因。
3. 如果需要重建旧账户定位具体无效 action，必须严格 cache-only、缓存 miss 立即失败、独立输出且先验证旧代码路径与冻结契约；不要默认回退到付费网络请求。
4. 接纳 kline_close_fallback 会改变数据与交易时间线，不属于本次诊断修复；应单独版本化并保留旧报告。

任务记录与下一步入口仍以 `docs/session-handoff.md` 为准。
