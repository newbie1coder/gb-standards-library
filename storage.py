"""Library-relative PDF paths and the shared Windows writer lock."""
import os
import stat
from contextlib import contextmanager
from pathlib import Path

FOLDERS = {'现行': '01_现行', '即将实施': '02_即将实施', '废止': '03_废止', '待核验': '04_待核验'}


def relative(record):
    return record.get('relative_path') or record['filename']


def path(root, relative_path):
    root = Path(root).resolve()
    rel = Path(relative_path)
    if not relative_path or rel.is_absolute() or rel.drive or any(
            p in ('.', '..') or ':' in p or p.endswith((' ', '.')) for p in rel.parts):
        raise ValueError('非法库内相对路径：' + str(relative_path))
    target = root / rel
    for component in [*reversed(target.parents), target]:
        if component == root or not component.is_relative_to(root):
            continue
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('库内路径包含符号链接或目录连接：' + str(component))
    # Every component has been checked for traversal/reparse points; no second resolve is needed.
    if not target.is_relative_to(root) or target == root:
        raise ValueError('路径超出库目录')
    return target


def pdf_path(root, record, name=None):
    target = path(root, relative(record))
    if target.suffix.lower() != '.pdf' or (name and target.name != name):
        raise ValueError('实际路径与规范PDF文件名不一致')
    return target


def identity(file):
    info = file.stat()
    if not file.is_file() or not info.st_ino:
        raise ValueError('无法确认文件身份：' + str(file))
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def require_no_movement(root):
    pending = Path(root) / '.gb_tool' / 'movement_pending.json'
    if pending.exists():
        raise RuntimeError('存在未完成的实体整理；请先续跑或回滚，禁止同时下载')


@contextmanager
def writer_lock(root):
    import msvcrt
    lock_path = Path(root) / '.gb_tool' / 'worker.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b'0'); lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('该目录已有更新任务或实体整理运行，请勿重复启动')
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
