"""Only generated PDFs and isolated SQLite fixtures; never touches the real library."""
import csv
import json
import sqlite3
import subprocess
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import classification
import compare_catalogs as compare
import dashboard
import download as d
import library as lib
import movement as m
import standard_status as ss
import storage


class MovementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = TOOL.parent / '.codex-tmp' / ('movement-tests-' + uuid.uuid4().hex[:8])
        cls.base.mkdir(parents=True)

    def setUp(self):
        self.root = self.base / self._testMethodName
        self.root.mkdir()
        template = d.catalog_rows(TOOL / 'tests' / 'fixtures' / 'catalog.csv')[0]
        self.rows = [dict(template, 标准号=f'GB/T {99001+i}-2026', 官网记录ID=str(i+1)*32,
                          状态=state) for i, state in enumerate(('现行', '即将实施'))]
        for row in self.rows:
            row['官网详情页'] = d.BASE + 'newGbInfo?hcno=' + row['官网记录ID']
            file = self.root / d.filename(row)
            self.pdf(file)
            with d.connect(self.root) as db:
                d.save_result(db, row, 'downloaded', 'fixture', file.name, file.stat().st_size, 4)
            self.observe(row)
        self.catalog = self.root / 'catalog.csv'
        compare.write_csv(self.catalog, list(self.rows[0]), self.rows)
        lib.save_json(self.root / '.gb_tool/current.json', {'catalog': str(self.catalog)})
        self.original = {p.name: p.read_bytes() for p in self.root.glob('*.pdf')}
        self.history = (self.root / '.gb_tool/standard_status.sqlite3').read_bytes()

    def pdf(self, path):
        with d.fitz.open() as pdf:
            for i in range(4):
                pdf.new_page().insert_text((40, 40), 'Isolated PDF fixture ' + str(i))
            pdf.save(path)

    def observe(self, row, stamp='2026-11-27T00:00:00+00:00'):
        evidence = self.root / (row['官网记录ID'] + '.html')
        evidence.write_text('<title>国家标准|' + row['标准号'] + '</title><h1>' + row['标准号'] +
                            '</h1><div class="tdlist"><span>' + row['状态'] + '</span></div>', encoding='utf-8')
        ss.record_detail(self.root, row, evidence.read_bytes(), evidence, stamp)

    def plan(self, suffix='plan'):
        return m.plan(self.root, self.root / suffix)

    def event_count(self):
        with sqlite3.connect(self.root / 'download_state.sqlite3') as db:
            return db.execute('SELECT count(*) FROM file_events').fetchone()[0]

    def assert_original(self):
        for name, content in self.original.items():
            self.assertEqual((self.root / name).read_bytes(), content)
        self.assertEqual((self.root / '.gb_tool/standard_status.sqlite3').read_bytes(), self.history)

    def test_move_resume_rollback_and_no_repeat_download(self):
        plan = self.plan()
        m.main(['apply', '--plan', str(plan)])  # default is read-only
        self.assert_original()
        self.assertEqual(m.run(plan)['completed'], 2)
        self.assertTrue((plan.parent / 'download_state.before.sqlite3').exists())
        self.assertEqual(self.event_count(), 4)
        self.assertEqual(m.run(plan)['phase'], 'completed')
        self.assertEqual(self.event_count(), 4)
        records = lib.ledger(self.root)
        for row in self.rows:
            self.assertFalse(compare.needs_download(row, records, self.root))
        with patch.object(d, 'request', side_effect=AssertionError('不得联网重下已移动PDF')):
            self.assertEqual(d.main(['--catalog', str(self.catalog), '--output', str(self.root)]), 0)
            compare.main(['--old', str(self.catalog), '--new', str(self.catalog), '--library', str(self.root)])
        self.assertEqual(lib.read_json(self.root / 'comparison/summary.json')['incremental_download_rows'], 0)
        rows, counts = lib.inventory(self.root)
        self.assertEqual(counts, {'downloaded': 2})
        app = types.SimpleNamespace(selected=lambda title: rows[0], output=lambda: self.root)
        with patch.object(dashboard.os, 'startfile') as open_file:
            dashboard.App.open_pdf(app)
        self.assertEqual(Path(open_file.call_args.args[0]).parent.name, '01_现行')
        classified, _, missing = classification.reconcile(self.root)
        self.assertFalse(missing)
        self.assertTrue(all(r['核对结果'] == '匹配' for r in classified))
        # Catalog re-observation above is intentional, so preserve that new history for rollback checks.
        self.history = (self.root / '.gb_tool/standard_status.sqlite3').read_bytes()
        self.assertEqual(m.run(plan, rollback=True)['completed'], 2)
        self.assert_original()
        self.assertEqual(self.event_count(), 8)
        m.run(plan, rollback=True)
        self.assertEqual(self.event_count(), 8)
        with self.assertRaises(ValueError):
            m.run(plan)

    def test_cooperative_pause_blocks_download_then_resume(self):
        plan = self.plan()
        stop = self.root / '.gb_tool/stop.request'
        original = m.rename
        def pause(source, target):
            original(source, target); stop.touch()
        with patch.object(m, 'rename', side_effect=pause):
            self.assertEqual(m.run(plan)['phase'], 'paused')
        self.assertEqual(self.event_count(), 2)
        with self.assertRaisesRegex(RuntimeError, '实体整理'):
            d.main(['--catalog', str(self.catalog), '--output', str(self.root)])
        with self.assertRaisesRegex(RuntimeError, '实体整理'):
            lib.run_job(self.root)
        with self.assertRaisesRegex(RuntimeError, '实体整理'):
            classification.export(self.root)
        self.assertEqual(m.run(plan, resume=True)['phase'], 'completed')
        self.assertEqual(self.event_count(), 4)
        self.assertFalse((self.root / '.gb_tool/movement_pending.json').exists())
        with patch.object(m, 'rename', side_effect=pause):
            self.assertEqual(m.run(plan, rollback=True)['phase'], 'paused')
        self.assertEqual(m.run(plan, rollback=True, resume=True)['phase'], 'completed')
        self.assert_original()

    def test_crash_after_rename_and_during_rollback(self):
        plan = self.plan()
        original = m.rename
        def crash(source, target):
            original(source, target)
            raise RuntimeError('模拟文件已移动、账本提交前中断')
        script = (
            "import sys,os;sys.path.insert(0,sys.argv[1]);import movement as m;from pathlib import Path\n"
            "original=m.rename\n"
            "def abrupt(source,target):\n original(source,target)\n os._exit(73)\n"
            "m.rename=abrupt\nm.run(Path(sys.argv[2]))\n")
        child = subprocess.run([sys.executable, '-B', '-c', script, str(TOOL), str(plan)], capture_output=True)
        self.assertEqual(child.returncode, 73, child.stderr)
        self.assertEqual(self.event_count(), 1)
        with patch.object(m, 'rename', wraps=original) as renamed:
            m.run(plan)
        self.assertEqual(renamed.call_count, 1, '已完成重命名不能重复搬移')
        self.assertEqual(self.event_count(), 4)
        with patch.object(m, 'rename', side_effect=crash):
            with self.assertRaises(RuntimeError):
                m.run(plan, rollback=True)
        with patch.object(m, 'rename', wraps=original) as renamed:
            m.run(plan, rollback=True)
        self.assertEqual(renamed.call_count, 1)
        self.assert_original()
        self.assertEqual(self.event_count(), 8)

    def test_target_collision_preflight_and_runtime_preserve_both(self):
        first = self.rows[0]
        target = self.root / '01_现行' / d.filename(first)
        target.parent.mkdir(); target.write_bytes(b'Unrelated collision -- never overwrite')
        blocked_plan = self.plan('blocked-plan')
        self.assertFalse(lib.read_json(blocked_plan)['execution_ready'])
        with self.assertRaisesRegex(ValueError, '阻断'):
            m.run(blocked_plan)
        collision = target.read_bytes()
        target.rename(self.root / 'collision-held.txt')  # only an artificial fixture
        plan = self.plan()
        target.write_bytes(collision)
        with self.assertRaises(FileExistsError):
            m.run(plan)
        self.assertEqual(target.read_bytes(), collision)
        self.assert_original()
        m.run(plan, rollback=True)  # no intent was written, so this cancels without touching either PDF
        self.assertEqual(target.read_bytes(), collision)
        self.assert_original()

    def test_rollback_collision_stops_without_overwrite(self):
        plan = self.plan(); m.run(plan)
        source = self.root / d.filename(self.rows[-1])
        source.write_bytes(b'new unrelated file at former source')
        with self.assertRaises(FileExistsError):
            m.run(plan, rollback=True)
        self.assertEqual(source.read_bytes(), b'new unrelated file at former source')
        self.assertTrue((self.root / '02_即将实施' / source.name).exists())
        source.rename(self.root / 'rollback-collision-held.txt')
        m.run(plan, rollback=True)
        self.assert_original()

    def test_path_escape_junction_changed_plan_and_stale_basis(self):
        for rel in ('../outside.pdf', 'C:/outside.pdf', 'C:outside.pdf', 'name.pdf:stream', 'dir./file.pdf'):
            with self.assertRaises(ValueError):
                storage.path(self.root, rel)
        plan = self.plan()
        value = lib.read_json(plan); value['entries'][0]['target'] = '../escape.pdf'
        lib.save_json(plan, value)
        with self.assertRaisesRegex(ValueError, '计划已改变'):
            m.run(plan)
        plan2 = self.plan('plan2')
        row = dict(self.rows[0], 状态='废止')
        self.observe(row, '2026-11-27T01:00:00+00:00')
        with self.assertRaisesRegex(ValueError, '观测已改变'):
            m.run(plan2)
        self.assertFalse((self.root / '.gb_tool/movement_pending.json').exists())

    def test_junction_rejected(self):
        outside = self.base / ('outside-' + uuid.uuid4().hex[:8]); outside.mkdir()
        link = self.root / 'linked'
        created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True)
        if created.returncode:
            self.skipTest('沙箱不允许创建Junction；需单独正常权限复测：' + created.stderr.decode('gbk', errors='replace'))
        with self.assertRaisesRegex(ValueError, '连接'):
            storage.path(self.root, 'linked/escape.pdf')

    def test_shared_lock_and_changed_file_identity(self):
        plan = self.plan()
        with storage.writer_lock(self.root):
            with self.assertRaises(RuntimeError):
                m.run(plan)
            with self.assertRaises(RuntimeError):
                d.main(['--catalog', str(self.catalog), '--output', str(self.root)])
        source = self.root / d.filename(self.rows[0])
        source.write_bytes(source.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, '身份'):
            m.run(plan)
        self.assertTrue(source.exists())
        self.assertFalse((self.root / '01_现行' / source.name).exists())

    def test_new_download_uses_classified_path_and_future_state_does_not_move_existing(self):
        plan = self.plan(); m.run(plan)
        row = dict(self.rows[1], 标准号='GB/T 99009-2026', 官网记录ID='9'*32)
        row['官网详情页'] = d.BASE + 'newGbInfo?hcno=' + row['官网记录ID']
        self.observe(row)
        compare.write_csv(self.catalog, list(row), self.rows + [row])
        def fetched(row, target, ocr, insecure):
            self.pdf(target); return target.stat().st_size, 4
        fake_ocr = types.SimpleNamespace(DdddOcr=lambda **kwargs: object())
        with patch.object(d, 'detail', return_value=(True, '')), patch.object(d, 'download', side_effect=fetched), patch.dict(sys.modules, {'ddddocr': fake_ocr}):
            self.assertEqual(d.main(['--catalog', str(self.catalog), '--output', str(self.root)]), 0)
        self.assertTrue((self.root / '02_即将实施' / d.filename(row)).exists())
        self.assertFalse((self.root / d.filename(row)).exists())
        with patch.object(d, 'detail', side_effect=AssertionError('不能重复下载')):
            self.assertEqual(d.main(['--catalog', str(self.catalog), '--output', str(self.root)]), 0)
        self.observe(dict(self.rows[1], 状态='现行'), '2026-11-27T01:00:00+00:00')
        preview, _, _ = classification.reconcile(self.root)
        changed = next(r for r in preview if r['标准号'] == self.rows[1]['标准号'])
        self.assertIn('02_即将实施', changed['原路径'])
        self.assertIn('01_现行', changed['预览目标路径'])
        self.assertFalse(compare.needs_download(self.rows[1], lib.ledger(self.root), self.root))

    def test_retired_and_review_paths_keep_status_history(self):
        for i,state in enumerate(('废止','待核验'),3):
            row=dict(self.rows[0],标准号=f'GB/T {99000+i}-2026',官网记录ID=str(i)*32,状态=state)
            row['官网详情页']=d.BASE+'newGbInfo?hcno='+row['官网记录ID']
            file=self.root/d.filename(row);self.pdf(file)
            with d.connect(self.root) as db:
                d.save_result(db,row,'downloaded','fixture',file.name,file.stat().st_size,4)
            self.observe(row)
        history=(self.root/'.gb_tool/standard_status.sqlite3').read_bytes()
        plan=self.plan();self.assertEqual(m.run(plan)['completed'],4)
        self.assertTrue((self.root/'03_废止'/'GBT 99003-2026.pdf').exists())
        self.assertTrue((self.root/'04_待核验'/'GBT 99004-2026.pdf').exists())
        self.assertEqual((self.root/'.gb_tool/standard_status.sqlite3').read_bytes(),history)

    def test_legacy_schema_migration_and_path_retention(self):
        old_root = self.root / 'legacy'; old_root.mkdir()
        with sqlite3.connect(old_root / 'download_state.sqlite3') as db:
            db.execute('CREATE TABLE results(hcno TEXT PRIMARY KEY,number TEXT,category TEXT,state TEXT,reason TEXT,filename TEXT,bytes INTEGER,pages INTEGER,observed_at TEXT)')
            row = self.rows[0]
            db.execute('INSERT INTO results VALUES(?,?,?,?,?,?,?,?,?)', (row['官网记录ID'],row['标准号'],row['类别'],'downloaded','old',d.filename(row),1234,4,'old-time'))
        before=(old_root/'download_state.sqlite3').read_bytes()
        self.assertEqual(d.main(['--status','--catalog',str(self.catalog),'--output',str(old_root)]),0)
        self.assertEqual((old_root/'download_state.sqlite3').read_bytes(),before)
        with d.connect(old_root) as db:
            db.execute('UPDATE results SET relative_path=?', ('01_现行/' + d.filename(row),))
            db.commit()
            d.save_result(db,row,'downloaded','refresh',d.filename(row),1234,4)
        self.assertEqual(lib.ledger(old_root)[row['官网记录ID']]['relative_path'], '01_现行/' + d.filename(row))


if __name__ == '__main__':
    unittest.main(verbosity=2)
