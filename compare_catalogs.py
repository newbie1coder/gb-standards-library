"""Compare catalog snapshots without modifying the download ledger or PDFs."""
import argparse
import csv
import json
import re
import sqlite3
import time
import hashlib
import os
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import download as d
import standard_status as ss
import storage


def write_csv(path, fields, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def family(row):
    return re.sub(r'-\d{4}$', '', row['标准号']), row['类别'], row['语种']


def save_checkpoint(path, value):
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def needs_download(row, recorded, library, retry_unavailable=False):
    previous = recorded.get(row['官网记录ID'])
    if not previous:
        return True
    if previous['state'] == 'unavailable':
        return retry_unavailable
    if previous['state'] != 'downloaded' or previous['filename'] != d.filename(row):
        return True
    path = storage.pdf_path(library, previous, d.filename(row))
    return not path.is_file() or path.stat().st_size != previous['bytes']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old', type=Path)
    parser.add_argument('--new', type=Path, required=True)
    parser.add_argument('--library', type=Path, default=d.OUTPUT)
    parser.add_argument('--stop-file', type=Path)
    parser.add_argument('--retry-unavailable', action='store_true')
    parser.add_argument('--insecure-official-tls', action='store_true')
    args = parser.parse_args(argv)
    old_rows = d.catalog_rows(args.old) if args.old else []
    new_rows = d.catalog_rows(args.new)
    old_rows = [r for r in old_rows if r['类别'] != '国家标准外文版']
    new_rows = [r for r in new_rows if r['类别'] != '国家标准外文版']
    prior_status, _ = ss.views(args.library)
    old = {r['官网记录ID']: r for r in old_rows}
    new = {r['官网记录ID']: r for r in new_rows}
    output = args.new.parent / 'comparison'
    output.mkdir(exist_ok=True)
    signature = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in (args.old, args.new) if p}
    plan_path = output / 'status_plan.json'
    plan = json.loads(plan_path.read_text(encoding='utf-8')) if plan_path.exists() else None
    if plan and (plan['catalogs'] != signature or plan['library'] != str(args.library.resolve())):
        raise ValueError('本批目录或目标库已改变；请新建更新批次，不可复用原核验检查点')
    fields = list(new_rows[0])
    added = [r for key, r in new.items() if key not in old]
    removed = [r for key, r in old.items() if key not in new]
    changed = []
    for key in old.keys() & new.keys():
        for field in fields:
            if old[key][field] != new[key][field]:
                changed.append({'官网记录ID': key, '标准号': new[key]['标准号'],
                                '字段': field, '旧值': old[key][field], '新值': new[key][field]})
    write_csv(output / '新增.csv', fields, added)
    write_csv(output / '移出.csv', fields, removed)
    write_csv(output / '元数据变化.csv', ['官网记录ID', '标准号', '字段', '旧值', '新值'], changed)
    versions = [{'旧标准号': a['标准号'], '新标准号': b['标准号'], '语种': b['语种'],
                 '判定': '同系列年份变化候选；替代关系须以官方详情或公告为准'}
                for a in removed for b in added if family(a) == family(b)]
    write_csv(output / '版本变化候选.csv', ['旧标准号', '新标准号', '语种', '判定'], versions)
    checks = []
    rechecks = []
    removed_numbers = {r['标准号'] for r in removed}
    new_by_number = {r['标准号']: r for r in new_rows}
    identities = {}
    for row in new_rows:
        identities.setdefault(row['标准号'], set()).add((row['官网记录ID'], row['状态']))
    conflicts = {number for number, values in identities.items() if len(values) > 1}
    if not plan:
        retry_rows = [new_by_number.get(number, {k: row.get(k, '') for k in fields})
                  for number, row in prior_status.items() if number not in removed_numbers and number not in conflicts
                  and (row['标准状态'] == '待核验' or
                       (number not in new_by_number and row['标准状态'] in ('现行', '即将实施')))]
        plan = {'catalogs': signature, 'library': str(args.library.resolve()), 'retry_rows': retry_rows, 'removed_at': ss.now()}
        save_checkpoint(plan_path, plan)
    retry_rows = plan['retry_rows']
    if args.old:
        # Old catalog is context, not a fresh observation; copied baselines must not be re-imported.
        missing_old = {r['标准号'] for r in old_rows if r['标准号'] not in prior_status}
        if missing_old:
            ss.record_catalog(args.library, args.old, numbers=missing_old)
    ss.record_catalog(args.library, args.new)
    checkpoint_dir = output / 'status_checks'
    checkpoint_dir.mkdir(exist_ok=True)
    for row in removed + retry_rows:
        if args.stop_file and args.stop_file.exists():
            raise InterruptedError('用户暂停状态核验')
        if row['标准号'] in removed_numbers:
            with ss.connect(args.library) as db:
                ss.append(db, row, '待核验', '', plan['removed_at'], '目录移出', args.new, '已移出采集目录，等待详情核验；不能据此认定废止')
        checkpoint = checkpoint_dir / (row['官网记录ID'] + '.json')
        if checkpoint.exists():
            check = json.loads(checkpoint.read_text(encoding='utf-8'))
            with ss.connect(args.library) as db:
                ss.append(db, row, check['实测状态'], check['官网原始状态'], check['观测时间UTC'],
                          '官方详情核验', check['证据文件'], check['核验说明'])
            (checks if row['标准号'] in removed_numbers else rechecks).append(check)
            continue
        evidence = output / 'status_evidence' / (row['官网记录ID'] + '-' + str(time.time_ns()) + '.html')
        evidence.parent.mkdir(exist_ok=True)
        raw = None
        check = dict(row, 实测状态='', 官网原始状态='', 核验说明='', 观测时间UTC='', 证据文件=str(evidence.resolve()))
        try:
            with d.request(d.opener_for(row['官网记录ID'], args.insecure_official_tls), row['官网详情页']) as response:
                raw = response.read()
            evidence.write_bytes(raw)
            state, raw_state, issue = ss.parse_detail(raw, row['标准号'])
            check['官网原始状态'] = raw_state
            if row['标准号'] in new_by_number and state not in (new_by_number[row['标准号']]['状态'], '待核验'):
                state, issue = '待核验', f"目录状态为{new_by_number[row['标准号']]['状态']}，详情为{raw_state}，状态冲突"
            check['实测状态'] = state
            check['核验说明'] = issue or '官方详情明确状态'
        except Exception as exc:
            check['核验说明'] = str(exc)
            check['实测状态'] = '待核验'
            if raw is None:
                evidence.write_text(str(exc), encoding='utf-8')
        check['观测时间UTC'] = datetime.now(timezone.utc).isoformat()
        # Receipt first: a crash before/after the database commit replays the same observation.
        save_checkpoint(checkpoint, check)
        with ss.connect(args.library) as db:
            ss.append(db, row, check['实测状态'], check['官网原始状态'], check['观测时间UTC'],
                      '官方详情核验', evidence, check['核验说明'])
        (checks if row['标准号'] in removed_numbers else rechecks).append(check)
        print('Removed:', row['标准号'], check['实测状态'], check['核验说明'], flush=True)
    check_fields = fields + ['实测状态', '官网原始状态', '核验说明', '观测时间UTC', '证据文件']
    write_csv(output / '移出及状态核验.csv', check_fields, checks)
    write_csv(output / '历史状态复核.csv', check_fields, rechecks)
    ss.export(args.library, output)
    recorded = {}
    db_path = args.library.resolve() / 'download_state.sqlite3'
    if db_path.exists():
        with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            recorded = {r['hcno']: dict(r) for r in db.execute('SELECT * FROM results')}
    latest_status, _ = ss.views(args.library)
    pending = [r for r in new_rows if latest_status[r["标准号"]]["标准状态"] != "待核验" and r["状态"] in ("现行", "即将实施") and needs_download(r, recorded, args.library, args.retry_unavailable)]
    write_csv(output / '增量下载清单.csv', fields, pending)
    summary = {'old_count': len(old), 'new_count': len(new), 'added': len(added),
               'removed': len(removed), 'unchanged_ids': len(old.keys() & new.keys()),
               'changed_fields': len(changed), 'version_candidates': len(versions),
               'removed_statuses': dict(Counter(r['实测状态'] for r in checks)),
               'incremental_download_rows': len(pending), 'observed_at': datetime.now(timezone.utc).isoformat()}
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
