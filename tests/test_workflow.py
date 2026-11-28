"""Small offline integration checks; no production ledger or website writes."""
import csv
import io
import json
import shutil
import sqlite3
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import download as d
import library as lib
import compare_catalogs as compare
import catalog
import standard_status as ss
import classification


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = TOOL.parent / '.codex-tmp' / ('gb-desktop-tests-' + uuid.uuid4().hex[:8])
        cls.root.mkdir(parents=True)
        cls.rows = d.catalog_rows(TOOL / 'tests' / 'fixtures' / 'catalog.csv')[:2]

    def setUp(self):
        self.path = self.root / self._testMethodName
        self.path.mkdir()

    def write(self, name, rows):
        p = self.path / name
        compare.write_csv(p, list(self.rows[0]), rows)
        return p

    def pdf(self, row):
        path = self.path / d.filename(row)
        with d.fitz.open() as pdf:
            for i in range(4):
                page = pdf.new_page()
                page.insert_text((40,40), f'PDF fixture page {i}')
            pdf.save(path)
        self.assertGreater(path.stat().st_size, 1000)
        return path

    def test_download_chinese_only_custom_path_and_stop(self):
        zh = dict(self.rows[0]); foreign = dict(zh, 类别='国家标准外文版', 语种='EN', 状态='Published', 官网记录ID='F'*32)
        foreign['官网详情页'] = d.BASE + 'newGbInfo?hcno=' + foreign['官网记录ID']
        csv_path = self.write('mixed.csv', [zh, foreign])
        self.pdf(zh)
        code = d.main(['--catalog',str(csv_path),'--output',str(self.path)])
        self.assertEqual(code,0)
        self.assertEqual(set(lib.ledger(self.path)),{zh['官网记录ID']})
        stop=self.path/'stop';stop.touch()
        self.assertEqual(d.main(['--catalog',str(csv_path),'--output',str(self.path),'--stop-file',str(stop)]),2)

    def test_diff_status_and_file_integrity_selection(self):
        old = dict(self.rows[0]);new = dict(old)
        new['标准号']=old['标准号'][:-4]+'2099';new['官网记录ID']='E'*32
        new['官网详情页']=d.BASE+'newGbInfo?hcno='+new['官网记录ID']
        oldpath=self.write('old.csv',[old]);newpath=self.write('new.csv',[new])
        raw=('<title>国家标准|'+old['标准号']+'</title><h1>标准号：'+old['标准号']+'</h1><div class="tdlist"><span>废止</span></div>').encode()
        with patch.object(d,'request',return_value=io.BytesIO(raw)):
            compare.main(['--old',str(oldpath),'--new',str(newpath),'--library',str(self.path)])
        summary=lib.read_json(self.path/'comparison/summary.json')
        self.assertEqual((summary['added'],summary['removed'],summary['version_candidates']),(1,1,1))
        self.assertEqual(summary['removed_statuses'],{'废止':1})
        records={new['官网记录ID']:{'state':'downloaded','filename':d.filename(new),'bytes':10000}}
        self.assertTrue(compare.needs_download(new,records,self.path))
        file=self.pdf(new);records[new['官网记录ID']]['bytes']=file.stat().st_size
        self.assertFalse(compare.needs_download(new,records,self.path))
        records[new['官网记录ID']]['bytes']+=1
        self.assertTrue(compare.needs_download(new,records,self.path))
        records[new['官网记录ID']]['state']='unavailable'
        self.assertFalse(compare.needs_download(new,records,self.path))
        self.assertTrue(compare.needs_download(new,records,self.path,True))

    def test_pipeline_first_incremental_and_resume(self):
        fixture=self.path/'tool';fixture.mkdir()
        for name in ('compare_catalogs.py','download.py','standard_status.py','storage.py'):
            shutil.copy2(TOOL/name,fixture/name)
        source=self.write('source.csv',self.rows)
        upcoming=dict(self.rows[0],标准号='GB/T 99009-2026',官网记录ID='9'*32,状态='即将实施')
        upcoming['官网详情页']=d.BASE+'newGbInfo?hcno='+upcoming['官网记录ID']
        supplement=self.write('upcoming.csv',[upcoming])
        lib.save_json(self.path/'.gb_tool/current.json',{'catalog':str(source)})
        lib.save_json(self.path/'.gb_tool/upcoming.json',{'catalog':str(supplement)})
        self.pdf(upcoming)
        (fixture/'catalog.py').write_text(
            "import sys,shutil\nfrom pathlib import Path\n"
            "out=Path(sys.argv[sys.argv.index('--output')+1]);out.mkdir(parents=True,exist_ok=True)\n"
            "name = '即将实施国家标准清单.csv' if '--status' in sys.argv else '现行国家标准清单.csv'\n"
            "source=Path(__file__).parent.parent/'source.csv'\n"
            "shutil.copy2(source.with_name('upcoming.csv') if '--status' in sys.argv else source,out/name)\n",encoding='utf-8')
        for row in self.rows:self.pdf(row)
        with patch.object(lib,'TOOL',fixture):
            self.assertEqual(lib.run_job(self.path),0)
            first=lib.read_json(self.path/'.gb_tool/latest_job.json')
            summary=lib.read_json(Path(first['run'])/'comparison/summary.json')
            self.assertEqual(summary['incremental_download_rows'],3)
            self.assertEqual(summary['added'],0,'已采集的补充即将实施目录不应重复算新增')
            self.assertEqual(lib.run_job(self.path),0)
            second=lib.read_json(self.path/'.gb_tool/latest_job.json')
            summary=lib.read_json(Path(second['run'])/'comparison/summary.json')
            self.assertEqual((summary['added'],summary['removed'],summary['incremental_download_rows']),(0,0,0))
            second['phase']='paused'
            lib.save_json(self.path/'.gb_tool/latest_job.json',second)
            lib.save_json(Path(second['run'])/'job.json',second)
            self.assertEqual(lib.run_job(self.path,resume=True),0)
            self.assertEqual(lib.inventory(self.path)[1],{'downloaded':3})

    def test_lock_blocks_second_worker(self):
        import msvcrt
        meta=self.path/'.gb_tool';meta.mkdir()
        with (meta/'worker.lock').open('w+b') as file:
            file.write(b'0');file.flush();file.seek(0)
            msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
            try:
                self.assertTrue(lib.is_running(self.path))
                with self.assertRaisesRegex(RuntimeError,'已有更新任务'):lib.run_job(self.path)
            finally:
                file.seek(0);msvcrt.locking(file.fileno(),msvcrt.LK_UNLCK,1)
        self.assertFalse(lib.is_running(self.path))

    def test_status_history_failure_conflict_and_idempotence(self):
        row=self.rows[0];evidence=self.path/'evidence.html'
        raw=('<title>国家标准|'+row['标准号']+'</title><h1>标准号：'+row['标准号']+'</h1><div class="tdlist"><span>废止</span></div>').encode()
        evidence.write_bytes(raw)
        with ss.connect(self.path) as db:
            ss.append(db,row,'现行','现行','2026-01-01T00:00:00+00:00','目录',evidence)
            ss.append(db,row,'现行','现行','2026-01-01T00:00:00+00:00','目录',evidence)
        ss.record_detail(self.path,row,None,evidence,'2026-01-02T00:00:00+00:00',error='timeout')
        latest,history=ss.views(self.path)
        self.assertEqual(len(history),2)
        self.assertEqual(latest[row['标准号']]['标准状态'],'待核验')
        self.assertEqual(latest[row['标准号']]['上次确认状态'],'现行')
        ss.record_detail(self.path,row,raw,evidence,'2026-01-03T00:00:00+00:00',expected='现行')
        latest,_=ss.views(self.path)
        self.assertIn('冲突',latest[row['标准号']]['状态说明'])
        self.assertEqual(latest[row['标准号']]['标准状态'],'待核验')
        ss.record_detail(self.path,row,raw,evidence,'2026-01-04T00:00:00+00:00')
        latest,history=ss.views(self.path)
        self.assertEqual((len(history),latest[row['标准号']]['标准状态']),(4,'废止'))
        self.assertEqual(latest[row['标准号']]['上次确认状态'],'现行')
        self.assertEqual(ss.parse_detail(raw,'GB 999-2099')[0],'待核验')
        upcoming=raw.replace('废止'.encode(),'即将实施'.encode())
        self.assertEqual(ss.parse_detail(upcoming,row['标准号'])[0],'即将实施')
        ss.export(self.path,self.path/'reports')
        self.assertTrue((self.path/'reports/状态变化历史.csv').is_file())

    def test_compare_pause_does_not_repeat_completed_observations(self):
        newer=dict(self.rows[0]);newer['标准号']=newer['标准号'][:-4]+'2099'
        newer['官网记录ID']='D'*32;newer['官网详情页']=d.BASE+'newGbInfo?hcno='+newer['官网记录ID']
        old=self.write('old.csv',self.rows);new=self.write('new.csv',[newer])
        stop=self.path/'stop'
        args=['--old',str(old),'--new',str(new),'--library',str(self.path),'--stop-file',str(stop)]
        def response(opener,url):
            row=next(r for r in self.rows if r['官网记录ID'] in url)
            stop.touch()
            return io.BytesIO(('<title>国家标准|'+row['标准号']+'</title><h1>'+row['标准号']+'</h1><div class="tdlist"><span>废止</span></div>').encode())
        with patch.object(d,'request',side_effect=response):
            with self.assertRaises(InterruptedError):compare.main(args)
        first=[r for r in ss.views(self.path)[1] if r['标准号']==self.rows[0]['标准号']]
        stop.unlink()
        with patch.object(d,'request',side_effect=response) as request:compare.main(args)
        second=[r for r in ss.views(self.path)[1] if r['标准号']==self.rows[0]['标准号']]
        self.assertEqual(len(first),len(second),'续跑重复记录已完成的移出核验')
        self.assertEqual(request.call_count,1)
        stop.unlink()
        count=len(ss.views(self.path)[1])
        with patch.object(d,'request',side_effect=AssertionError('不应再次联网')):compare.main(args)
        self.assertEqual(len(ss.views(self.path)[1]),count)
        summary=lib.read_json(self.path/'comparison/summary.json')
        self.assertEqual((summary['added'],summary['removed']),(1,2))

    def test_pause_preserves_pending_recheck_plan(self):
        old=self.write('old.csv',[self.rows[0]])
        ss.record_catalog(self.path,old)
        ss.record_detail(self.path,self.rows[0],None,self.path/'failed.txt',error='timeout')
        path=self.write('new.csv',[self.rows[0]])
        stop=self.path/'stop';stop.touch()
        args=['--old',str(old),'--new',str(path),'--library',str(self.path),'--stop-file',str(stop)]
        with self.assertRaises(InterruptedError):compare.main(args)
        stop.unlink()
        row=self.rows[0]
        raw=('<title>国家标准|'+row['标准号']+'</title><h1>'+row['标准号']+'</h1><div class="tdlist"><span>现行</span></div>').encode()
        with patch.object(d,'request',return_value=io.BytesIO(raw)) as request:compare.main(args)
        self.assertEqual(request.call_count,1)

    def test_receipt_survives_crash_before_history_commit(self):
        old=self.write('old.csv',[self.rows[0]])
        new=self.write('new.csv',[self.rows[1]])
        args=['--old',str(old),'--new',str(new),'--library',str(self.path)]
        row=self.rows[0]
        raw=('<title>国家标准|'+row['标准号']+'</title><h1>'+row['标准号']+'</h1><div class="tdlist"><span>废止</span></div>').encode()
        original=ss.append
        def crash(db,row,state,raw_state,stamp,kind,evidence,issue=''):
            if kind=='官方详情核验':raise RuntimeError('模拟在详情历史提交前中断')
            return original(db,row,state,raw_state,stamp,kind,evidence,issue)
        with patch.object(d,'request',return_value=io.BytesIO(raw)),patch.object(ss,'append',side_effect=crash):
            with self.assertRaisesRegex(RuntimeError,'模拟'):compare.main(args)
        with patch.object(d,'request',side_effect=AssertionError('已有完整回执，不应重复请求')):compare.main(args)
        latest,history=ss.views(self.path)
        self.assertEqual(latest[row['标准号']]['标准状态'],'废止')
        count=len(history)
        with patch.object(d,'request',side_effect=AssertionError('不应联网')):compare.main(args)
        self.assertEqual(len(ss.views(self.path)[1]),count)
        with (self.path/'comparison/新增.csv').open(encoding='utf-8-sig') as stream:
            rows=list(csv.DictReader(stream))
        self.assertEqual([r['标准号'] for r in rows],[self.rows[1]['标准号']])
        # A changed input cannot overwrite an already-audited batch's reports.
        before=(self.path/'comparison/新增.csv').read_bytes()
        altered=dict(self.rows[1],标准名称='修改后的名称')
        self.write('new.csv',[altered])
        with self.assertRaisesRegex(ValueError,'已改变'):compare.main(args)
        self.assertEqual((self.path/'comparison/新增.csv').read_bytes(),before)

    def test_import_uses_saved_evidence_and_preserves_conflict(self):
        row=self.rows[0];evidence=self.path/'recorded-detail.html'
        evidence.write_text('<title>国家标准|'+row['标准号']+'</title><h1>'+row['标准号']+'</h1><div class="tdlist"><span>废止</span></div>',encoding='utf-8')
        check=dict(row,实测状态='待核验',官网原始状态='废止',核验说明='目录与详情冲突',观测时间UTC='2026-01-02T00:00:00+00:00',证据文件=str(evidence))
        path=self.path/'checks.csv';compare.write_csv(path,list(check),[check])
        ss.import_checks(self.path,path);ss.import_checks(self.path,path)
        latest,history=ss.views(self.path)
        self.assertEqual(len(history),1)
        self.assertEqual(latest[row['标准号']]['标准状态'],'待核验')
        self.assertEqual(latest[row['标准号']]['官网原始状态'],'废止')
        self.assertEqual(latest[row['标准号']]['证据文件'],str(evidence.resolve()))

    def test_four_states_reconciliation_and_collision(self):
        rows=[]
        for i,state in enumerate(ss.STATES):
            row=dict(self.rows[0], 标准号=f'GB/T {99000+i}-2026', 官网记录ID=str(i)*32)
            row['官网详情页']=d.BASE+'newGbInfo?hcno='+row['官网记录ID']
            path=self.pdf(row)
            with d.connect(self.path) as db:
                d.save_result(db,row,'downloaded','fixture',path.name,path.stat().st_size,4)
            with ss.connect(self.path) as db:
                ss.append(db,row,state,state,'2026-01-01T00:00:00+00:00','官方详情核验',self.path/'evidence.html')
            rows.append(row)
        (self.path/'unknown.pdf').write_bytes(b'%PDF-unmatched')
        target=self.path/'01_现行';target.mkdir()
        shutil.copy2(self.path/d.filename(rows[0]),target/d.filename(rows[0]))
        before={str(p):p.read_bytes() for p in self.path.rglob('*.pdf')}
        directory,summary=classification.export(self.path)
        items,excluded,missing=classification.reconcile(self.path)
        self.assertEqual(summary['classified_pdfs'],6)
        self.assertEqual(summary['pdf_counts'],{'现行':1,'即将实施':1,'废止':1,'待核验':3})
        self.assertFalse(summary['execution_ready'])
        self.assertTrue(any('目标同名冲突' in r['移动条件'] for r in items))
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.path.rglob('*.pdf')})
        # A byte mismatch must not retain a confirmed state.
        (self.path/d.filename(rows[0])).write_bytes(b'%PDF-broken')
        items,_,_=classification.reconcile(self.path)
        self.assertEqual(next(r for r in items if r['原路径']==str(self.path/d.filename(rows[0])))['分类'],'待核验')

    def test_upcoming_and_conflicting_catalog_identity(self):
        row=dict(self.rows[0],状态='即将实施')
        path=self.write('upcoming.csv',[row])
        self.assertEqual(d.catalog_rows(path)[0]['状态'],'即将实施')
        ss.record_catalog(self.path,path)
        self.assertEqual(ss.views(self.path)[0][row['标准号']]['标准状态'],'即将实施')
        other=dict(row,状态='现行',官网记录ID='A'*32)
        other['官网详情页']=d.BASE+'newGbInfo?hcno='+other['官网记录ID']
        path=self.write('conflict.csv',[row,other])
        ss.record_catalog(self.path,path)
        self.assertEqual(ss.views(self.path)[0][row['标准号']]['标准状态'],'待核验')
        count=len(ss.views(self.path)[1]);ss.record_catalog(self.path,path)
        self.assertEqual(len(ss.views(self.path)[1]),count)
        with patch.object(d,'request',side_effect=AssertionError('冲突不能仅核验其中一页就解除')):
            compare.main(['--new',str(path),'--library',str(self.path)])
        self.assertEqual(ss.views(self.path)[0][row['标准号']]['标准状态'],'待核验')
        self.assertEqual(d.catalog_rows(self.path/'comparison/增量下载清单.csv',allow_empty=True),[])

    def test_upcoming_becomes_current_without_removal_or_retirement(self):
        upcoming=dict(self.rows[0],状态='即将实施')
        old=self.write('old.csv',[upcoming,self.rows[1]])
        fresh=self.write('new.csv',self.rows)
        with patch.object(d,'request',side_effect=AssertionError('状态转换不应查询废止')):
            compare.main(['--old',str(old),'--new',str(fresh),'--library',str(self.path)])
        summary=lib.read_json(self.path/'comparison/summary.json')
        self.assertEqual((summary['added'],summary['removed']),(0,0))
        latest,history=ss.views(self.path)
        self.assertEqual(latest[upcoming['标准号']]['标准状态'],'现行')
        self.assertEqual(latest[self.rows[1]['标准号']]['标准状态'],'现行')
        self.assertTrue(any(r['状态变化']=='即将实施 → 现行' for r in history))
        count=len(history)
        compare.main(['--old',str(old),'--new',str(fresh),'--library',str(self.path)])
        self.assertEqual(len(ss.views(self.path)[1]),count)

    def test_suspended_implementation_is_review_and_not_downloaded(self):
        row=dict(self.rows[0],状态='暂不实施')
        path=self.write('suspended.csv',[row])
        compare.main(['--new',str(path),'--library',str(self.path)])
        self.assertEqual(ss.views(self.path)[0][row['标准号']]['标准状态'],'待核验')
        self.assertEqual(d.catalog_rows(self.path/'comparison/增量下载清单.csv',allow_empty=True),[])
        self.assertEqual(lib.inventory(self.path,path)[1],{'deferred':1})
        with patch.object(d,'detail',side_effect=AssertionError('暂不实施不应自动下载')):
            self.assertEqual(d.main(['--catalog',str(path),'--output',str(self.path)]),0)

    def test_copied_baseline_is_not_a_new_observation(self):
        original=self.write('original.csv',[self.rows[0]])
        ss.record_catalog(self.path,original)
        copied=self.path/'copied.csv';shutil.copy2(original,copied)
        fresh=self.write('fresh.csv',[self.rows[0]])
        compare.main(['--old',str(copied),'--new',str(fresh),'--library',str(self.path)])
        history=ss.views(self.path)[1]
        self.assertEqual(len(history),2)
        self.assertEqual({r['证据文件'] for r in history},{str(original.resolve()),str(fresh.resolve())})


if __name__=='__main__':
    unittest.main(verbosity=2)
