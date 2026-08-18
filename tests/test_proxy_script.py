import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.proxy.prompt_logic_extractor import PromptLogicExtraction, StrategyParameters


class AlphaProxyScriptTest(unittest.TestCase):
    def test_run_proxy_help_works_when_invoked_by_path(self):
        result = subprocess.run(
            [sys.executable, "scripts/run_proxy.py", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Run the AlphaBacktestLab OpenAI-compatible LLM proxy", result.stdout)

    def test_extract_prompt_logic_help_works_when_invoked_by_path(self):
        result = subprocess.run(
            [sys.executable, "scripts/extract_prompt_logic.py", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Extract original Prompt logic", result.stdout)

    def test_replay_capture_spool_help_works_when_invoked_by_path(self):
        result = subprocess.run(
            [sys.executable, "scripts/replay_capture_spool.py", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Replay pending proxy capture spool records", result.stdout)

    def test_replay_capture_spool_returns_nonzero_and_retains_failed_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "spool"
            pending_dir = spool_dir / "pending"
            pending_dir.mkdir(parents=True)
            malformed = pending_dir / "bad.json"
            malformed.write_text("not-json", encoding="utf-8")

            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/replay_capture_spool.py",
                    "--db",
                    str(db_path),
                    "--spool-dir",
                    str(spool_dir),
                ],
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(1, result.returncode, result.stderr)
            self.assertIn("failed=1", result.stdout)
            self.assertTrue(malformed.exists())

    def test_extract_prompt_logic_out_dir_writes_only_markdown_reports(self):
        spec = importlib.util.spec_from_file_location("extract_prompt_logic_script", "scripts/extract_prompt_logic.py")
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)
        self.assertIsNotNone(spec.loader)
        spec.loader.exec_module(module)

        result = PromptLogicExtraction(
            platform_name="Nofx",
            agent_name="proxy",
            strategy_name="AI500 中风险偏好",
            endpoint="/nofx/proxy/v1/chat/completions",
            source_request_id=7,
            source_created_at="2026-06-03T14:21:46+00:00",
            prompt_hash="hash",
            prompt_logic="干净 Prompt Logic",
            parameters=StrategyParameters(
                data_source="AI500",
                symbols=("LABUSDT",),
                excluded_coins=(),
                decision_cycle="15 min",
                position_mode="全仓",
                max_position_leverage="5x",
                max_account_leverage="3x",
                hard_stop="15%",
                kline="15m (1m|5m|15m|1h|4h|1d)",
                technical_indicators=("MACD",),
                statistical_data=("OI",),
            ),
            markers=("## Risk Management Rules",),
            boilerplate_found=True,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            module._write_outputs(out_dir, [result])
            files = sorted(path.name for path in out_dir.iterdir())
            content = (out_dir / "nofx_proxy_strategy.md").read_text(encoding="utf-8")

        self.assertEqual(["nofx_proxy_strategy.md"], files)
        self.assertIn("### 5. Prompt Logic", content)
        self.assertIn("干净 Prompt Logic", content)


if __name__ == "__main__":
    unittest.main()
