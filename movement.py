"""Frozen movement plans with Windows no-overwrite renames and recoverable ledger commits.

No operation executes by default. Production execution requires separate user authorization.
"""
import argparse
import csv
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

import classification
import download as d
import library as lib
import standard_status as ss
import storage


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def basis(row):
    return {key: row.get(key, '') for key in
            ('标准号', '官网记录ID', '标准状态', '核验时间UTC', '官方来源', '证据文件')}


def plan(root, directory, numbers=None):
    root, directory = root.resolve(), directory.resolve()
    with storage.writer_lock(root):
        storage.require_no_movement(root)
        rows, _, missing = classification.reconcile(root)
        latest, _ = ss.views(root)
        records = lib.ledger(root)
        selected = [r for r in rows if numbers is None or r['标准号'] in numbers]
        if numbers and set(numbers) != {r['标准号'] for r in selected}:
            raise ValueError('所选标准没有唯一对应本地PDF')
        entries, blocked, evidence_hashes = [], [], {}
        catalog_evidence = {}
        for row in selected:
            record = records.get(row['官网记录ID'], {})
            status = latest.get(row['标准号'], {})
            try:
                if not record or record['state'] != 'downloaded' or record['number'] != row['标准号']:
                    raise ValueError('下载账本或身份不匹配')
                if row['分类'] != status.get('标准状态') or record['hcno'] != status.get('官网记录ID'):
                    raise ValueError('分类与官方状态身份不匹配')
                source = storage.pdf_path(root, record, d.filename(status))
                target = storage.path(root, str(Path(storage.FOLDERS[row['分类']]) / source.name))
                if source.stat().st_size != record['bytes']:
                    raise ValueError('文件大小与账本不符')
                if source == target:
                    continue
                if target.exists():
                    raise ValueError('目标同名冲突；保留双方，须单独隔离核验')
                evidence = Path(row['证据文件'])
                if not evidence.is_file() or not row['官方来源'] or not row['核验时间UTC']:
                    raise ValueError('官方依据或证据文件缺失')
                if row['分类'] != '待核验':
                    if evidence.suffix.lower() == '.html':
                        confirmed, _, issue = ss.parse_detail(evidence.read_bytes(), row['标准号'])
                        if confirmed != row['分类'] or issue:
                            raise ValueError('详情证据不能确认该标准身份及分类')
                    elif evidence.suffix.lower() == '.csv':
                        if str(evidence) not in catalog_evidence:
                            with evidence.open(encoding='utf-8-sig', newline='') as stream:
                                catalog_evidence[str(evidence)] = {(r['标准号'], r['官网记录ID'], r['状态']) for r in csv.DictReader(stream)}
                        if (row['标准号'], row['官网记录ID'], row['分类']) not in catalog_evidence[str(evidence)]:
                            raise ValueError('目录证据与分类不一致')
                    else:
                        raise ValueError('确认状态缺少可解析的官方目录或详情证据')
                if str(evidence) not in evidence_hashes:
                    evidence_hashes[str(evidence)] = hashlib.sha256(evidence.read_bytes()).hexdigest()
                entries.append({'hcno': record['hcno'], 'number': record['number'],
                                'source': str(source.relative_to(root)), 'target': str(target.relative_to(root)),
                                'identity': storage.identity(source), 'basis': basis(status)})
            except (OSError, ValueError) as exc:
                blocked.append(dict(row, 阻断原因=str(exc)))
        for key in ('source', 'target', 'hcno'):
            if len({r[key].casefold() for r in entries}) != len(entries):
                raise ValueError('计划包含重复源、目标或官网ID')
        if missing:
            blocked.extend({'标准号': r['number'], '阻断原因': '下载账本成功但文件未匹配'} for r in missing)
        value = {'id': uuid.uuid4().hex, 'library': str(root), 'created_at': ss.now(),
                 'entries': entries, 'blocked': blocked, 'evidence_hashes': evidence_hashes,
                 'execution_ready': bool(entries) and not blocked,
                 'scope': '基于保存的官方观测；执行前若状态观测变化则拒绝旧计划'}
        value['digest'] = digest(value)
        directory.mkdir(parents=True, exist_ok=False)
        lib.save_json(directory / 'plan.json', value)
        fields = ['标准号', '官网记录ID', '原相对路径', '目标相对路径', '官方状态', '核验时间UTC', '官方来源', '证据文件']
        with (directory / '待移动清单.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream); writer.writerow(fields)
            for entry in entries:
                b = entry['basis']
                writer.writerow([entry['number'], entry['hcno'], entry['source'], entry['target'],
                                 b['标准状态'], b['核验时间UTC'], b['官方来源'], b['证据文件']])
        lib.save_json(directory / 'blocked.json', blocked)
        return directory / 'plan.json'


def load_plan(path):
    value = lib.read_json(path)
    checksum = value.pop('digest')
    if digest(value) != checksum:
        raise ValueError('冻结计划已改变；请重新预检')
    value['digest'] = checksum
    if not value['execution_ready']:
        raise ValueError('计划有阻断项或没有待移动文件，禁止执行')
    return value


def event(db, plan_hash, entry, direction, stage, source, target):
    db.execute('INSERT OR IGNORE INTO file_events(plan_hash,hcno,direction,stage,source,target,at) VALUES (?,?,?,?,?,?,?)',
               (plan_hash, entry['hcno'], direction, stage, source, target, ss.now()))


def rename(source, target):
    if os.name != 'nt':
        raise RuntimeError('实体整理仅支持Windows同卷不覆盖重命名')
    target.parent.mkdir(parents=True, exist_ok=True)
    # os.rename on Windows refuses existing targets; os.replace must not be used here.
    source.rename(target)


def run(plan_path, rollback=False, stop_file=None, resume=False):
    value = load_plan(plan_path)
    root = Path(value['library']).resolve()
    direction = 'rollback' if rollback else 'forward'
    marker = root / '.gb_tool' / 'movement_pending.json'
    stop_file = stop_file or root / '.gb_tool' / 'stop.request'
    with storage.writer_lock(root):
        pending = lib.read_json(marker)
        if pending and pending['digest'] != value['digest']:
            raise RuntimeError('另一整理批次尚未完成，请先续跑或回滚该批次')
        if resume:
            stop_file.unlink(missing_ok=True)
        latest, _ = ss.views(root)
        if not rollback:
            for entry in value['entries']:
                if basis(latest.get(entry['number'], {})) != entry['basis']:
                    raise ValueError('官方状态或观测已改变，旧计划不可继续：' + entry['number'])
            for evidence, checksum in value['evidence_hashes'].items():
                if hashlib.sha256(Path(evidence).read_bytes()).hexdigest() != checksum:
                    raise ValueError('官方证据内容发生变化')
        backup = plan_path.parent / 'download_state.before.sqlite3'
        if not backup.exists():
            with closing(sqlite3.connect((root / 'download_state.sqlite3').as_uri() + '?mode=ro', uri=True)) as source_db:
                with closing(sqlite3.connect(backup)) as backup_db:
                    source_db.backup(backup_db)
        with d.connect(root) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS file_events (
                id INTEGER PRIMARY KEY, plan_hash TEXT NOT NULL, hcno TEXT NOT NULL,
                direction TEXT NOT NULL, stage TEXT NOT NULL, source TEXT NOT NULL,
                target TEXT NOT NULL, at TEXT NOT NULL, UNIQUE(plan_hash,hcno,direction,stage))''')
            db.commit()
            if not rollback and db.execute("SELECT 1 FROM file_events WHERE plan_hash=? AND direction='rollback'",
                                           (value['digest'],)).fetchone():
                raise ValueError('本计划已进入回滚，不能重新正向执行；请生成新计划')
            # Mark before any intent/rename: paused or interrupted movements block download workers.
            lib.save_json(marker, {'plan': str(plan_path.resolve()), 'digest': value['digest'], 'direction': direction})
            db.row_factory = sqlite3.Row
            entries = list(reversed(value['entries'])) if rollback else value['entries']
            try:
                for entry in entries:
                    if stop_file.exists():
                        return report(db, value, plan_path.parent, direction, 'paused')
                    source_rel, target_rel = ((entry['target'], entry['source']) if rollback
                                              else (entry['source'], entry['target']))
                    source = storage.path(root, source_rel)
                    target = storage.path(root, target_rel)
                    if source.name != target.name or source.suffix.lower() != '.pdf':
                        raise ValueError('移动不能改名或处理非PDF文件')
                    events = db.execute('SELECT * FROM file_events WHERE plan_hash=? AND hcno=?',
                                        (value['digest'], entry['hcno'])).fetchall()
                    stages = {(r['direction'], r['stage']) for r in events}
                    record_row = db.execute('SELECT * FROM results WHERE hcno=?', (entry['hcno'],)).fetchone()
                    if not record_row or record_row['number'] != entry['number'] or record_row['state'] != 'downloaded':
                        raise ValueError('下载账本身份或状态改变')
                    record = dict(record_row)
                    if record['filename'] != Path(entry['source']).name or record['bytes'] != entry['identity'][2]:
                        raise ValueError('规范文件名或账本大小已改变')
                    if Path(entry['target']) != Path(storage.FOLDERS[entry['basis']['标准状态']]) / record['filename']:
                        raise ValueError('目标目录与冻结分类不一致')
                    location = str(Path(storage.relative(record)))
                    last = db.execute("SELECT plan_hash FROM file_events WHERE hcno=? AND stage='done' ORDER BY id DESC LIMIT 1",
                                      (entry['hcno'],)).fetchone()
                    if (direction, 'done') in stages:
                        if last and last[0] != value['digest']:
                            raise ValueError('文件已被后续批次整理，不可重放旧批次')
                        if source.exists() or not target.exists() or storage.identity(target) != entry['identity'] or location != target_rel:
                            raise ValueError('已完成条目的文件或账本发生变化')
                        continue
                    if rollback and ('forward', 'intent') not in stages:
                        # This plan never touched the file; rollback must not move it.
                        continue
                    if last and last[0] != value['digest'] and ('forward', 'done') in stages:
                        raise ValueError('文件已被后续批次整理，不能回滚旧批次')
                    if location not in (source_rel, target_rel):
                        raise ValueError('实际路径已改变，禁止使用过期计划')
                    if source.exists() and target.exists():
                        raise FileExistsError('目标同名冲突；双方均保留，停止并单独隔离核验：' + str(target))
                    if not source.exists():
                        # Recover only our recorded rename, or cancel a forward intent that never moved.
                        recovery = (direction, 'intent') in stages or (rollback and ('forward', 'intent') in stages)
                        if not recovery or not target.exists() or storage.identity(target) != entry['identity']:
                            raise ValueError('源缺失，且目标不是本批可确认的移动结果')
                    else:
                        if location != source_rel or storage.identity(source) != entry['identity']:
                            raise ValueError('源文件身份、大小或修改时间改变')
                        if source.stat().st_dev != root.stat().st_dev:
                            raise ValueError('仅允许库内同卷移动')
                        with db:
                            event(db, value['digest'], entry, direction, 'intent', source_rel, target_rel)
                        rename(source, target)
                    if storage.identity(target) != entry['identity']:
                        raise ValueError('移动后的文件身份不一致')
                    with db:
                        event(db, value['digest'], entry, direction, 'intent', source_rel, target_rel)
                        db.execute('UPDATE results SET relative_path=? WHERE hcno=?', (target_rel, entry['hcno']))
                        event(db, value['digest'], entry, direction, 'done', source_rel, target_rel)
                result = report(db, value, plan_path.parent, direction, 'completed')
                marker.unlink()
                return result
            except BaseException as exc:
                report(db, value, plan_path.parent, direction, 'blocked', str(exc))
                raise


def report(db, value, directory, direction, phase, error=''):
    rows = [dict(r) for r in db.execute('SELECT * FROM file_events WHERE plan_hash=? ORDER BY id', (value['digest'],))]
    with (directory / '移动历史.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['id', 'plan_hash', 'hcno', 'direction', 'stage', 'source', 'target', 'at'])
        writer.writeheader(); writer.writerows(rows)
    result = {'plan': value['id'], 'direction': direction, 'phase': phase, 'error': error,
              'completed': sum(r['direction'] == direction and r['stage'] == 'done' for r in rows),
              'planned': len(value['entries']), 'updated_at': ss.now()}
    lib.save_json(directory / 'execution.json', result)
    with (directory / 'execution_history.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(result, ensure_ascii=False) + '\n')
        stream.flush(); os.fsync(stream.fileno())
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'apply', 'rollback'))
    parser.add_argument('--library', type=Path)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--number', action='append')
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--execute', action='store_true', help='实际移动；真实库必须另行获得用户授权')
    parser.add_argument('--resume', action='store_true', help='显式清除本批安全暂停请求并续跑')
    args = parser.parse_args(argv)
    if args.action == 'plan':
        if not args.library:
            parser.error('plan需要--library')
        directory = args.directory or args.library / '更新记录' / ('实体整理-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        print(plan(args.library, directory, args.number))
    else:
        if not args.plan:
            parser.error('需要--plan')
        value = load_plan(args.plan)
        if not args.execute:
            print(f"仅预览：{len(value['entries'])} 项；未执行任何移动。执行需--execute及独立用户授权。")
            return 0
        result = run(args.plan, rollback=args.action == 'rollback', resume=args.resume)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result['phase'] == 'paused' else 0


if __name__ == '__main__':
    raise SystemExit(main())
