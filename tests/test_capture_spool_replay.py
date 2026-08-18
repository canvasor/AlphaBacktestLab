import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alpha_backtest_lab.proxy.capture_spool import CaptureSpool
from alpha_backtest_lab.proxy.prompt_parser import parse_chat_completion_request
from alpha_backtest_lab.proxy.spool_replay import ReplaySummary, replay_pending


def _persist_record(spool, symbol="ETHUSDT"):
    request = {
        "model": "deepseek-v4-flash",
        "platform": "vergex",
        "agent_name": "Kronos",
        "messages": [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": f"### {symbol}"},
        ],
    }
    parsed = parse_chat_completion_request(request)
    return spool.persist_capture(
        parsed=parsed,
        raw_request=request,
        raw_response={"choices": [{"message": {"content": "{}"}}]},
        endpoint="/vergex/kronos/v1/chat/completions",
        mode="capture",
        upstream_model=None,
        latency_ms=25,
        response_error=None,
        capture_error=sqlite3.OperationalError("database is locked"),
    )


class CaptureSpoolReplayTest(unittest.TestCase):
    def test_replay_pending_saves_original_timestamp_and_moves_confirmed_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "spool"
            spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)
            pending = _persist_record(spool)
            recorded_at = json.loads(pending.path.read_text(encoding="utf-8"))[
                "recorded_at"
            ]

            summary = replay_pending(db_path=str(db_path), spool_dir=spool_dir)

            self.assertEqual(
                ReplaySummary(
                    attempted=1,
                    replayed=1,
                    failed=0,
                    skipped=0,
                    remaining=0,
                ),
                summary,
            )
            self.assertEqual([], list((spool_dir / "pending").glob("*.json")))
            self.assertEqual(1, len(list((spool_dir / "replayed").glob("*.json"))))
            conn = sqlite3.connect(db_path)
            try:
                created_at = conn.execute(
                    "SELECT created_at FROM proxy_llm_requests"
                ).fetchone()[0]
                self.assertEqual(recorded_at, created_at)
            finally:
                conn.close()

    def test_replay_pending_leaves_malformed_and_failed_files_pending(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "spool"
            spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)
            _persist_record(spool)
            malformed = spool.pending_dir / "malformed.json"
            malformed.write_text("not-json", encoding="utf-8")
            errors = []

            with patch(
                "alpha_backtest_lab.proxy.spool_replay.ProxyStore.save_capture",
                side_effect=sqlite3.OperationalError("still locked"),
            ):
                summary = replay_pending(
                    db_path=str(db_path),
                    spool_dir=spool_dir,
                    on_error=lambda path, exc: errors.append((path, exc)),
                )

            self.assertEqual(2, summary.attempted)
            self.assertEqual(0, summary.replayed)
            self.assertEqual(2, summary.failed)
            self.assertEqual(0, summary.skipped)
            self.assertEqual(2, summary.remaining)
            self.assertEqual(2, len(errors))
            self.assertEqual(2, len(list(spool.pending_dir.glob("*.json"))))

    def test_replay_limit_caps_attempted_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "proxy.sqlite"
            spool_dir = Path(tmpdir) / "spool"
            spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)
            for symbol in ("ETHUSDT", "BTCUSDT", "SOLUSDT"):
                _persist_record(spool, symbol=symbol)

            summary = replay_pending(
                db_path=str(db_path),
                spool_dir=spool_dir,
                limit=2,
            )

            self.assertEqual(2, summary.attempted)
            self.assertEqual(2, summary.replayed)
            self.assertEqual(0, summary.failed)
            self.assertEqual(1, summary.skipped)
            self.assertEqual(1, summary.remaining)


if __name__ == "__main__":
    unittest.main()
