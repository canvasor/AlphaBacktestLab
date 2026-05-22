import argparse
import tempfile
import unittest
from pathlib import Path

from scripts.run_proxy_job import build_foreground_command, update_latest_link


class AlphaProxyJobTest(unittest.TestCase):
    def test_build_foreground_command_includes_debug_mode_and_auth_flags(self):
        args = argparse.Namespace(
            db="alpha_backtest_lab.sqlite",
            host="0.0.0.0",
            port=30007,
            mode="debug",
            api_key=None,
            require_auth=True,
            no_auth=False,
        )

        command = build_foreground_command(args, python_executable="/venv/bin/python")

        self.assertEqual("/venv/bin/python", command[0])
        self.assertIn("scripts/run_proxy.py", command[1])
        self.assertIn("--mode", command)
        self.assertIn("debug", command)
        self.assertIn("--require-auth", command)
        self.assertNotIn("--no-auth", command)

    def test_build_foreground_command_can_disable_auth_for_local_debug(self):
        args = argparse.Namespace(
            db="alpha_backtest_lab.sqlite",
            host="127.0.0.1",
            port=30007,
            mode="capture",
            api_key=None,
            require_auth=False,
            no_auth=True,
        )

        command = build_foreground_command(args, python_executable="python")

        self.assertIn("--no-auth", command)
        self.assertNotIn("--require-auth", command)

    def test_update_latest_log_link_targets_log_filename(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir) / "logs"
            log_dir.mkdir()
            log_path = log_dir / "alpha_proxy_30007_20260522_120000.log"
            log_path.write_text("log", encoding="utf-8")
            latest_link = log_dir / "latest_alpha_proxy_30007.log"

            update_latest_link(latest_link, log_path)

            self.assertTrue(latest_link.is_symlink())
            self.assertEqual(log_path.name, latest_link.readlink().as_posix())
            self.assertEqual("log", latest_link.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
