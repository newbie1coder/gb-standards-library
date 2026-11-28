"""Local desktop panel for the Chinese national-standard library."""
import csv
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import library as lib

LABELS = {'deferred': '暂缓', 'downloaded': '已下载', 'unavailable': '不可下载', 'failed': '失败', 'pending': '待处理'}
CONFIG = ((Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'GBStandards') if getattr(sys, 'frozen', False) else lib.TOOL) / 'runtime' / 'settings.json'
SOURCE_HOME = 'https://openstd.samr.gov.cn/'


class App:
    def __init__(self, root):
        self.root, self.process, self.loading = root, None, False
        self.events, self.rows, self.tables = queue.Queue(), [], {}
        self.run = None
        settings = lib.read_json(CONFIG, {})
        root.title('国标中文库 · 1.3.1')
        root.geometry('1200x820'); root.minsize(980, 700)
        root.configure(bg='#eef2f6')
        style = ttk.Style(root); style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background='#eef2f6')
        style.configure('TLabel', background='#eef2f6', foreground='#23344d')
        style.configure('TButton', padding=(12, 7))
        style.configure('Accent.TButton', background='#205bc7', foreground='white')
        style.map('Accent.TButton', background=[('active', '#1749a8')])
        style.configure('Treeview', rowheight=29, background='white', fieldbackground='white')
        style.configure('Treeview.Heading', font=('Microsoft YaHei UI', 10, 'bold'), padding=7)
        header = tk.Frame(root, bg='#142c4c', padx=24, pady=12); header.pack(fill='x')
        tk.Label(header, text='国标中文库', font=('Microsoft YaHei UI', 24, 'bold'), bg='#142c4c', fg='white').pack(anchor='w')
        body = ttk.Frame(root, padding=20); body.pack(fill='both', expand=True)
        pathbar = ttk.Frame(body); pathbar.pack(fill='x')
        ttk.Label(pathbar, text='下载目录').pack(side='left', padx=(0, 10))
        self.path = tk.StringVar(value=settings.get('output', str(lib.d.OUTPUT)))
        self.path_entry = ttk.Entry(pathbar, textvariable=self.path); self.path_entry.pack(side='left', fill='x', expand=True)
        self.path_entry.bind('<Return>', lambda e: self.refresh())
        self.choose_button=ttk.Button(pathbar, text='选择文件夹', command=self.choose);self.choose_button.pack(side='left', padx=8)
        ttk.Button(pathbar, text='读取', command=self.refresh).pack(side='left')
        ttk.Label(body, text='来源：国家标准全文公开系统 · 本地中文快照').pack(anchor='w', pady=(8,0))
        toolbar = ttk.Frame(body); toolbar.pack(fill='x', pady=(14, 8))
        self.start_button = ttk.Button(toolbar, text='增量更新', style='Accent.TButton', command=lambda: self.start(False))
        self.start_button.pack(side='left')
        self.resume_button = ttk.Button(toolbar, text='续跑', command=lambda: self.start(True)); self.resume_button.pack(side='left', padx=8)
        ttk.Button(toolbar, text='安全暂停', command=self.pause).pack(side='left')
        ttk.Button(toolbar, text='文件夹', command=lambda: self.open_path(self.output())).pack(side='right')
        ttk.Button(toolbar, text='更新报告', command=lambda: self.open_path(self.run)).pack(side='right', padx=8)
        self.insecure = tk.BooleanVar(value=False)
        self.retry = tk.BooleanVar(value=False)
        cards = tk.Frame(body, bg='#eef2f6'); cards.pack(fill='x', pady=16)
        self.cards = {}
        for i, (key, title) in enumerate([('total','中文目录'),('downloaded','已下载'),('unavailable','不可下载'),('pending','待处理 / 失败')]):
            card = tk.Frame(cards, bg='white', padx=14, pady=12); card.grid(row=0,column=i,sticky='nsew',padx=(0,8))
            cards.columnconfigure(i,weight=1)
            tk.Label(card,text=title,bg='white',fg='#64748b',font=('Microsoft YaHei UI',10)).pack(anchor='w')
            var=tk.StringVar(value='—'); self.cards[key]=var
            tk.Label(card,textvariable=var,bg='white',fg='#205bc7',font=('Microsoft YaHei UI',23,'bold')).pack(anchor='w')
        self.status=tk.StringVar(value='正在读取本地中文库…')
        ttk.Label(body,textvariable=self.status).pack(anchor='w')
        self.bar=ttk.Progressbar(body,mode='indeterminate'); self.bar.pack(fill='x',pady=(8,12))
        self.book=ttk.Notebook(body); self.book.pack(fill='both',expand=True)
        self.search=tk.StringVar(); self.filter=tk.StringVar(value='全部')
        self.state_search=tk.StringVar();self.state_filter=tk.StringVar(value='全部')
        self.class_search=tk.StringVar();self.class_filter=tk.StringVar(value='全部')
        self.class_rows=[];self.class_displayed=[]
        self.state_rows=[];self.state_displayed=[];self.observations=[];self.history_displayed=[]
        self.groups={}
        for title,fields in [('中文目录',('标准号','标准名称','类别','标准状态','结果')),('本次新增',('标准号','标准名称','类别')),('本次移出',('标准号','标准名称','实测状态','核验说明')),('版本变化',('旧标准号','新标准号','判定')),('状态台账',('标准号','标准状态','官网原始状态','上次确认状态','核验时间UTC','观测来源','状态说明','官方来源','证据文件')),('分类与移动预览',('标准号','分类','核对结果','下载状态','原路径','预览目标路径','移动条件','说明','官方来源','核验时间UTC','证据文件')),('状态历史',('标准号','核验时间UTC','标准状态','状态变化','上次确认状态','观测来源','状态说明','官方来源','证据文件'))]:
            group='更新记录' if title in ('本次新增','本次移出','版本变化') else '标准状态' if title in ('状态台账','状态历史') else None
            if group and group not in self.groups:
                self.groups[group]=ttk.Notebook(self.book);self.book.add(self.groups[group],text=group)
            parent=self.groups[group] if group else self.book
            frame=ttk.Frame(parent,padding=8);parent.add(frame,text='文件分类' if title=='分类与移动预览' else title)
            ttk.Button(frame,text='详情',command=lambda t=title:self.show_details(t)).pack(anchor='e',pady=(0,4))
            if title=='中文目录':
                searchbar=ttk.Frame(frame); searchbar.pack(fill='x',pady=(0,8))
                ttk.Entry(searchbar,textvariable=self.search,width=40).pack(side='left')
                box=ttk.Combobox(searchbar,textvariable=self.filter,values=['全部',*LABELS.values()],state='readonly',width=18);box.pack(side='left',padx=8)
                ttk.Button(searchbar,text='搜索',command=self.render).pack(side='left')
                ttk.Button(searchbar,text='打开选中PDF',command=self.open_pdf).pack(side='right')
                ttk.Button(searchbar,text='状态历史',command=lambda:self.show_history('中文目录')).pack(side='right',padx=8)
                self.search.trace_add('write',lambda *a:self.schedule_search())
                box.bind('<<ComboboxSelected>>',lambda e:self.render())
            if title=='状态台账':
                controls=ttk.Frame(frame);controls.pack(fill='x',pady=(0,8))
                entry=ttk.Entry(controls,textvariable=self.state_search,width=28);entry.pack(side='left')
                entry.bind('<Return>',lambda e:self.render_states())
                box=ttk.Combobox(controls,textvariable=self.state_filter,values=['全部',*lib.ss.STATES],state='readonly',width=12);box.pack(side='left',padx=8)
                box.bind('<<ComboboxSelected>>',lambda e:self.render_states())
                ttk.Button(controls,text='筛选',command=self.render_states).pack(side='left')
                ttk.Button(controls,text='历史',command=lambda:self.show_history('状态台账')).pack(side='left',padx=8)
                ttk.Button(controls,text='官网详情',command=lambda:self.open_detail('状态台账')).pack(side='right')
                self.state_count=tk.StringVar();ttk.Label(frame,textvariable=self.state_count).pack(anchor='w')
            if title=='分类与移动预览':
                controls=ttk.Frame(frame);controls.pack(fill='x',pady=(0,8))
                ttk.Entry(controls,textvariable=self.class_search,width=24).pack(side='left')
                box=ttk.Combobox(controls,textvariable=self.class_filter,values=['全部',*lib.ss.STATES],state='readonly',width=12);box.pack(side='left',padx=8)
                box.bind('<<ComboboxSelected>>',lambda e:self.render_classification())
                ttk.Button(controls,text='筛选',command=self.render_classification).pack(side='left')
                ttk.Button(controls,text='重新核对',command=self.classify).pack(side='left',padx=8)
                ttk.Button(controls,text='分类报告',command=lambda:self.open_path(getattr(self,'classification_dir',None))).pack(side='right')
                self.class_count=tk.StringVar();ttk.Label(frame,textvariable=self.class_count).pack(anchor='w')
            if title=='状态历史':
                controls=ttk.Frame(frame);controls.pack(fill='x',pady=(0,8))
                self.history_title=tk.StringVar(value='选择标准查看历史')
                ttk.Label(controls,textvariable=self.history_title).pack(side='left')
                ttk.Button(controls,text='打开观测证据',command=self.open_evidence).pack(side='right')
                self.history_tab=frame
            tree=ttk.Treeview(frame,columns=fields,show='headings',selectmode='browse')
            scroll=ttk.Scrollbar(frame,orient='vertical',command=tree.yview);scroll.pack(side='right',fill='y')
            tree.configure(yscrollcommand=scroll.set)
            horizontal=ttk.Scrollbar(frame,orient='horizontal',command=tree.xview);horizontal.pack(side='bottom',fill='x')
            tree.configure(xscrollcommand=horizontal.set)
            for field in fields:
                tree.heading(field,text={'核验时间UTC':'观测时间（UTC）','结果':'下载状态'}.get(field,field))
                tree.column(field,width=300 if field in ('标准名称','原路径','预览目标路径') else 190 if field=='核验时间UTC' else 140,minwidth=80)
            visible={'状态台账':('标准号','标准状态','核验时间UTC','状态说明'),
                     '状态历史':('标准号','核验时间UTC','标准状态','状态变化','观测来源'),
                     '分类与移动预览':('标准号','分类','核对结果','原路径','移动条件')}
            if title in visible:tree.configure(displaycolumns=visible[title])
            tree.pack(fill='both',expand=True);self.tables[title]=tree
            tree.bind('<Double-1>',lambda e,t=title:self.show_history(t) if t=='状态台账' else self.open_detail(t))
        sourceframe=ttk.Frame(self.book,padding=12);self.book.add(sourceframe,text='来源与设置')
        ttk.Checkbutton(sourceframe,text='重查不可下载项（耗时较长）',variable=self.retry).pack(anchor='w')
        ttk.Checkbutton(sourceframe,text='官网证书过期时跳过校验（仅官网域名）',variable=self.insecure).pack(anchor='w',pady=(0,12))
        ttk.Button(sourceframe,text='打开官方数据源',command=lambda:webbrowser.open(SOURCE_HOME)).pack(anchor='w',pady=(0,8))
        ttk.Button(sourceframe,text='许可证',command=lambda:self.open_path(lib.TOOL/'LICENSE')).pack(anchor='w')
        self.source_text=tk.Text(sourceframe,wrap='word',font=('Microsoft YaHei UI',10),state='disabled',padx=12,pady=12)
        source_scroll=ttk.Scrollbar(sourceframe,command=self.source_text.yview);source_scroll.pack(side='right',fill='y')
        self.source_text.configure(yscrollcommand=source_scroll.set);self.source_text.pack(fill='both',expand=True)
        self.render_sources({})
        logframe=ttk.Frame(self.book);self.book.add(logframe,text='运行日志')
        self.log=tk.Text(logframe,wrap='word',bg='#142c4c',fg='#dce8f8',font=('Consolas',10),state='disabled')
        self.log.pack(fill='both',expand=True)
        self.footer=tk.StringVar()
        ttk.Label(body,textvariable=self.footer).pack(side='bottom',anchor='w',pady=(8,0),before=self.book)
        self.search_after=None; self.displayed=[]; self.change_rows={};self.last_log='';self.last_phase='';self.ticks=0
        self.refresh(); root.after(1000,self.tick)
        root.protocol('WM_DELETE_WINDOW',self.close)

    def output(self):
        text=self.path.get().strip()
        if not text or not Path(text).is_absolute():
            raise ValueError('请选择绝对路径，例如 E:\\GB_renew_pdf')
        return Path(text).resolve()

    def choose(self):
        value=filedialog.askdirectory(title='选择中文标准库的下载目录')
        if value:self.path.set(value);self.refresh()

    def refresh(self,verify_files=True):
        if self.loading:return
        try: output=self.output()
        except ValueError as e:messagebox.showerror('路径',str(e));return
        self.loading=True;self.status.set('正在核对本地目录和账本…')
        def work():
            try:self.events.put(('view',output,lib.snapshot_view(output,verify_files)))
            except Exception as e:self.events.put(('error',output,str(e)))
        threading.Thread(target=work,daemon=True).start()

    def schedule_search(self):
        if self.search_after:self.root.after_cancel(self.search_after)
        self.search_after=self.root.after(250,self.render)

    def render(self):
        self.search_after=None
        text=self.search.get().strip().lower(); selected=self.filter.get()
        matched=[r for r in self.rows if (not text or text in (r['标准号']+' '+r['标准名称']).lower()) and (selected=='全部' or LABELS.get(r['结果'])==selected)]
        self.displayed=matched[:500]
        tree=self.tables['中文目录'];tree.delete(*tree.get_children())
        for i,r in enumerate(self.displayed):tree.insert('', 'end',iid=str(i),values=(r['标准号'],r['标准名称'],r['类别'],r.get('标准状态') or '待核验',LABELS.get(r['结果'],r['结果'])))
        self.footer.set(f'目录：{len(matched):,} 项 · 显示 {len(self.displayed)} 项')

    def apply_view(self,view):
        self.rows=view['rows'];self.run=Path(view['run']) if view['run'] else None
        self.render_sources(view)
        self.state_rows=view['standard_status'];self.observations=view['status_history']
        self.render_states()
        self.load_classification()
        self.tables['状态历史'].delete(*self.tables['状态历史'].get_children())
        self.history_displayed=[];self.history_title.set('选择标准查看历史 · UTC')
        counts=view['counts'];changes=view['changes']
        values={'total':len(self.rows),'downloaded':counts.get('downloaded',0),'unavailable':counts.get('unavailable',0),'pending':counts.get('pending',0)+counts.get('failed',0),'added':changes.get('added',0),'removed':changes.get('removed',0)}
        for key in self.cards:self.cards[key].set(f'{values[key]:,}')
        for title,name in [('本次新增','新增.csv'),('本次移出','移出及状态核验.csv'),('版本变化','版本变化候选.csv')]:
            path=self.run/'comparison'/name if self.run else None
            rows=[]
            if path and path.exists():
                with path.open(encoding='utf-8-sig') as f:rows=list(csv.DictReader(f))
            self.change_rows[title]=rows
            self.groups['更新记录'].tab(list(self.change_rows).index(title),text=f'{title} {len(rows):,}')
            tree=self.tables[title];tree.delete(*tree.get_children())
            for i,row in enumerate(rows):tree.insert('','end',iid=str(i),values=[row.get(k,'') for k in tree['columns']])
        self.status.set(view['job'].get('message', '当前显示本地保存的中文快照，来源见“数据来源”页' if self.rows else '此目录尚无中文快照；点击检查更新开始建立标准库'))
        self.render()

    def render_sources(self,view):
        times=[r.get('核验时间UTC','') for r in view.get('standard_status',[]) if r.get('核验时间UTC')]
        observed=' 至 '.join((min(times),max(times))) if times else '尚无状态观测记录'
        text=(f'来源  国家标准全文公开系统\n{SOURCE_HOME}\n\n'
              '范围  中文 GB、GB/T、GB/Z；现行及即将实施\n'
              '依据  官方目录、详情页及下载入口\n\n'
              f"快照  {view.get('catalog') or '未加载'}\n"
              f'观测时间（UTC）  {observed}\n\n'
              '面板读取本地记录；增量更新才联网采集。\n'
              '目录移出不等于废止；身份或状态冲突进入待核验。\n'
              '选中记录点击“详情”查看来源与证据。\n\n'
              '© 2026 newbie1coder · AGPL-3.0-only · 无担保\n'
              '源码：https://github.com/newbie1coder/gb-standards-library')
        self.source_text.configure(state='normal');self.source_text.delete('1.0','end');self.source_text.insert('end',text);self.source_text.configure(state='disabled')

    def load_classification(self):
        marker=lib.read_json(self.output()/'.gb_tool'/'classification.json',{})
        self.classification_dir=Path(marker['directory']) if marker else None
        self.class_rows=[]
        if self.classification_dir:
            with (self.classification_dir/'全部PDF核对及待移动预览.csv').open(encoding='utf-8-sig',newline='') as stream:
                self.class_rows=list(csv.DictReader(stream))
        self.render_classification()

    def render_classification(self):
        text=self.class_search.get().strip().lower();state=self.class_filter.get()
        rows=[r for r in self.class_rows if (state=='全部' or r['分类']==state) and (not text or text in (r['标准号']+' '+r['标准名称']+' '+r['原路径']).lower())]
        self.class_displayed=rows[:500]
        tree=self.tables['分类与移动预览'];tree.delete(*tree.get_children())
        for i,row in enumerate(self.class_displayed):tree.insert('','end',iid=str(i),values=[row.get(k,'') for k in tree['columns']])
        self.class_count.set(f'匹配 {len(rows):,} / {len(self.class_rows):,} 项 · 显示前500项 · 仅预览')

    def classify(self):
        if self.loading:return
        output=self.output()
        if lib.is_running(output) or (output/'.gb_tool/movement_pending.json').exists():
            messagebox.showinfo('任务未完成','请先完成更新，或续跑/回滚实体整理，再生成分类清单。');return
        self.loading=True;self.status.set('正在核对文件、下载账本和官方状态；不移动PDF…')
        def work():
            try:
                import classification
                directory,summary=classification.export(output)
                self.events.put(('view',output,lib.snapshot_view(output)))
            except Exception as exc:self.events.put(('error',output,str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def render_states(self):
        text=self.state_search.get().strip().lower();state=self.state_filter.get()
        rows=[r for r in self.state_rows if (state=='全部' or r['标准状态']==state) and (not text or text in (r['标准号']+' '+r.get('标准名称','')).lower())]
        self.state_displayed=rows[:500]
        tree=self.tables['状态台账'];tree.delete(*tree.get_children())
        for i,row in enumerate(self.state_displayed):tree.insert('','end',iid=str(i),values=[row.get(k,'') for k in tree['columns']])
        self.state_count.set(f'匹配 {len(rows):,} / {len(self.state_rows):,} 项 · 含历史记录 · 显示前500项')

    def show_history(self,title):
        row=self.selected(title)
        if not row:return
        self.history_displayed=[r for r in self.observations if r['标准号']==row['标准号']]
        tree=self.tables['状态历史'];tree.delete(*tree.get_children())
        for i,item in enumerate(self.history_displayed):tree.insert('','end',iid=str(i),values=[item.get(k,'') for k in tree['columns']])
        self.history_title.set(f"{row['标准号']} · {len(self.history_displayed)} 次观测 · UTC")
        self.book.select(self.groups['标准状态']);self.groups['标准状态'].select(self.history_tab)

    def open_evidence(self):
        row=self.selected('状态历史')
        if row:self.open_path(Path(row['证据文件']))

    def show_details(self,title):
        row=self.selected(title)
        if not row:return
        window=tk.Toplevel(self.root);window.title(row.get('标准号') or '记录详情');window.geometry('760x520')
        text=tk.Text(window,wrap='word',font=('Microsoft YaHei UI',10),padx=16,pady=12)
        scroll=ttk.Scrollbar(window,command=text.yview);scroll.pack(side='right',fill='y')
        text.configure(yscrollcommand=scroll.set);text.pack(fill='both',expand=True)
        text.insert('end','\n\n'.join(f'{key}  {value}' for key,value in row.items()))
        text.configure(state='disabled')

    def start(self,resume):
        if self.process and self.process.poll() is None:return
        try:
            if resume:
                previous=lib.read_json(self.output()/'.gb_tool/latest_job.json',{})
                if not previous or previous.get('phase')=='completed':
                    messagebox.showinfo('无需续跑','没有未完成任务；如需获取新目录，请使用“增量更新”。')
                    return
            output=self.output();meta=output/'.gb_tool';meta.mkdir(parents=True,exist_ok=True)
            lib.save_json(CONFIG,{'output':str(output)})
            command=lib.command('run_all.py', ['--output', output])
            if resume:command+=['--resume']
            if self.insecure.get():command+=['--insecure-official-tls']
            if self.retry.get():command+=['--retry-unavailable']
            self.console=meta/('console-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.log')
            with self.console.open('w',encoding='utf-8') as log:
                self.process=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,env=dict(os.environ,PYTHONIOENCODING='utf-8'),creationflags=subprocess.CREATE_NO_WINDOW)
            self.last_phase='';self.status.set('任务已启动…');self.bar.start(12)
        except Exception as e:messagebox.showerror('启动失败',str(e))

    def pause(self):
        try:
            meta=self.output()/'.gb_tool'
            meta.mkdir(parents=True,exist_ok=True);(meta/'stop.request').touch()
            self.status.set('已请求暂停；等待当前请求或文件完成，请勿强制结束进程')
        except Exception as e:messagebox.showerror('暂停失败',str(e))

    def tick(self):
        self.ticks+=1
        try:
            active=lib.is_running(self.output()) or bool(self.process and self.process.poll() is None)
            pending_move=(self.output()/'.gb_tool/movement_pending.json').exists()
            for widget in (self.start_button,self.resume_button):
                widget.configure(state='disabled' if active or pending_move else 'normal')
            for widget in (self.path_entry,self.choose_button):
                widget.configure(state='disabled' if active else 'normal')
            if active and self.ticks % 15 == 0:self.refresh(False)
            while True:
                kind,output,result=self.events.get_nowait();self.loading=False
                if output != self.output():continue
                if kind=='view':self.apply_view(result)
                else:self.status.set(result)
        except queue.Empty:pass
        except (OSError,ValueError) as e:self.status.set(str(e))
        try:
            job=lib.read_json(self.output()/'.gb_tool'/'latest_job.json',{})
            if job:
                prefix='基线接入 · ' if job.get('baseline_import') else ''
                self.status.set(prefix+job.get('message','')+'  |  '+job.get('observed_at','')[:19].replace('T',' '))
                phase=job.get('phase','')
                if phase!=self.last_phase:
                    self.last_phase=phase
                    if phase in ('completed','paused','error'):
                        self.bar.stop();self.refresh()
                logpath=Path(job['run'])/'run.log'
                if hasattr(self,'console') and self.console.exists():logpath=self.console
                if logpath.exists():
                    with logpath.open('rb') as f:
                        f.seek(max(0,logpath.stat().st_size-35000));text=f.read().decode('utf-8',errors='replace')
                    if text!=self.last_log:
                        self.log.configure(state='normal');self.log.delete('1.0','end');self.log.insert('end',text);self.log.see('end');self.log.configure(state='disabled');self.last_log=text
            if self.process and self.process.poll() is not None:
                self.process=None;self.bar.stop();self.refresh()
            pending_move=lib.read_json(self.output()/'.gb_tool/movement_pending.json',{})
            if pending_move:
                self.status.set('实体整理未完成：请使用 movement.py 续跑或回滚；下载已阻止。计划：'+pending_move['plan'])
        except (OSError,ValueError) as e:self.status.set(str(e))
        self.root.after(1000,self.tick)

    def open_path(self,path):
        if path and path.exists():os.startfile(str(path))
        else:messagebox.showinfo('暂无目录','请先读取或更新标准库。')

    def selected(self,title):
        selected=self.tables[title].selection()
        rows={'中文目录':self.displayed,'状态台账':self.state_displayed,'状态历史':self.history_displayed,'分类与移动预览':self.class_displayed}.get(title,self.change_rows.get(title,[]))
        return rows[int(selected[0])] if selected else None

    def open_detail(self,title):
        row=self.selected(title)
        if row and row.get('官网详情页'):webbrowser.open(row['官网详情页'])

    def open_pdf(self):
        row=self.selected('中文目录')
        path=lib.storage.pdf_path(self.output(), {'filename': row['文件名'], 'relative_path': row.get('实际相对路径', '')}) if row else None
        if path and path.is_file():os.startfile(str(path))
        else:messagebox.showinfo('暂无PDF','选中条目尚无可用本地PDF。')

    def close(self):
        try:active=lib.is_running(self.output())
        except (ValueError,OSError):active=False
        if active or (self.process and self.process.poll() is None):
            answer=messagebox.askyesnocancel('任务运行中','是否安全暂停任务后关闭？\n选“否”将继续在后台运行，下次打开面板可查看进度。')
            if answer is None:return
            if answer:self.pause()
        self.root.destroy()


if __name__=='__main__':
    root=tk.Tk();App(root);root.mainloop()
