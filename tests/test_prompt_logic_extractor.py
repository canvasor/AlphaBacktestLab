import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.proxy.prompt_logic_extractor import (
    derive_boilerplate_markers,
    extract_latest_prompt_logic,
    extract_prompt_logic,
    render_strategy_markdown,
)


class PromptLogicExtractorTest(unittest.TestCase):
    def test_derive_boilerplate_markers_from_template_row(self):
        template_logic = "你是模板策略。\n\n目标：模板目标。"
        template_system = (
            template_logic
            + "\n\n## Risk Management Rules\n"
            + "- risk block\n\n"
            + "## Pending Limit Order Protection Rules\n"
            + "- pending block\n\n"
            + "## Language Requirement\n"
            + "Use Chinese."
        )

        markers = derive_boilerplate_markers(template_logic, template_system)

        self.assertEqual(
            [
                "## Risk Management Rules",
                "## Pending Limit Order Protection Rules",
                "## Language Requirement",
            ],
            markers,
        )

    def test_extract_prompt_logic_stops_before_first_boilerplate_marker(self):
        markers = ["## Risk Management Rules", "## Language Requirement"]
        target_system = (
            "你是策略1。\n\n"
            "只提取这段原始 Prompt logic。\n\n"
            "## Risk Management Rules\n"
            "平台追加的风控规则。"
        )

        prompt_logic = extract_prompt_logic(target_system, markers)

        self.assertEqual("你是策略1。\n\n只提取这段原始 Prompt logic。", prompt_logic)

    def test_extract_prompt_logic_stops_before_strategy_parameter_block(self):
        target_system = (
            "你是策略1。\n\n"
            "二次加仓: 若评分继续上升至 85+ 且伴随成交量激增，允许在原仓位基础上加仓 50%。\n\n"
            "仓位管理 (高风险偏好):\n\n"
            "杠杆倍数: BTC/ETH 使用 10x，山寨币使用 5\n\n"
            "## Risk Management Rules\n"
            "平台追加的风控规则。"
        )

        prompt_logic = extract_prompt_logic(target_system, ["## Risk Management Rules"])

        self.assertNotIn("仓位管理", prompt_logic)
        self.assertNotIn("杠杆倍数", prompt_logic)
        self.assertIn("二次加仓", prompt_logic)

    def test_extract_latest_prompt_logic_reads_template_and_strategy_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "proxy.sqlite"
            template_path = tmp / "template_prompt.txt"
            template_path.write_text("模板 Prompt logic\n目标：校准模板。", encoding="utf-8")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE proxy_llm_requests (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        platform_name TEXT NOT NULL,
                        agent_name TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        symbols_json TEXT NOT NULL,
                        system_prompt TEXT,
                        user_prompt TEXT,
                        prompt_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO proxy_llm_requests(
                        platform_name, agent_name, endpoint, symbols_json, system_prompt, user_prompt, prompt_hash, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "Nofx",
                            "template",
                            "/nofx/template/v1/chat/completions",
                            '["LABUSDT"]',
                            "模板 Prompt logic\n目标：校准模板。\n\n## Risk Management Rules\n平台风控。",
                            "### LABUSDT\n\n#### LABUSDT (15m)\n\n| RSI 14 |\n| 55 |\n\n| MACD | Signal | Histogram |\n\n| BB Upper | BB Middle | BB Lower |\n\n**ATR (14)**: 1.2\n\n#### Open Interest\n\n#### Institution Netflow\n",
                            "hash-template",
                            "2026-06-03T14:18:22+00:00",
                        ),
                        (
                            "Nofx",
                            "proxy",
                            "/nofx/proxy/v1/chat/completions",
                            '["LABUSDT","VVVUSDT"]',
                            (
                                "策略1 Prompt logic\n"
                                "通过实时监控 LABUSDT, VVVUSDT 的 AI500 指标数据，筛选强势币。\n"
                                "中风险偏好。\n\n"
                                "仓位管理 (高风险偏好):\n\n"
                                "杠杆倍数: BTC/ETH 使用 10x，山寨币使用 5\n\n"
                                "保证金模式: Cross。\n\n"
                                "## Risk Management Rules\n\n"
                                "Current Risk Parameters:\n"
                                "- Max BTC/ETH Leverage: 10x\n"
                                "- Max Altcoin Leverage: 5x\n"
                                "- Max Account Leverage (net equity): 3x\n"
                                "- Hard Stop (account circuit breaker): 15% — stop\n"
                            ),
                            "### LABUSDT\n\n#### LABUSDT (15m)\n\n| MACD | Signal | Histogram |\n\n| BB Upper | BB Middle | BB Lower |\n\n#### Open Interest\n\n#### Institution Netflow\n",
                            "hash-proxy",
                            "2026-06-03T14:21:46+00:00",
                        ),
                        (
                            "Nofx",
                            "proxyv2",
                            "/nofx/proxyv2/v1/chat/completions",
                            '["DEXEUSDT","LABUSDT"]',
                            (
                                "策略2 Prompt logic\n"
                                "通过实时监控 DEXEUSDT, LABUSDT, HUSDT 的 AI500 指标数据，筛选强势币。\n"
                                "高风险偏好。\n\n"
                                "仓位管理 (高风险偏好):\n\n"
                                "杠杆倍数: BTC/ETH 使用 10x，山寨币使用 10x（建议 10x-20x）。\n\n"
                                "保证金模式: Cross。\n\n"
                                "## Risk Management Rules\n\n"
                                "Current Risk Parameters:\n"
                                "- Max BTC/ETH Leverage: 10x\n"
                                "- Max Altcoin Leverage: 10x\n"
                                "- Max Account Leverage (net equity): 10x\n"
                                "- Hard Stop (account circuit breaker): 60% — stop\n"
                            ),
                            "### DEXEUSDT\n\n#### DEXEUSDT (15m)\n\n| MACD | Signal | Histogram |\n\n| BB Upper | BB Middle | BB Lower |\n",
                            "hash-proxyv2",
                            "2026-06-03T14:30:38+00:00",
                        ),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            results = extract_latest_prompt_logic(
                db_path=db_path,
                template_path=template_path,
                platform_name="nofx",
                template_agent="template",
                strategy_agents=["proxy", "proxyv2"],
            )

        self.assertEqual(["proxy", "proxyv2"], [result.agent_name for result in results])
        self.assertEqual("策略1 Prompt logic\n通过实时监控当前 AI500 候选池的 AI500 指标数据，筛选强势币。\n中风险偏好。", results[0].prompt_logic)
        self.assertEqual("策略2 Prompt logic\n通过实时监控当前 AI500 候选池的 AI500 指标数据，筛选强势币。\n高风险偏好。", results[1].prompt_logic)
        self.assertEqual(2, results[0].source_request_id)
        self.assertEqual("/nofx/proxy/v1/chat/completions", results[0].endpoint)
        self.assertEqual(("LABUSDT", "VVVUSDT"), results[0].parameters.symbols)
        self.assertEqual("5x", results[0].parameters.max_position_leverage)
        self.assertEqual("3x", results[0].parameters.max_account_leverage)
        self.assertEqual("15%", results[0].parameters.hard_stop)
        self.assertEqual(("MACD", "BB"), results[0].parameters.technical_indicators)
        self.assertEqual(("DEXEUSDT", "LABUSDT", "HUSDT"), results[1].parameters.symbols)
        self.assertEqual(("OI", "Netflow"), results[0].parameters.statistical_data)

    def test_render_strategy_markdown_uses_template_sections(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "proxy.sqlite"
            template_path = tmp / "template_prompt.txt"
            template_path.write_text("模板 Prompt logic\n目标：校准模板。", encoding="utf-8")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE proxy_llm_requests (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        platform_name TEXT NOT NULL,
                        agent_name TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        symbols_json TEXT NOT NULL,
                        system_prompt TEXT,
                        user_prompt TEXT,
                        prompt_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO proxy_llm_requests(
                        platform_name, agent_name, endpoint, symbols_json, system_prompt, user_prompt, prompt_hash, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "Nofx",
                            "template",
                            "/nofx/template/v1/chat/completions",
                            "[]",
                            "模板 Prompt logic\n目标：校准模板。\n\n## Risk Management Rules\n平台风控。",
                            "",
                            "hash-template",
                            "2026-06-03T14:18:22+00:00",
                        ),
                        (
                            "Nofx",
                            "proxy",
                            "/nofx/proxy/v1/chat/completions",
                            '["LABUSDT","VVVUSDT"]',
                            (
                                "策略1 Prompt logic\n中风险偏好。\n\n"
                                "仓位管理:\n\n"
                                "保证金模式: Cross。\n\n"
                                "## Risk Management Rules\n\n"
                                "- Max Altcoin Leverage: 5x\n"
                                "- Max Account Leverage (net equity): 3x\n"
                                "- Hard Stop (account circuit breaker): 15% — stop\n"
                            ),
                            "#### LABUSDT (15m)\n| MACD | Signal | Histogram |\n| BB Upper | BB Middle | BB Lower |\n",
                            "hash-proxy",
                            "2026-06-03T14:21:46+00:00",
                        ),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            result = extract_latest_prompt_logic(
                db_path=db_path,
                template_path=template_path,
                platform_name="nofx",
                template_agent="template",
                strategy_agents=["proxy"],
            )[0]

        markdown = render_strategy_markdown(result)

        self.assertIn("## AI500 中风险偏好", markdown)
        self.assertIn("### 1. 交易范围", markdown)
        self.assertIn("数据源：AI500", markdown)
        self.assertIn("候选币种：LABUSDT, VVVUSDT", markdown)
        self.assertIn("- 最大仓位杠杆： 5x", markdown)
        self.assertIn("- 账户最大杠杆： 3x", markdown)
        self.assertIn("- 硬止损：15%", markdown)
        self.assertIn("- K线：15m (1m|5m|15m|1h|4h|1d)", markdown)
        self.assertIn("- 技术指标：MACD / BB", markdown)
        self.assertIn("### 5. Prompt Logic\n策略1 Prompt logic\n中风险偏好。", markdown)
        self.assertNotIn("仓位管理", markdown)

    def test_extract_stocks_report_uses_stock_source_symbols_and_market_data(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "proxy.sqlite"
            template_path = tmp / "template_prompt.txt"
            template_path.write_text("模板 Prompt logic", encoding="utf-8")
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE proxy_llm_requests (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        platform_name TEXT NOT NULL,
                        agent_name TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        symbols_json TEXT NOT NULL,
                        system_prompt TEXT,
                        user_prompt TEXT,
                        prompt_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO proxy_llm_requests(
                        platform_name, agent_name, endpoint, symbols_json, system_prompt, user_prompt, prompt_hash, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "Nofx",
                            "template",
                            "/nofx/template/v1/chat/completions",
                            "[]",
                            "模板 Prompt logic\n\n## Risk Management Rules\n平台风控。",
                            "",
                            "hash-template",
                            "2026-06-03T14:18:22+00:00",
                        ),
                        (
                            "Nofx",
                            "stocks",
                            "/nofx/stocks/v1/chat/completions",
                            "[]",
                            (
                                "# 你是一个专业的美股职业资产配置员\n"
                                "止损严格设置20%  ,不设置止盈\n\n"
                                "## Risk Management Rules\n\n"
                                "- Max Altcoin Leverage: 10x\n"
                                "- Max Account Leverage (net equity): 10x\n"
                                "- Hard Stop (account circuit breaker): 20% — stop\n"
                            ),
                            (
                                "### SNDKUSDC\n\n"
                                "**Signal Sources**: hl_stocks\n\n"
                                "#### SNDKUSDC (1h)\n\n"
                                "#### SNDKUSDC (15m)\n\n"
                                "#### Funding Rates\n\n"
                                "### NVDAUSDC\n\n"
                                "**Signal Sources**: hl_stocks\n\n"
                                "#### NVDAUSDC (1h)\n"
                            ),
                            "hash-stocks",
                            "2026-06-04T13:59:18+00:00",
                        ),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            result = extract_latest_prompt_logic(
                db_path=db_path,
                template_path=template_path,
                platform_name="nofx",
                template_agent="template",
                strategy_agents=["stocks"],
            )[0]

        markdown = render_strategy_markdown(result)

        self.assertEqual("美股", result.strategy_name)
        self.assertEqual("hl_stocks", result.parameters.data_source)
        self.assertEqual(("SNDKUSDC", "NVDAUSDC"), result.parameters.symbols)
        self.assertEqual("1h / 15m (1m|5m|15m|1h|4h|1d)", result.parameters.kline)
        self.assertEqual(("Funding Rates",), result.parameters.statistical_data)
        self.assertIn("## 美股", markdown)
        self.assertIn("数据源：hl_stocks", markdown)
        self.assertIn("候选币种：SNDKUSDC, NVDAUSDC", markdown)
        self.assertIn("# 你是一个专业的美股职业资产配置员", markdown)


if __name__ == "__main__":
    unittest.main()
