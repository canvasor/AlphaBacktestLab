import subprocess
import sys
import unittest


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


if __name__ == "__main__":
    unittest.main()
