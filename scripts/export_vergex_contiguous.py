#!/usr/bin/env python3
"""Export longest audited clean runs to a new capture-replay-only database."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from alpha_backtest_lab.vergex.profiles import get_agent_profile
from scripts.audit_vergex_contiguous import Runs, is_capture
from datetime import datetime


def readonly(path):
    c = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    c.execute('PRAGMA cache_size=-8192')
    return c


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--output', required=True)
    ap.add_argument('--max-gap-seconds', type=int, choices=(600, 1800), default=1800)
    ap.add_argument('--exclude-versions-from', default='2026-08-28T00:00:00+00:00')
    args = ap.parse_args()
    audit_path, output = Path(args.audit), Path(args.output)
    report_path = output.with_suffix('.manifest.json')
    if output.exists() or report_path.exists():
        raise SystemExit('refuse existing output or manifest')
    raw = audit_path.read_bytes()
    audit = json.loads(raw)
    source, index = readonly(audit['source']), readonly(audit['index'])
    selected, recomputed = {}, {}
    for agent, data in audit['agents'].items():
        tracker = Runs(args.max_gap_seconds)
        for row in index.execute('SELECT * FROM rows WHERE agent=? ORDER BY created_at,id', (agent,)):
            capture = source.execute('SELECT mode,endpoint FROM proxy_llm_requests WHERE id=?', (row['id'],)).fetchone()
            stamp = datetime.fromisoformat(row['market_time']) if row['market_time'] else None
            # Tool schemas can alternate within one prompt version; record rather than remove them.
            tracker.feed(dict(row) | {'tools': None, 'market_epoch': stamp.timestamp() if stamp else None},
                         is_capture(capture['mode'], capture['endpoint'])
                         and not row['error'] and not row['warnings'], use_market=True)
        recomputed[agent] = tracker.result()
        runs = [r for version, candidates in recomputed[agent].items()
                if datetime.fromisoformat(data['versions'][version]['first']) < datetime.fromisoformat(args.exclude_versions_from)
                for r in candidates]
        if not runs:
            raise SystemExit(f'no clean pre-cutoff-version run for {agent}')
        selected[agent] = max(runs, key=lambda r: (r['duration_seconds'], r['count']))
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidentally replacing any existing database.
    with output.open('xb'):
        pass
    dest = sqlite3.connect(output)
    for table in ('agents', 'proxy_llm_requests'):
        ddl = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        dest.execute(ddl)
    manifest = {'source': audit['source'], 'output': str(output),
                'audit': str(audit_path), 'audit_sha256': hashlib.sha256(raw).hexdigest(),
                'scope': 'capture replay only: agents and proxy_llm_requests; not a replacement for the complete application database',
                'rule': 'longest parser-valid, warning-free run of one system-prompt version first seen before cutoff; tools may alternate, no stitching rejected intervals',
                'excluded_version_first_seen_from': args.exclude_versions_from,
                'clean_segments_without_tools_split': recomputed,
                'max_gap_seconds': args.max_gap_seconds, 'agents': {}, 'source_modified': False}
    for agent, segment in selected.items():
        keys = index.execute('SELECT id,created_at,version,error,warnings,symbols FROM rows WHERE agent=? AND created_at>=? AND created_at<=? ORDER BY created_at,id',
                             (agent, segment['start'], segment['end']))
        count, digest, agent_ids, seen_symbols = 0, hashlib.sha256(), set(), Counter()
        tool_schemas = Counter()
        previous = {}
        symbol_max_gaps = Counter()
        while batch := keys.fetchmany(4):
            for key in batch:
                # Boundaries can share a timestamp: use audited endpoint IDs as well.
                if (key['created_at'], key['id']) < (segment['start'], segment['first_id']) or (key['created_at'], key['id']) > (segment['end'], segment['last_id']):
                    continue
                if key['version'] != segment['version'] or key['error'] or key['warnings']:
                    raise RuntimeError('index selection is not strictly clean')
                row = source.execute('SELECT * FROM proxy_llm_requests WHERE id=?', (key['id'],)).fetchone()
                if row is None or row['agent_name'] != agent or row['created_at'] != key['created_at'] or hashlib.sha256((row['system_prompt'] or '').encode()).hexdigest() != segment['version']:
                    raise RuntimeError('source row changed since audit')
                values = tuple(row)
                digest.update(json.dumps(values, ensure_ascii=True, separators=(',', ':')).encode()+b'\n')
                columns = ','.join('"'+c+'"' for c in row.keys())
                dest.execute(f'INSERT INTO proxy_llm_requests ({columns}) VALUES ({",".join("?" for _ in row)})', values)
                stored = dest.execute('SELECT * FROM proxy_llm_requests WHERE id=?', (key['id'],)).fetchone()
                if stored != values:
                    raise RuntimeError('copy verification failed')
                agent_ids.add(row['agent_id'])
                tool = index.execute('SELECT tools FROM rows WHERE id=?', (key['id'],)).fetchone()[0]
                tool_schemas[tool or 'plain'] += 1
                epoch = datetime.fromisoformat(key['created_at']).timestamp()
                for symbol in json.loads(key['symbols']):
                    seen_symbols[symbol] += 1
                    if symbol in previous:
                        symbol_max_gaps[symbol] = max(symbol_max_gaps[symbol], epoch-previous[symbol])
                    previous[symbol] = epoch
                count += 1
            dest.commit()
            if count and count % 500 == 0:
                print(json.dumps({'agent': agent, 'copied': count}), flush=True)
        if count != segment['count']:
            raise RuntimeError(f'count mismatch: {count} != {segment["count"]}')
        for aid in agent_ids:
            row = source.execute('SELECT * FROM agents WHERE agent_id=?', (aid,)).fetchone()
            dest.execute(f'INSERT OR IGNORE INTO agents VALUES ({",".join("?" for _ in row)})', tuple(row))
        manifest['agents'][agent] = {'segment': segment, 'copied': count, 'rows_sha256': digest.hexdigest(),
            'tool_schemas': dict(tool_schemas),
            'symbols_present_in_every_request': sorted(s for s, n in seen_symbols.items() if n == count),
            'symbol_observation_counts': dict(seen_symbols),
            'max_internal_symbol_absence_seconds': dict(symbol_max_gaps),
            'symbol_continuity_note': 'observation gaps only; first/last missing periods and closed-candle coverage are not certified'}
    dest.execute('CREATE INDEX idx_proxy_llm_agent_time ON proxy_llm_requests(platform_name,agent_name,created_at)')
    dest.execute('CREATE INDEX idx_proxy_llm_prompt_hash ON proxy_llm_requests(prompt_hash)')
    dest.commit()
    if dest.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise RuntimeError('destination integrity check failed')
    manifest['integrity_check'] = 'ok'
    dest.close()
    source.close()
    index.close()
    with report_path.open('x') as f:
        json.dump(manifest, f, indent=2)
        f.write('\n')
    print(json.dumps({'complete': True, 'output': str(output), 'manifest': str(report_path)}), flush=True)


if __name__ == '__main__':
    main()
