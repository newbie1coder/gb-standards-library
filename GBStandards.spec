# Build with: python -m PyInstaller --noconfirm GBStandards.spec
from pathlib import Path
import os, sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

root=Path(SPECPATH)
# Conda-based venvs need their matching DLLs before unrelated tools on PATH.
conda_bin=Path(sys.base_prefix)/'Library'/'bin'
if conda_bin.is_dir():
    os.environ['PATH']=str(conda_bin)+os.pathsep+os.environ.get('PATH','')
datas=collect_data_files('ddddocr')
datas+=copy_metadata('ddddocr')
datas.append((str(root/'LICENSE'),'.'))
for name in ('numpy','onnxruntime','Pillow','opencv-python','PyMuPDF','beautifulsoup4','openpyxl'):
    datas+=copy_metadata(name)
a=Analysis([str(root/'app_entry.py')],pathex=[str(root)],
           binaries=collect_dynamic_libs('onnxruntime'),datas=datas,hiddenimports=['ddddocr'],
           excludes=['torch','tensorflow','matplotlib','pandas','scipy','IPython'],noarchive=False)
pyz=PYZ(a.pure)
gui=EXE(pyz,a.scripts,[],exclude_binaries=True,name='GBStandards',console=False)
worker=EXE(pyz,a.scripts,[],exclude_binaries=True,name='GBStandardsWorker',console=True)
coll=COLLECT(gui,worker,a.binaries,a.datas,strip=False,upx=False,name='GBStandards')
