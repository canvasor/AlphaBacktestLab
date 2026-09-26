# HugeIncrease 数据连续性与无效 OHLC 来源核查（2026-09-26）

研究专用诊断，不是部署依据，不放宽任何校验，不回改冻结参数与历史报告。

## 输入与边界

- 输入报告：`reports/vergex/price-quality-v1-20260920/hugeincrease-code.json`
  SHA-256：`efa1c2ac809b9589eb8c23c8ccf4a2c6c6dde81c1e03c9f7cbe9213d821bd1d2`
- 基线对照：`reports/vergex/post-freeze-20260914/hugeincrease-code.json`
  SHA-256：`e1e474890a40cfe6f68c0cb6886825f52fbeaaca8c0d209bd6cdf5f922ab0e93`
- 比较报告：`reports/vergex/price-quality-v1-20260920/comparison.json`
  SHA-256：`2c8f7f99ba0cd0ae6607743d96d602214c4400c7a91876e121238a9a8c0866e6`
- 窗口（UTC，左闭右开）：`[2026-08-28T00:00:00, 2026-09-13T00:00:00)`；
  报告内请求 ID 范围 125732–180914，8861 条全部为 `capture` / `chat.completion`。
- 源库只读：`mode=ro` + `query_only=ON`；单主键 fetch 与小范围 `COUNT(*)`/`LIKE` 聚合，
  未做全表 prompt 体扫描；`nice=10`。零 LLM 调用，未回放账户，未修改数据库与历史报告。
- 样本截断：报告仅保留前 50 条解析错误示例（24 invalid_market_value、20 invalid_ohlc_bounds、
  6 missing_symbols），全量分类以 `parse_error_counts` 为准（合计 316）。

## v1 契约审阅结论（本轮复核）

- 引擎顺序（`counterfactual.py:167-178`）：`market.observe` → `quality.observe`
  → `account.advance`（先按已闭合 K 线结算旧单与保护）→ `quality.apply_after_history`
  （仅取消仍未成交的 open/add 挂单）→ 新决策。历史成交不被当前 WARNING 追溯撤销，无前视。
- `price_quality.py:35`：WARNING symbol 的 mark 被排除在 `mark_prices` 之外并计数
  `degraded_marks_ignored`；`last_reliable_quote_at` 仅由正常报价推进。
- 比较工具（`compare_vergex_price_quality.py`）要求：相同窗口/冻结策略/账户配置/
  数据库元数据/时间线/白名单/请求与决策数；基线须为 legacy、变体须为 v1；
  双方须为 research-only code 报告且 `deployment_allowed is False`；只输出诊断，
  不选择部署候选。入场差异按 `(symbol, side, entry_at)` 聚合，仅为差异描述，
  不是因果归因（后续持仓路径会变化）。
- v1 证据复核：HugeIncrease 取消 9 个未成交开仓单（`code_pending_entries_cancelled=9`）、
  忽略 514 次降级 mark、131 次恢复；移除 5 笔入场 leg、新增 2 笔，净少 3 笔交易；
  断档退出 71→68，仍占 47.55%。AI500 交易列表逐项不变，仅回撤路径变化
  （1.3815%→1.2394%）。两者仍未过研究门槛。

## 解析失败 316 的来源分解（逐类有界核对）

| 报告分类 | 计数 | 源特征对应（同窗口 ID 范围内） | 结论 |
|---|---:|---|---|
| `invalid_ohlc_bounds` | 168 | 抽查请求 128127（CYSUSDT/1h/08-28 15:00 行 `O 0.6742 H 0.6666`，high 低于 open 约 1.1%，超过 `OHLC_ROUNDING_TOLERANCE=0.005`）与 130556（PROMPTUSDT/15m/08-29 10:15 行 `O 0.0232 H 0.0235 L 0.02334 C 0.02349`，low 高出 `min(open,high,close)` 约 0.6%，超容差）；同一坏行在下一请求（128129、130558）中逐字持久 | 源 K 线行本身违反 `high=max(O,L,C)/low=min(O,H,C)`，且坏行跨请求持久存在。属源数据异常经解析器拒绝，不是解析器误杀。168 为全量计数，不再依赖 50 条样本外推 |
| `invalid_market_value` | 74 | 首个 ZKUSDT 请求（136610）`Current Price: 0.01002` 但 `Min Order Size: 0.00 USDT`；DOGSUSDT（138128）同理；BICOUSDT（132791）同理。窗口内 `Min Order Size: 0.00` 共 76 条，当前价零/负 0 条 | 失败来自最小名义值非正（`parser.py:166-167` 价格或最小值任一非正即拒），不是价格缺失。76 与 74 的 2 条差额源于单请求 fail-fast（首个失败 symbol 决定本条 code），不做逐条等同 |
| `missing_symbols` | 34 | 窗口内 `symbols_json='[]'` 恰为 34 条：其中 14 条含 `### 龙虾USDT`（非 ASCII 标题不符合 `^### ([A-Z0-9]{2,40}(USDT|USDC))$`），20 条为单字符基底（`4USDT/TUSDT/MUSDT/QUSDT`，`{2,40}` 要求 USDT 前至少 2 字符） | 34 与空候选精确对应；属源 symbol 命名与解析器候选正则不兼容，整条请求无候选可用。不是行情缺失 |
| `stale_price_fallback` | 38 | 样本 143204（ONTUSDT）overview 行即 `kline_close_fallback` 非实时注释；窗口内含该字符串 40 条 | 整条拒绝、保持旧接受/拒绝行为（v1 未接纳）。40 与 38 的差额同样源于 fail-fast 排序，不逐条等同 |
| `missing_forming_period` | 2 | 已定位：请求 143443、143444（同为 2026-09-02T01:39:26Z，`["HEMIUSDT","ONTUSDT"]`），失败于 `HEMIUSDT/15m`。两条全文 6 个 timeframe section 均无 forming 块（源模板缺失，非截断）；同批整窗 40 条无 forming 请求经真实解析器逐条分类为 38 `stale_price_fallback` + 2 `missing_forming_period`，与报告计数精确一致。fail-fast 顺序（overview 检查先于 forming）解释了差额 | 已闭环（2026-09-26 P0-2）：源端该批次 forming 块缺失，解析器拒绝正确 |

补充市场状态计数（v1 报告 `data`，本轮 P0-3 单遍重解析复核精确一致：
ok 8545 / fail 316 / dup 1208533 / conf 25903 / unique 61384）：
`market_duplicate_candles=1208533` 为重叠 30 根窗口的预期重复观测（首见保留）；
`market_conflicting_candles=25903` 为同 `(symbol,timeframe,timestamp)` OHLCV 不一致
（首见保留、冲突忽略），其中仅 24 笔为纯量修订、25879 笔涉价格变动。
分布：1h 52.4%（13573）、15m 42.1%（10914）、5m 仅 5.5%（1416）；
ONTUSDT 占 32.6%（8450），前五 symbol 占 54.1%。
幅度（相对 high 的 OHLC 最大偏离）：<0.1% 占 41.0%（10617）、0.1–1% 占 56.4%（14610）、
≥1% 仅 2.6%（676，集中于 1h/15m 的 AKEUSDT 120、HEMIUSDT 88、SOPHUSDT 70 等）。
执行面影响有限：断档 symbol 的 5m 冲突仅 1332 笔（占冲突 5.1%，IOSTUSDT 396、
SOPHUSDT 384、ONTUSDT 344 等），且 P0-1 的 gap 时钟仅 3 笔经 5m-bar 推进、
65 笔经 mark 推进——价格修订不经过执行价（执行用首见 bar 收盘/保护逻辑），
5m 大修订（106 笔 ≥1%）未在断档退出价中直接体现。
另：5m 同键重观测中晚于首见超 1 小时的达 137255 笔（含 ONTUSDT 常驻候选的预期重报），
说明"冲突"口径内含大量源端常规重报 + 微调，不等于 25903 次实质性 K 线改写；
回放一律首见保留、不静默覆盖。维持原结论，不做回填与重算。

## 断档退出 68 的性质（P0-1 逐笔联结已完成，2026-09-26）

- 触发语义（`account.py:775-786`，执行周期 5m、`max_position_data_gap_minutes=30`）：
  持仓 symbol 超过 30 分钟无执行 K 线收盘推进、无可靠 mark（v1 下 WARNING mark 不计入），
  即按最后可见价 `data_gap_exit` 平仓，仍为不可验证退出。v1 未改变此规则。
- 分布：退出分散在 08-29 至 09-12 每日（08-31 与 09-03 各 9 笔，09-12 仅 1 笔），
  非馈送末端堆积；持仓时长 37–637 分钟；26 个 symbol，集中于 ONTUSDT 8、BULLAUSDT 6、
  BTRUSDT/SKRUSDT/UAIUSDT/FLOCKUSDT 各 5。v1 下断档净贡献 +430.69，其余 75 笔 -474.84
 （账本分组，非删除重跑结果）。
- 联结方法（只读有界，零 LLM 调用）：`CapturedRequestSource` 单遍重解析窗口 8861 条
  （keyset batch=4，分类计数与报告 316 精确一致），逐条记录解析后 symbol 集合/
  WARNING 集合/各 symbol 最大 5m bar 收盘；再对每笔断档交易复刻引擎时钟
  （5m 新 bar 收盘或非 WARNING mark 刷新即推进 `last_seen`），定位最后新鲜点并分类其后
  窗口。一次解析失败即跳过整条请求（含其他 symbol 的 mark 刷新），与引擎一致。
- 68 笔 proximate 触发（最后新鲜点之后的首个请求）分布：
  **缺席 61、WARNING 无新 bar 3、整条解析失败 4**（2 invalid_market_value、1 invalid_ohlc_bounds、
  1 stale_price_fallback）。对应 PnL（账本分组）：缺席 +287.84、WARNING +78.52、
  invalid_market_value +79.51、invalid_ohlc_bounds +7.21、stale_price_fallback -22.40，
  合计 +430.69。零 `FRESH-ANOMALY`（其后窗口无反例新鲜点），时钟模型与引擎一致。
- 间隔结构（精确到秒）：2100s（35.0min）×34、1801s（30.0min）×11 为主。
  2100 = 30 分钟阈值 + 约 5 分钟请求节拍（首个超阈请求触发退出）；
  1801 = 同一 market_time 的请求对中第二条刚好越过阈值（请求以 ~5 分钟对出现，
  对内共享 market_time）。长间隔 4 笔均由整条解析失败冻结时钟解释：
  105min（38 fallback + 2 缺 forming，P0-2 同批）、65min（16 零名义值 + 6 空候选）、
  70min（16 坏 OHLC）、55min（纯缺席：BTRUSDT 缺席 09-10 01:58 后所有请求约 1 小时，
  其标题实际落在 `## Your Task` 段之后、非 Market Data 候选中——源模板错位，非解析器漏读）。
- 68/68 退出时刻的请求均不含退出 symbol；缺席主因的 58 笔中 symbol 中位 215 分钟后
  重新出现（最长 8037 分钟）。请求节拍中位 154s、均值 150s。
  结论：断档主因是 **候选轮换（symbol 缺席）**，整条解析失败是次因（4 笔 proximate，
  长间隔放大器）；请求失败率 3.57% 与断档占比 47.55% 不等同。维持
  `blocked_by_unverifiable_exits`。
- 日覆盖：窗口内每日 554–577 条（09-10 例外），09-12 仅 246 条（馈送止于 09-12T10:12，
  早于窗口右端 09-13T00:00）。馈送提前终止解释末端 `end_of_data` 结算背景，
  不解释分散在全窗口的 68 笔断档。

## 结论与尚未解决

1. 三类解析失败已溯到源特征：坏 OHLC 行（持久性源异常）、零最小名义值、
   非标 symbol 标题（中文名、单字符基底）。`parse_error_counts` 为全量计数，
   旧 50 条样本外推问题已消除。
2. 断档退出仍 68/143（47.55%），远高于 10% 诊断阈值；v1 仅 -3 笔，未改变
   `blocked_by_unverifiable_exits` 结论。双倍成本 -6.4036%，门槛失败。
3. P0-3 已闭环（2026-09-26）：见"补充市场状态计数"段。25903 冲突中 25879 涉价格、
   24 纯量；幅度 <1% 占 97.4%，≥1% 仅 676 笔；5m 执行相关仅 1416 笔（5.5%），
   断档 symbol 的 5m 冲突 1332 笔。回放首见保留、不覆盖；执行面影响有限，
   不做回填与重算。P0-1、P0-2、P0-3 全部闭环。
   以上均不放宽校验、不回填、不调参。
4. 不启动事项：无新付费 LLM 对照、无持续模拟盘、无部署；AI500 模型仍固定
   `deepseek-v4-flash:cloud`；HugeIncrease LLM 继续暂停。
