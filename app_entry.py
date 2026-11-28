"""Packaged GUI and worker entry; scripts remain usable from Python."""
import sys
import multiprocessing


def main():
    multiprocessing.freeze_support()
    # Frozen workers do not reliably honor PYTHONIOENCODING on Windows.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding='utf-8')
    if len(sys.argv)>1 and sys.argv[1]=='--self-test':
        return self_test(sys.argv[2])
    if len(sys.argv)>1 and sys.argv[1]=='--worker':
        import catalog, compare_catalogs, download, run_all, movement
        modules={'catalog.py':catalog,'compare_catalogs.py':compare_catalogs,
                 'download.py':download,'run_all.py':run_all,'movement.py':movement}
        name=sys.argv[2]
        sys.argv=[name,*sys.argv[3:]]
        return modules[name].main()
    import tkinter as tk
    from dashboard import App
    root=tk.Tk();App(root);root.mainloop()


def self_test(directory):
    """Offline packaged-runtime check, using only newly generated fixtures."""
    import io, json, sqlite3, ssl, subprocess
    from pathlib import Path
    import tkinter as tk
    import fitz, ddddocr, openpyxl
    from PIL import Image, ImageDraw
    import dashboard, library
    target=Path(directory).resolve();target.mkdir(parents=True,exist_ok=False)
    with fitz.open() as pdf:
        pdf.new_page().insert_text((40,40),'GB Standards packaging test')
        pdf.save(target/'sample.pdf')
    with fitz.open(target/'sample.pdf') as pdf:
        assert pdf.page_count==1
        pdf[0].get_pixmap()
    workbook=openpyxl.Workbook();workbook.save(target/'sample.xlsx')
    with sqlite3.connect(':memory:') as db:db.execute('select 1').fetchone()
    ssl.create_default_context()
    picture=Image.new('RGB',(120,40),'white');ImageDraw.Draw(picture).text((5,5),'1234',fill='black')
    data=io.BytesIO();picture.save(data,format='PNG')
    engine=ddddocr.DdddOcr(show_ad=False)
    assert isinstance(engine.classification(data.getvalue()),str)
    dashboard.CONFIG=target/'settings.json'
    library.save_json(dashboard.CONFIG,{'output':str(target/'library')})
    original=dashboard.App.refresh
    try:
        dashboard.App.refresh=lambda self,*a,**k:None
        window=tk.Tk();window.withdraw();app=dashboard.App(window)
        window.update_idletasks();assert len(app.book.tabs())==6
        window.destroy()
    finally:dashboard.App.refresh=original
    command=library.command('run_all.py',['--help'])
    child=subprocess.run(command,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
    assert child.returncode==0,child.stderr.decode(errors='replace')
    result={'pdf':True,'xlsx':True,'sqlite':True,'tls':True,'ocr_model':True,'tk_panel':True,'worker_subprocess':True}
    (target/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result),flush=True)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
