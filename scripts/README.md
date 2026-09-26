# 脚本说明与运行索引

在项目根目录使用 `.venv/bin/python scripts/<脚本> --help` 查看准确参数。当前研究及严格清洗已停止继续推进；下列命令是维护/复现说明，不是需要立即执行的队列。

先读 [接手文档](../docs/session-handoff.md)；研究结论见 [文档索引](../docs/README.md)。

## 本轮涉及的脚本

| 脚本 | 输入 → 输出 | 副作用与注意事项 |
|---|---|---|
| [run_vergex_code_backtest.py](run_vergex_code_backtest.py) | 捕获库、冻结 walk-forward、post-freeze manifest、显式 start/end → 代码回测 JSON | 只读源库；写新报告；end 排他；v1 用 `--price-quality-policy price-quality-v1`，默认 legacy |
| [run_vergex_llm_backtest.py](run_vergex_llm_backtest.py) | 同窗源库、冻结候选、模型参数 → LLM 报告/缓存，可输出同窗比较 | `--preflight` 用于预检；真实调用需 `--execute-llm`；AI500 固定 deepseek-v4-flash:cloud；目前不启动新调用 |
| [run_vergex_research_job.py](run_vergex_research_job.py) | allowlist 脚本及参数 → PID、日志、任务元数据 | start/status/stop；nice=10、脱离 SSH；支持 version-manifest、walkforward、code-backtest、continuity-audit、continuity-export |
| [run_vergex_llm_job.py](run_vergex_llm_job.py) | LLM runner 参数 → 后台任务记录 | LLM 专用 start/status/stop；启动后验证日志/缓存推进；不会因为 SSH 断线就停止 |
| [compare_vergex_reports.py](compare_vergex_reports.py) | `--code-report`、`--llm-report` → `--output` | 离线比较；要求契约、时间线、价格质量版本一致；无模型调用 |
| [compare_vergex_price_quality.py](compare_vergex_price_quality.py) | `--baseline-dir`、`--variant-dir` → `--output` | 离线比较 legacy/v1 的两个 Agent 代码报告；仅兼容性诊断，不选部署候选；拒绝覆盖 |
| [analyze_vergex_postfreeze_reports.py](analyze_vergex_postfreeze_reports.py) | 已有回测报告 → 分组损益/账本守恒归因 JSON | 不读取数据库、不调用模型；证据见报告归因文档 |
| [audit_vergex_saved_errors.py](audit_vergex_saved_errors.py) | `--db`、`--report`、`--cache` → `--output` | 源请求有限样本、缓存 keyset 只读；不重放账户，不把样本当全量 |
| [audit_vergex_contiguous.py](audit_vergex_contiguous.py) | `--db` → `--output` JSON 及同名 `.rows.sqlite` | 全库目标 Agent 批量 4 条解析；按版本和 10/30 分钟阈值求前五段；拒绝已有输出；`--reindex-from` 从旧索引重算，仍逐主键只读源库 |
| [export_vergex_contiguous.py](export_vergex_contiguous.py) | `--audit` → `--output` SQLite 及 `.manifest.json` | 默认阈值 1800 秒，排除首次出现于 `--exclude-versions-from`（默认 2026-08-28 UTC）起的版本；只选每 Agent 最长严格段；原库不改，目标拒绝覆盖 |
| [export_vergex_agents.py](export_vergex_agents.py) | `--source` → 独立完整双 Agent 导出库 | 与严格连续段导出不同；有 inspect/start/status/stop；默认路径是采集节点 `/root/...`，本机须显式传路径及 job-dir |

其他历史脚本的目的和命令见 [Vergex LLM 手册](../docs/vergex-llm-runbook.md)、[Vergex 开发计划](../docs/vergex-ai500-nexus-backtest-development-plan.md)、[NOFX 指南](../docs/nofx-strategy-backtest-development-guide.md) 和 [项目 README](../README.md)。

## 清洗脚本规则及局限

只接受 capture 模式的 `/v1/chat/completions` URL；不要把响应类型 `chat.completion` 当作 endpoint。严格段要求同一 system prompt、解析成功、无价格警告、采集及行情时间间隔有界且行情时间不倒退。任何拒绝行都会切段，不能跨删除点拼接。tools/plain 的正常交替被保留。

导出的库仅含 `agents`、`proxy_llm_requests` 和回放索引，不是全应用库备份。保留原始字段、ID 和时间；manifest 保存筛选规则、输入报告 SHA、逐行内容摘要、工具分布及币种观测间隔；逐行复制校验、条数校验及 integrity_check 必须通过。币种观测间隔不等于逐根执行 K 线覆盖证明。

用户已否定该严格筛选方案的研究价值，产物仅留作诊断。任何将来放宽规则的尝试都应另立版本/输出，先保留长窗口并标注异常的建议尚未实施，不是当前自动执行任务。

## 后台运行与现有产物

预计超过 10 分钟的任务必须后台运行。先核查旧任务，避免重复启动；单任务 nice=10，SQLite 只读/keyset，不全量加载原始 prompt。

```bash
.venv/bin/python scripts/run_vergex_research_job.py status --name continuity-clean-20260926
.venv/bin/python scripts/run_vergex_research_job.py status --name continuity-export-verified-20260926
```

这两个历史任务已结束。`not-running` 返回码 1 本身不表示任务失败，需结合最终输出和日志。日志/元数据前缀为 `logs/vergex_research_jobs/vergex_research_<name>`，分别加 `.log`/`.json`。

若未来明确要求复现，使用新的 job name 和不存在的 output；后台调用形式：

```text
.venv/bin/python scripts/run_vergex_research_job.py start --name NEW_NAME --script continuity-audit -- --db SOURCE.sqlite --output NEW_DIR/audit.json
.venv/bin/python scripts/run_vergex_research_job.py start --name NEW_EXPORT_NAME --script continuity-export -- --audit NEW_DIR/audit.json --output NEW_DIR/clean-replay.sqlite --max-gap-seconds 1800
```

先等审计成功，再启动导出。现有权威结果为 `reports/vergex/clean-continuity-20260926/audit-verified.json`，中间 `audit.json` 的连续段已被替代，不要作为导出依据。完整结论、PID、路径见 [清洗报告](../docs/vergex-clean-continuity-20260926.md)。

## 验证与 Git

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_vergex*.py'
git diff --check
```

本轮最近 166 项 Vergex 测试通过。脚本、测试、配置和说明应提交 Git；本地数据库、缓存、报告和日志不因提交脚本而自动备份。不要将 `.env` 或密钥写入文档或提交。
