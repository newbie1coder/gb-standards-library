"""Append-only status observations, independent of download results and PDF paths."""
import csv
import json
import re
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

STATES = ('现行', '即将实施', '废止', '待核验')


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect(library):
    path = library / '.gb_tool' / 'standard_status.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute('''CREATE TABLE IF NOT EXISTS observations (
        id INTEGER PRIMARY KEY, number TEXT NOT NULL, hcno TEXT NOT NULL,
        state TEXT NOT NULL, raw_state TEXT NOT NULL, observed_at TEXT NOT NULL,
        source_kind TEXT NOT NULL, source_url TEXT NOT NULL, evidence TEXT NOT NULL,
        issue TEXT NOT NULL, metadata TEXT NOT NULL,
        UNIQUE(number,source_kind,evidence,observed_at))''')
    try:
        with db:
            yield db
    finally:
        db.close()


def append(db, row, state, raw_state, observed_at, kind, evidence, issue=''):
    if row['类别'] == '国家标准外文版':
        return
    if state not in STATES:
        raise ValueError('未知标准状态')
    stamp = datetime.fromisoformat(observed_at).astimezone(timezone.utc).isoformat()
    db.execute('INSERT OR IGNORE INTO observations VALUES (NULL,?,?,?,?,?,?,?,?,?,?)',
               (row['标准号'], row['官网记录ID'], state, raw_state, stamp, kind,
                row['官网详情页'], str(Path(evidence).resolve()), issue,
                json.dumps(row, ensure_ascii=False)))


def catalog_time(path):
    note = path.parent / '采集说明.txt'
    if note.exists():
        match = re.search(r'采集结束（UTC）：([^\s]+)', note.read_text(encoding='utf-8-sig'))
        if match:
            return match[1], '目录采集结束时间；非逐条详情核验时间'
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(), '快照文件时间；非本次在线核验'


def record_catalog(library, path, numbers=None):
    stamp, note = catalog_time(path)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    with connect(library) as db:
        for row in rows:
            if numbers is not None and row['标准号'] not in numbers:
                continue
            state = row['状态'] if row['状态'] in STATES else '待核验'
            append(db, row, state, row['状态'], stamp, '官方目录快照', path,
                   note if state != '待核验' else note + '；官网原始状态未映射为三种确认状态，须核验')
        by_number = {}
        for row in rows:
            if row['类别'] != '国家标准外文版' and (numbers is None or row['标准号'] in numbers):
                by_number.setdefault(row['标准号'], []).append(row)
        for matches in by_number.values():
            if len({(r['状态'], r['官网记录ID']) for r in matches}) > 1:
                append(db, matches[-1], '待核验', ' / '.join(sorted({r['状态'] for r in matches})),
                       stamp, '官方目录冲突', path, '同一标准号存在多个官方身份或状态，须核验')



def parse_detail(raw, number):
    soup = BeautifulSoup(raw, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    heading = soup.h1.get_text(' ', strip=True) if soup.h1 else ''
    identity = re.search(r'GB(?:/T|/Z)? \d+(?:\.\d+)?-\d{4}', heading)
    if not title.endswith('|' + number) or not identity or identity[0] != number:
        return '待核验', '', '详情标准号与请求不一致'
    spans = [s.get_text(' ', strip=True) for s in soup.select('.tdlist span')]
    states = set(s for s in spans if s in STATES[:3])
    if len(states) != 1:
        return '待核验', ' / '.join(spans), '详情状态缺失或冲突'
    state = states.pop()
    return state, state, ''


def record_detail(library, row, raw, evidence, observed_at=None, expected=None, error=''):
    state, raw_state, issue = parse_detail(raw, row['标准号']) if raw else ('待核验', '', error or '查询失败')
    if expected and state != '待核验' and state != expected:
        state, issue = '待核验', f'目录状态为{expected}，详情为{raw_state}，状态冲突'
    with connect(library) as db:
        append(db, row, state, raw_state, observed_at or now(), '官方详情核验', evidence, issue)
    return state, raw_state, issue


def views(library):
    path = library / '.gb_tool' / 'standard_status.sqlite3'
    if not path.exists():
        return {}, []
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        observations = db.execute('SELECT * FROM observations ORDER BY observed_at,id').fetchall()
    latest, history, confirmed = {}, [], {}
    for obs in observations:
        number = obs['number']
        previous = latest.get(number, {}).get('标准状态', '')
        last_confirmed, last_time = confirmed.get(number, ('', ''))
        item = dict(json.loads(obs['metadata']), 标准状态=obs['state'], 官网原始状态=obs['raw_state'],
                    核验时间UTC=obs['observed_at'], 观测来源=obs['source_kind'],
                    状态说明=obs['issue'], 上次确认状态=last_confirmed, 上次确认时间UTC=last_time,
                    状态变化=(previous + ' → ' + obs['state']) if previous and previous != obs['state'] else '',
                    官方来源=obs['source_url'], 证据文件=obs['evidence'])
        if obs['state'] != '待核验':
            confirmed[number] = (obs['state'], obs['observed_at'])
        latest[number] = item
        history.append(item)
    return latest, history


def export(library, directory):
    latest, history = views(library)
    directory.mkdir(parents=True, exist_ok=True)
    for name, items in [('标准状态台账.csv', list(latest.values())), ('状态观测历史.csv', history),
                        ('状态变化历史.csv', [r for r in history if r['状态变化']])]:
        if not history:
            continue
        fields = list(dict.fromkeys(k for row in history for k in row))
        with (directory / name).open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader(); writer.writerows(items)


def import_checks(library, checks):
    with checks.open(encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            evidence = Path(row['证据文件']) if row.get('证据文件') else checks.parent / (row['官网记录ID'] + '.html')
            raw = evidence.read_bytes() if evidence.exists() else None
            parsed, raw_state, issue = parse_detail(raw, row['标准号']) if raw else ('待核验', '', '证据文件缺失')
            state = row['实测状态'] if row['实测状态'] in STATES else parsed
            with connect(library) as db:
                append(db, row, state, row.get('官网原始状态', raw_state), row['观测时间UTC'],
                       '官方详情核验', evidence if raw else checks, row.get('核验说明') or issue)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', type=Path, required=True)
    parser.add_argument('--catalog', type=Path, action='append', required=True)
    args = parser.parse_args()
    for path in args.catalog:
        record_catalog(args.library, path)
        checks = path.parent / 'comparison' / '移出及状态核验.csv'
        if checks.exists():
            import_checks(args.library, checks)
        rechecks = path.parent / 'comparison' / '历史状态复核.csv'
        if rechecks.exists():
            import_checks(args.library, rechecks)
    export(args.library, args.library / '.gb_tool' / 'status_reports')
    latest, history = views(args.library)
    print(f'状态台账 {len(latest)} 项；观测历史 {len(history)} 条；未改动PDF')
