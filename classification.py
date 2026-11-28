"""Read-only PDF reconciliation and four-state move previews; never moves files."""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import download as d
import standard_status as ss
import storage

FOLDERS = storage.FOLDERS
FIELDS = ['标准号', '标准名称', '分类', '核对结果', '下载状态', '原路径', '预览目标路径',
          '移动条件', '官网记录ID', '官方来源', '核验时间UTC', '证据文件', '说明']


def reconcile(output):
    import library as lib
    latest, _ = ss.views(output)
    records = lib.ledger(output)
    by_file = defaultdict(list)
    for record in records.values():
        by_file[str(Path(storage.relative(record))).casefold()].append(record)
    items, excluded, found = [], [], set()
    # Only PDF files: operational metadata under .gb_tool is not library content.
    for path in sorted(output.rglob('*.pdf')):
        relative = path.relative_to(output)
        storage.pdf_path(output, {'filename': str(relative)})
        if '.gb_tool' in relative.parts:
            continue
        candidates = by_file.get(str(relative).casefold(), [])
        if len(candidates) == 1 and candidates[0]['category'] == '国家标准外文版':
            excluded.append({'原路径': str(path), '说明': '外文版账本明确标记；保留原文件'})
            continue
        record = candidates[0] if len(candidates) == 1 else {}
        number = record.get('number', '')
        status = latest.get(number, {})
        state, issues = status.get('标准状态', '待核验'), []
        if not record:
            issues.append('本地文件未唯一匹配下载账本')
            number = re.sub(r'^GBT ', 'GB/T ', re.sub(r'^GBZ ', 'GB/Z ', path.stem))
        else:
            found.add(record['hcno'])
            if record['state'] != 'downloaded':
                issues.append('文件存在但账本未记录下载成功')
            if record['bytes'] != path.stat().st_size:
                issues.append('文件大小与账本不符')
            if not status or status.get('官网记录ID') != record['hcno']:
                issues.append('状态账本身份缺失或与下载账本不匹配')
            elif d.filename(status) != path.name or status['标准号'] != number:
                issues.append('文件名、标准号或年份不匹配')
        if state == '待核验':
            issues.append(status.get('状态说明') or '没有明确官方状态')
        if issues:
            state = '待核验'
        destination = output / FOLDERS[state] / path.name
        condition = '仅预览，尚未授权移动'
        if destination == path:
            condition = '已在目标位置，无需移动'
        elif destination.exists():
            condition = '目标同名冲突；须先隔离核验，禁止覆盖'
        items.append({'标准号': number, '标准名称': status.get('标准名称', ''), '分类': state,
                      '核对结果': '待核验' if issues else '匹配', '下载状态': record.get('state', 'untracked'),
                      '原路径': str(path), '预览目标路径': str(destination), '移动条件': condition,
                      '官网记录ID': record.get('hcno', ''), '官方来源': status.get('官方来源', ''),
                      '核验时间UTC': status.get('核验时间UTC', ''), '证据文件': status.get('证据文件', ''),
                      '说明': '；'.join(issues) or '下载账本、文件名、字节数及官方状态身份一致；未逐页核验内容'})
    targets = Counter(r['预览目标路径'].casefold() for r in items)
    for row in items:
        if targets[row['预览目标路径'].casefold()] > 1:
            row['移动条件'] = '多个源文件目标重名；须先隔离核验，禁止覆盖'
    missing = [dict(r) for r in records.values() if r['category'] != '国家标准外文版'
               and r['state'] == 'downloaded' and r['hcno'] not in found]
    return items, excluded, missing


def export(output, directory=None):
    import library as lib
    storage.require_no_movement(output)
    directory = directory or output / '更新记录' / ('分类核对-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    directory.mkdir(parents=True, exist_ok=False)
    items, excluded, missing = reconcile(output)
    def write(name, fields, rows):
        with (directory / name).open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader(); writer.writerows(rows)
    write('全部PDF核对及待移动预览.csv', FIELDS, items)
    for state, folder in FOLDERS.items():
        write(folder + '.csv', FIELDS, [r for r in items if r['分类'] == state])
    write('外文版排除清单.csv', ['原路径', '说明'], excluded)
    write('账本成功但文件未匹配.csv', list(missing[0]) if missing else ['hcno', 'number', 'filename'], missing)
    summary = {'generated_at': ss.now(), 'pdf_counts': {state: sum(r['分类'] == state for r in items) for state in ss.STATES},
               'classified_pdfs': len(items), 'foreign_excluded': len(excluded), 'missing_downloads': len(missing),
               'execution_ready': False, 'pdfs_moved': 0,
               'scope': '基于已有官方观测的离线分类；不探测观测后的官网变化；未知身份文件计入待核验，不推定中文或废止'}
    lib.save_json(directory / 'summary.json', summary)
    lib.save_json(output / '.gb_tool' / 'classification.json', {'directory': str(directory.resolve())})
    return directory, summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    import library as lib
    if lib.is_running(args.output):
        raise RuntimeError('更新任务运行中，请暂停或完成后再分类')
    directory, summary = export(args.output.resolve())
    print(directory)
    print(json.dumps(summary, ensure_ascii=False))
