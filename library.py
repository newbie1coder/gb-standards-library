"""Per-library snapshots, incremental jobs and read-only panel data."""
import json
import os
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

import download as d
import standard_status as ss
import storage
from compare_catalogs import needs_download, write_csv

TOOL = Path(__file__).resolve().parent
BASELINE = TOOL / 'baseline' / '现行国家标准清单.csv'


def command(script, args=()):
    if getattr(sys, 'frozen', False):
        return [str(Path(sys.executable).with_name('GBStandardsWorker.exe')), '--worker', script, *map(str, args)]
    return [sys.executable, '-u', '-B', str(TOOL / script), *map(str, args)]


def read_json(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.json.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def current_catalog(output):
    marker = read_json(output / '.gb_tool' / 'current.json')
    if marker:
        return Path(marker['catalog'])
    if BASELINE.exists() and output.resolve() == d.OUTPUT.resolve() and (output / 'download_state.sqlite3').exists():
        return BASELINE
    return None


def ledger(output):
    path = output / 'download_state.sqlite3'
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {r['hcno']: dict(r) for r in db.execute('SELECT * FROM results')}


def inventory(output, catalog=None, verify_files=True):
    catalog = catalog or current_catalog(output)
    rows = d.catalog_rows(catalog) if catalog else []
    supplement = read_json(output / '.gb_tool' / 'upcoming.json')
    if supplement and catalog == current_catalog(output):
        ids = {r['官网记录ID'] for r in rows}
        rows += [r for r in d.catalog_rows(Path(supplement['catalog']), allow_empty=True) if r['官网记录ID'] not in ids]
    records = ledger(output)
    items = []
    for row in rows:
        if row['类别'] == '国家标准外文版':
            continue
        prev = records.get(row['官网记录ID'], {})
        state, reason = prev.get('state', 'pending'), prev.get('reason', '')
        if verify_files and state == 'downloaded' and needs_download(row, records, output):
            state, reason = 'pending', '本地文件缺失、大小或文件名与账本不符'
        if row['状态'] not in ('现行', '即将实施') and state != 'downloaded':
            state, reason = 'deferred', '官方状态需核验；暂缓自动下载'
        items.append(dict(row, 结果=state, 原因=reason, 文件名=prev.get('filename', d.filename(row)), 实际相对路径=storage.relative(prev) if prev else d.filename(row)))
    return items, dict(Counter(r['结果'] for r in items))


def snapshot_view(output, verify_files=True):
    rows, counts = inventory(output, verify_files=verify_files)
    cat = current_catalog(output)
    run = cat.parent if cat else None
    changes = read_json(run / 'comparison' / 'summary.json', {}) if run else {}
    latest, history = ss.views(output)
    for row in rows:
        status = latest.get(row['标准号'], {})
        row.update({key: status.get(key, '') for key in ('标准状态', '上次确认状态', '核验时间UTC', '状态说明')})
    records = ledger(output)
    for row in latest.values():
        row['下载状态'] = records.get(row['官网记录ID'], {}).get('state', 'pending')
    return {'rows': rows, 'counts': counts, 'catalog': str(cat) if cat else '',
            'standard_status': list(latest.values()), 'status_history': history,
            'changes': changes, 'run': str(run) if run else '',
            'job': read_json(output / '.gb_tool' / 'latest_job.json', {})}


def is_running(output):
    import msvcrt
    path = output / '.gb_tool' / 'worker.lock'
    if not path.exists():
        return False
    with path.open('r+b') as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    return False


def run_job(output, resume=False, insecure=False, retry_unavailable=False, import_baseline=False):
    """Hold an OS lock; child stages share a cooperative stop file."""
    output = output.resolve()
    with storage.writer_lock(output):
        storage.require_no_movement(output)
        return _run_locked(output, resume, insecure, retry_unavailable, import_baseline)


def _run_locked(output, resume, insecure, retry_unavailable, import_baseline):
    meta = output / '.gb_tool'
    stop = meta / 'stop.request'
    stop.unlink(missing_ok=True)
    pointer = meta / 'latest_job.json'
    previous = read_json(pointer, {})
    if resume:
        if not previous or previous.get('phase') == 'completed':
            raise ValueError('没有未完成任务；请使用“检查更新”')
        run = Path(previous['run'])
        state = read_json(run / 'job.json')
        retry_unavailable = state['retry_unavailable']
    else:
        run = meta / 'runs' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        run.mkdir(parents=True)
        old = current_catalog(output)
        supplement = read_json(meta / 'upcoming.json')
        if old and supplement:
            old_rows = d.catalog_rows(old)
            known = {r['官网记录ID'] for r in old_rows}
            extra = [r for r in d.catalog_rows(Path(supplement['catalog']), allow_empty=True) if r['官网记录ID'] not in known]
            if extra:
                old = run / 'previous_catalog.csv'
                write_csv(old, list(old_rows[0]), old_rows + extra)
        state = {'run': str(run), 'old_catalog': str(old) if old else '', 'phase': 'starting',
                 'collected': False, 'compared': False, 'collect_upcoming': True, 'retry_unavailable': retry_unavailable}
    catalog = run / '现行国家标准清单.csv'
    combined = run / '中文采集清单.csv'

    def status(phase, message):
        state.update(phase=phase, message=message, observed_at=datetime.now().astimezone().isoformat())
        save_json(run / 'job.json', state)
        save_json(pointer, state)
        print(message, flush=True)

    def stage(script, args):
        if stop.exists():
            raise InterruptedError('已安全暂停')
        cmd = command(script, args)
        cmd += ['--stop-file', str(stop)]
        if script == 'download.py':
            cmd += ['--lock-held']
        if insecure:
            cmd += ['--insecure-official-tls']
        with (run / 'run.log').open('a', encoding='utf-8') as log:
            env = dict(os.environ, PYTHONIOENCODING='utf-8')
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding='utf-8', errors='replace', env=env,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as child:
                for line in child.stdout:
                    log.write(line); log.flush()
                    print(line, end='', flush=True)
                code = child.wait()
        if stop.exists() or code == 2:
            raise InterruptedError('已安全暂停，已完成文件与分页检查点保留')
        if code:
            raise RuntimeError(f'{script} 未全部完成；请查看日志并续跑')

    try:
        if not state['collected']:
            if import_baseline:
                if output != d.OUTPUT.resolve():
                    raise ValueError('导入旧快照仅适用于现有 E:\\GB_renew_pdf 库')
                import shutil
                shutil.copy2(BASELINE, catalog)
                state['baseline_import'] = True
            else:
                status('collecting', '正在获取中文现行目录（强制、推荐、指导性文件）')
                stage('catalog.py', ['--output', run])
            state['collected'] = True
        if state.get('collect_upcoming') and not state.get('baseline_import') and not state.get('upcoming_collected'):
            status('collecting_upcoming', '正在获取中文即将实施目录；保留现行与即将实施独立快照')
            stage('catalog.py', ['--output', run / 'upcoming', '--status', 'TOBEIMP'])
            state['upcoming_collected'] = True
        if state.get('upcoming_collected'):
            if not combined.exists():
                current_rows = d.catalog_rows(catalog)
                upcoming_rows = d.catalog_rows(run / 'upcoming' / '即将实施国家标准清单.csv', allow_empty=True)
                merged = current_rows + upcoming_rows
                if len({r['官网记录ID'] for r in merged}) != len(merged):
                    raise ValueError('现行与即将实施目录记录ID重叠，请重新采集核验')
                write_csv(combined, list(current_rows[0]), merged)
            catalog = combined
        if not state['compared']:
            status('comparing', '正在生成新增、移出及版本变化清单，并核验移出状态')
            args = ['--new', catalog, '--library', output]
            if state['old_catalog']:
                args += ['--old', state['old_catalog']]
            if retry_unavailable:
                args += ['--retry-unavailable']
            stage('compare_catalogs.py', args)
            state['compared'] = True
        save_json(meta / 'current.json', {'catalog': str(catalog)})
        if state.get('upcoming_collected'):
            save_json(meta / 'upcoming.json', {'catalog': str(run / 'upcoming' / '即将实施国家标准清单.csv')})
        status('downloading', '正在增量下载；已下载且账本匹配的文件跳过')
        args = ['--catalog', run / 'comparison' / '增量下载清单.csv', '--output', output]
        if retry_unavailable:
            args += ['--retry-unavailable']
        stage('download.py', args)
        ss.export(output, run / 'comparison')
        import classification
        classification.export(output)
        items, counts = inventory(output, catalog)
        write_csv(run / '当前中文库结果.csv', list(items[0]), items)
        save_json(run / 'verification.json', {'total': len(items), 'states': counts,
                                             'scope': '中文；目录及账本、文件存在性和大小核对，非逐页语义验收'})
        if counts.get('failed', 0) or counts.get('pending', 0):
            raise RuntimeError('仍有失败或待处理条目，请查看结果并续跑')
        status('completed', f'更新完成：中文目录 {len(items)} 项；已下载 {counts.get("downloaded",0)}；不可下载 {counts.get("unavailable",0)}')
        return 0
    except InterruptedError as exc:
        status('paused', str(exc))
        return 2
    except Exception as exc:
        status('error', str(exc))
        return 1
