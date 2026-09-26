#!/usr/bin/env python3
"""Bounded, read-only continuity inventory; never delete source capture rows."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from alpha_backtest_lab.capture.source import CapturedRequestSource
from alpha_backtest_lab.vergex.parser import parse_vergex_prompt, VergexPromptError


def is_capture(mode, endpoint):
    return mode == 'capture' and endpoint.rstrip('/').endswith('/v1/chat/completions')


def reindex(original, output):
    report = json.loads(Path(original).read_text())
    if output.exists():
        raise SystemExit('refuse existing output')
    index = sqlite3.connect(Path(report['index']).resolve().as_uri()+'?mode=ro', uri=True)
    index.row_factory = sqlite3.Row
    source = sqlite3.connect(Path(report['source']).resolve().as_uri()+'?mode=ro', uri=True)
    source.execute('PRAGMA query_only=ON')
    for agent, data in report['agents'].items():
        tracks = {(m,g):Runs(g) for m in ('raw','clean') for g in (600,1800)}
        for row in index.execute('SELECT * FROM rows WHERE agent=? ORDER BY created_at,id', (agent,)):
            mode, endpoint = source.execute('SELECT mode,endpoint FROM proxy_llm_requests WHERE id=?', (row['id'],)).fetchone()
            mt = datetime.fromisoformat(row['market_time']).timestamp() if row['market_time'] else None
            for (m,g), track in tracks.items():
                track.feed(dict(row)|{'tools':None,'market_epoch':mt},
                           is_capture(mode, endpoint) and (m=='raw' or (not row['error'] and not row['warnings'])), use_market=m=='clean')
        data['segments'] = {f'{m}_{g}s':t.result() for (m,g),t in tracks.items()}
    report['reindexed_from'] = str(original)
    report['rules']['raw'] = 'same system version; capture mode; endpoint URL ends /v1/chat/completions; bounded capture gaps'
    report['rules']['clean'] = 'raw plus parser success, no WARNING, nondecreasing bounded market time; rejected rows break; tools may alternate'
    with output.open('x') as f:
        json.dump(report,f,indent=2)
    print(json.dumps({'complete':True,'output':str(output)}),flush=True)


class Runs:
    def __init__(self, gap_seconds):
        self.gap = gap_seconds
        self.current = None
        self.best = {}

    def close(self):
        if self.current:
            r = self.current
            r['duration_seconds'] = r['last_epoch'] - r['first_epoch']
            key = r['version']
            best = self.best.setdefault(key, [])
            best.append(r)
            best.sort(key=lambda x: (x['duration_seconds'], x['count']), reverse=True)
            del best[5:]
            self.current = None

    def feed(self, row, eligible=True, use_market=False):
        if not eligible:
            self.close()
            return
        epoch = datetime.fromisoformat(row['created_at']).timestamp()
        market = row['market_epoch'] if use_market else epoch
        key = row['version']
        c = self.current
        if c and (c['version'] != key or row['tools'] != c['tools']
                  or not 0 <= epoch - c['last_epoch'] <= self.gap
                  or not 0 <= market - c['last_market_epoch'] <= self.gap):
            self.close()
        if self.current is None:
            self.current = dict(version=key, tools=row['tools'], first_id=row['id'],
                                start=row['created_at'], first_epoch=epoch,
                                market_start=row['market_time'], count=0, max_gap_seconds=0)
        c = self.current
        if c['count']:
            c['max_gap_seconds'] = max(c['max_gap_seconds'], epoch-c['last_epoch'])
        c.update(last_id=row['id'], end=row['created_at'], last_epoch=epoch,
                 last_market_epoch=market, market_end=row['market_time'], count=c['count']+1)

    def result(self):
        self.close()
        return self.best


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', default='alpha_backtest_lab.sqlite')
    ap.add_argument('--output', required=True)
    ap.add_argument('--reindex-from')
    args = ap.parse_args()
    output = Path(args.output)
    if args.reindex_from:
        reindex(args.reindex_from, output)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    index = output.with_suffix('.rows.sqlite')
    if output.exists() or index.exists():
        raise SystemExit('refuse existing output/index')
    conn = sqlite3.connect(index)
    conn.execute('CREATE TABLE rows (id INTEGER PRIMARY KEY, agent TEXT, created_at TEXT, version TEXT, tools TEXT, market_time TEXT, error TEXT, warnings INTEGER, symbols TEXT)')
    report = {'source': str(Path(args.db).resolve()), 'index': str(index),
              'rules': {'threshold_seconds': [600, 1800], 'ranking': 'elapsed capture time then row count',
                        'raw': 'same system version, capture request, capture time gap bounded',
                        'clean': 'raw plus parser success, no WARNING, nondecreasing market time with bounded gaps; rejected rows break; tools may alternate',
                        'limitation': 'request continuity does not imply continuous coverage of every traded symbol; no account replay'},
              'agents': {}}
    for agent in ('ai500', 'hugeincrease'):
        source = CapturedRequestSource(args.db, platform_name='Vergex', agent_name=agent, batch_size=4)
        coverage = source.coverage()
        trackers = {(mode, gap): Runs(gap) for mode in ('raw', 'clean') for gap in (600, 1800)}
        versions, errors = {}, Counter()
        n = 0
        for req in source.iter_requests(include_raw_request=True):
            version = hashlib.sha256(req.system_prompt.encode()).hexdigest()
            stamp = req.created_at.isoformat()
            v = versions.setdefault(version, {'first': stamp, 'last': stamp, 'rows': 0, 'parsed': 0, 'warning_rows': 0})
            v['last'], v['rows'] = stamp, v['rows']+1
            error, warnings, symbols, tools, mt = None, 0, {}, None, None
            try:
                snap = parse_vergex_prompt(req)
                v['parsed'] += 1
                mt, tools = snap.market_time, snap.tools_schema_sha256
                warnings = sum(bool(x.metadata.get('price_warning')) for x in snap.symbols.values())
                v['warning_rows'] += bool(warnings)
                symbols = {s: {'warning': bool(x.metadata.get('price_warning'))} for s, x in snap.symbols.items()}
            except VergexPromptError as exc:
                error = exc.code
                errors[error] += 1
            row = dict(id=req.id, created_at=stamp, version=version, tools=tools,
                       market_time=mt.isoformat() if mt else None, market_epoch=mt.timestamp() if mt else None)
            capture = is_capture(req.mode, req.endpoint)
            for (mode, gap), track in trackers.items():
                if mode == 'raw':
                    track.feed({**row, 'tools': None}, capture)
                else:
                    track.feed({**row, 'tools': None}, capture and not error and not warnings, use_market=True)
            conn.execute('INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?)',
                         (req.id, agent, stamp, version, tools, row['market_time'], error, warnings, json.dumps(symbols)))
            n += 1
            if n % 500 == 0:
                conn.commit()
                print(json.dumps({'agent': agent, 'processed': n, 'expected': coverage['request_count'], 'last': stamp}), flush=True)
        if n != coverage['request_count']:
            raise RuntimeError('source count changed or incomplete scan')
        report['agents'][agent] = {'coverage': coverage, 'processed': n, 'versions': versions,
                                   'parse_errors': dict(errors), 'segments': {
                                       f'{mode}_{gap}s': track.result() for (mode, gap), track in trackers.items()}}
        conn.commit()
    conn.execute('CREATE INDEX rows_agent_time ON rows(agent,created_at,id)')
    conn.commit()
    conn.close()
    with output.open('x') as f:
        json.dump(report, f, indent=2)
        f.write('\n')
    print(json.dumps({'complete': True, 'output': str(output), 'index': str(index)}), flush=True)


if __name__ == '__main__':
    main()
