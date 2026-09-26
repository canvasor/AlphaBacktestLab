import unittest
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from scripts.audit_vergex_contiguous import Runs, is_capture
from scripts.export_vergex_contiguous import main as export_main


class ContinuityTests(unittest.TestCase):
    def test_capture_uses_endpoint_url_not_response_kind(self):
        self.assertTrue(is_capture('capture', '/vergex/ai500/v1/chat/completions'))
        self.assertFalse(is_capture('capture', 'chat.completion'))
        self.assertFalse(is_capture('proxy', '/vergex/ai500/v1/chat/completions'))
    def row(self, n, seconds, version='old', market=None):
        t = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        return dict(id=n, created_at=t.isoformat(), version=version, tools='v2',
                    market_time=t.isoformat(), market_epoch=t.timestamp() if market is None else market)

    def test_gap_and_version_split(self):
        r = Runs(600)
        for row in [self.row(1, 0), self.row(2, 600), self.row(3, 1201), self.row(4, 1250, 'new')]:
            r.feed(row)
        result = r.result()
        self.assertEqual(result['old'][0]['count'], 2)
        self.assertEqual(result['old'][0]['duration_seconds'], 600)
        self.assertEqual(len(result['old']), 2)
        self.assertEqual(result['new'][0]['count'], 1)

    def test_rejected_row_cannot_bridge(self):
        r = Runs(1800)
        r.feed(self.row(1, 0))
        r.feed(self.row(2, 60), False)
        r.feed(self.row(3, 120))
        self.assertEqual([x['count'] for x in r.result()['old']], [1, 1])

    def test_market_reversal_splits_clean(self):
        r = Runs(600)
        r.feed(self.row(1, 0, market=500), use_market=True)
        r.feed(self.row(2, 60, market=499), use_market=True)
        self.assertEqual(len(r.result()['old']), 2)

    def test_export_preserves_source_and_rows_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, index, audit, output = [root / x for x in ('source.sqlite', 'index.sqlite', 'audit.json', 'clean.sqlite')]
            c = sqlite3.connect(source)
            c.executescript('CREATE TABLE agents(agent_id TEXT PRIMARY KEY,agent_name TEXT); CREATE TABLE proxy_llm_requests(id INTEGER PRIMARY KEY,agent_id TEXT,agent_name TEXT,platform_name TEXT,created_at TEXT,system_prompt TEXT,prompt_hash TEXT,mode TEXT,endpoint TEXT);')
            i = sqlite3.connect(index)
            i.execute('CREATE TABLE rows(id INTEGER,agent TEXT,created_at TEXT,version TEXT,error TEXT,warnings INTEGER,symbols TEXT,tools TEXT,market_time TEXT)')
            version = hashlib.sha256(b'old').hexdigest()
            payload = {'source': str(source), 'index': str(index), 'agents': {}}
            for n, agent in enumerate(('ai500', 'hugeincrease'), 1):
                stamp = '2026-01-01T00:00:00+00:00'
                c.execute('INSERT INTO agents VALUES (?,?)', (agent, agent))
                c.execute('INSERT INTO proxy_llm_requests VALUES (?,?,?,?,?,?,?,?,?)', (n, agent, agent, 'Vergex', stamp, 'old', 'hash', 'capture', '/vergex/'+agent+'/v1/chat/completions'))
                i.execute('INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?)', (n, agent, stamp, version, None, 0, '{}', None, stamp))
                payload['agents'][agent] = {'versions': {version: {'first': stamp}}}
            c.commit()
            i.commit()
            c.close()
            i.close()
            audit.write_text(json.dumps(payload))
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            argv = ['export', '--audit', str(audit), '--output', str(output)]
            with patch('sys.argv', argv), patch('scripts.export_vergex_contiguous.get_agent_profile', return_value=SimpleNamespace(metadata={'primary_system_prompt_sha256': version})):
                export_main()
                with self.assertRaises(SystemExit):
                    export_main()
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
            result = json.loads(output.with_suffix('.manifest.json').read_text())
            self.assertEqual(result['integrity_check'], 'ok')
            self.assertEqual(sum(x['copied'] for x in result['agents'].values()), 2)


if __name__ == '__main__':
    unittest.main()
