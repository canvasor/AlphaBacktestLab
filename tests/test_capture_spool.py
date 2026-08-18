import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alpha_backtest_lab.proxy.capture_spool import CaptureSpool
from alpha_backtest_lab.proxy.config import ProxyConfig
from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request


def _parsed_prompt():
    return parse_chat_completion_request(
        {
            "model": "deepseek-v4-flash",
            "platform": "vergex",
            "agent_name": "Kronos",
            "messages": [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "### ETHUSDT"},
            ],
        }
    )


def _persist(spool):
    return spool.persist_capture(
        parsed=_parsed_prompt(),
        raw_request={"model": "deepseek-v4-flash", "messages": []},
        raw_response={"choices": []},
        endpoint="/vergex/kronos/v1/chat/completions",
        mode="capture",
        upstream_model=None,
        latency_ms=25,
        response_error=None,
        capture_error=sqlite3.OperationalError("database is locked"),
    )


class CaptureSpoolTest(unittest.TestCase):
    def test_default_spool_path_is_derived_from_database_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool = CaptureSpool(db_path=db_path)

            self.assertEqual(Path(f"{db_path}.capture_spool"), spool.root_dir)

    def test_persist_capture_writes_complete_replay_record_atomically(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "spool"
            spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)

            result = _persist(spool)

            record = json.loads(result.path.read_text(encoding="utf-8"))
            self.assertEqual(1, record["schema_version"])
            self.assertEqual(result.spool_id, record["spool_id"])
            self.assertTrue(record["recorded_at"].endswith("+00:00"))
            self.assertEqual("database is locked", record["capture_error"])
            self.assertEqual(
                "Vergex",
                record["capture"]["parsed"]["platform_name"],
            )
            self.assertEqual(
                {"model": "deepseek-v4-flash", "messages": []},
                record["capture"]["raw_request"],
            )
            self.assertEqual({"choices": []}, record["capture"]["raw_response"])
            self.assertEqual([], list(spool.pending_dir.glob("*.tmp")))
            self.assertEqual([result.path], spool.pending_files())

    def test_persist_capture_uses_restrictive_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool = CaptureSpool(db_path=db_path, spool_dir=Path(tmpdir) / "spool")

            result = _persist(spool)

            self.assertEqual(0o700, stat.S_IMODE(spool.pending_dir.stat().st_mode))
            self.assertEqual(0o700, stat.S_IMODE(spool.replayed_dir.stat().st_mode))
            self.assertEqual(0o600, stat.S_IMODE(result.path.stat().st_mode))

    def test_persist_capture_removes_temporary_file_when_publish_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool = CaptureSpool(db_path=db_path, spool_dir=Path(tmpdir) / "spool")

            with patch(
                "alpha_backtest_lab.proxy.capture_spool.os.replace",
                side_effect=OSError("publish failed"),
            ):
                with self.assertRaisesRegex(OSError, "publish failed"):
                    _persist(spool)

            self.assertEqual([], list(spool.pending_dir.iterdir()))

    def test_load_rejects_unknown_schema_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool = CaptureSpool(db_path=db_path, spool_dir=Path(tmpdir) / "spool")
            spool.pending_dir.mkdir(parents=True)
            path = spool.pending_dir / "bad.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 999,
                        "spool_id": "bad",
                        "recorded_at": "2026-08-16T07:00:00+00:00",
                        "capture": {},
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "schema_version"):
                spool.load(path)

    def test_proxy_config_reads_capture_spool_dir(self):
        with patch.dict(
            os.environ,
            {"ALPHA_PROXY_CAPTURE_SPOOL_DIR": "/tmp/custom-spool"},
            clear=False,
        ):
            cfg = ProxyConfig.from_env()

        self.assertEqual("/tmp/custom-spool", cfg.capture_spool_dir)


if __name__ == "__main__":
    unittest.main()
