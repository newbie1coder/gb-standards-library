"""Download publicly offered current GB PDFs; resume from a per-item SQLite ledger."""
import argparse
import csv
import http.cookiejar
import http.client
import os
import re
import sqlite3
import ssl
import sys
import time
from contextlib import contextmanager, nullcontext, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPSHandler, Request, build_opener

from bs4 import BeautifulSoup
import fitz
import standard_status as ss
import storage

ROOT = Path(__file__).resolve().parent.parent
CATALOG = Path(__file__).with_name("baseline") / "现行国家标准清单.csv"
OUTPUT = Path.home() / 'Documents' / 'GB_Chinese_Library' if getattr(sys, 'frozen', False) else Path(r"E:\GB_renew_pdf")
BASE = "https://openstd.samr.gov.cn/bzgk/std/"
VALID_NUMBER = re.compile(r"GB(?:/T|/Z)? \d+(?:\.\d+)?-\d{4}\Z")
RATE_SECONDS = 0.35
next_request = 0.0


class OfficialInsecureHTTPSHandler(HTTPSHandler):
    def https_open(self, req):
        target = urlsplit(req.full_url)
        if target.hostname == "openstd.samr.gov.cn" and target.port in (None, 443):
            return self.do_open(http.client.HTTPSConnection, req,
                                context=ssl._create_unverified_context())
        return super().https_open(req)


def request(opener, url, data=None):
    global next_request
    time.sleep(max(0, next_request - time.monotonic()))
    next_request = time.monotonic() + RATE_SECONDS
    return opener.open(Request(url, data=data), timeout=40)


def opener_for(hcno, insecure_official_tls=False):
    handler = OfficialInsecureHTTPSHandler() if insecure_official_tls else HTTPSHandler()
    opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()), handler)
    opener.addheaders = [("User-Agent", "Mozilla/5.0"),
                         ("Referer", BASE + "newGbInfo?hcno=" + hcno)]
    return opener


def detail(row, insecure_official_tls=False, status_library=None):
    hcno, number = row["官网记录ID"], row["标准号"]
    html = None
    evidence = None
    if status_library is not None and row['类别'] != '国家标准外文版':
        evidence = status_library / '.gb_tool' / 'status_evidence' / (hcno + '-' + str(time.time_ns()) + '.html')
        evidence.parent.mkdir(parents=True, exist_ok=True)
    try:
        with request(opener_for(hcno, insecure_official_tls), row["官网详情页"]) as response:
            if response.status != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                raise ValueError("官网详情不是 HTML")
            html = response.read()
    except (OSError, ValueError) as exc:
        if evidence:
            evidence.write_text(str(exc), encoding='utf-8')
            ss.record_detail(status_library, row, None, evidence, error=str(exc))
        raise
    if evidence:
        evidence.write_bytes(html)
        ss.record_detail(status_library, row, html, evidence, expected=row['状态'])
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    heading = soup.h1.get_text(" ", strip=True) if soup.h1 else ""
    state = soup.select_one(".tdlist span.text-success")
    state = state.get_text(" ", strip=True) if state else ""
    if row["类别"] != "国家标准外文版":
        state = ss.parse_detail(html, number)[0]
    if not title.endswith("|" + number) or number not in heading or state != row["状态"]:
        raise ValueError("官网详情身份或状态与清单不一致：" + number)
    button = soup.select_one("button.xz_btn")
    if button and button.get("data-value") != hcno:
        raise ValueError("官网下载按钮 ID 与清单不一致：" + number)
    message = soup.select_one(".tdlist .text-danger")
    reason = message.get_text(" ", strip=True) if message else ""
    return bool(button), reason[:250]


def filename(row):
    number = row["标准号"]
    if not VALID_NUMBER.fullmatch(number):
        raise ValueError("非法或未知标准号：" + number)
    stem = number.replace("GB/T ", "GBT ").replace("GB/Z ", "GBZ ")
    if row["类别"] == "国家标准外文版":
        language = row["语种"]
        if not re.fullmatch(r"[A-Z]{2,3}", language):
            raise ValueError("外文版语种缺失：" + number)
        stem += "_" + language
    return stem + ".pdf"


def pdf_pages(path):
    if not path.is_file() or path.stat().st_size < 1000:
        raise ValueError("PDF 文件过小")
    with path.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise ValueError("不是 PDF 文件")
    with fitz.open(path) as document:
        if document.page_count < 1:
            raise ValueError("PDF 没有页面")
        document.load_page(0)
        document.load_page(document.page_count - 1)
        return document.page_count


def download(row, target, ocr, insecure_official_tls=False):
    hcno = row["官网记录ID"]
    locale = "en" if row["类别"] == "国家标准外文版" else "zh"
    last_error = "验证码未通过"
    for attempt in range(3):
        opener = opener_for(hcno, insecure_official_tls)
        with request(opener, BASE + "showGb?" + urlencode({"type": "download", "hcno": hcno,
                                                            "request_locale": locale})) as response:
            response.read()
        with request(opener, BASE + "gc?_=" + str(int(time.time() * 1000))) as response:
            captcha = response.read()
        code = ocr.classification(captcha).strip()
        if not re.fullmatch(r"[A-Za-z0-9]{4,6}", code):
            last_error = "验证码识别结果无效"
            continue
        data = urlencode({"verifyCode": code}).encode()
        with request(opener, BASE + "verifyCode", data) as response:
            verified = response.read(50).decode("ascii", errors="replace").strip()
        if verified != "success":
            last_error = "验证码校验失败"
            continue
        part = target.with_suffix(".pdf.part")
        try:
            with request(opener, BASE + "viewGb?hcno=" + hcno) as response, part.open("wb") as file:
                first = response.read(131072)
                if not first.startswith(b"%PDF-"):
                    last_error = "验证通过但官网未返回 PDF"
                    continue
                file.write(first)
                while chunk := response.read(131072):
                    file.write(chunk)
                file.flush()
                os.fsync(file.fileno())
            pages = pdf_pages(part)
            part.rename(target)  # Windows refuses an unexpected existing destination.
            return target.stat().st_size, pages
        finally:
            part.unlink(missing_ok=True)
    raise ValueError(last_error)


def catalog_rows(path, allow_empty=False):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    if (not rows and not allow_empty) or len({row["官网记录ID"] for row in rows}) != len(rows):
        raise ValueError("官网清单数量或 ID 唯一性不符")
    for row in rows:
        if not re.fullmatch(r"[0-9A-F]{32}", row["官网记录ID"]):
            raise ValueError("非法官网记录 ID")
        if row["类别"] not in ("强制性国家标准", "推荐性国家标准", "指导性技术文件", "国家标准外文版"):
            raise ValueError("未知标准类别")
        if row["状态"] not in (("Published",) if row["类别"] == "国家标准外文版" else ("现行", "即将实施", "暂不实施")):
            raise ValueError("清单包含未支持的官方状态")
        filename(row)
        if row['官网详情页'] != BASE + 'newGbInfo?hcno=' + row['官网记录ID']:
            raise ValueError('清单详情链接与官网记录 ID 不符')
    return rows


@contextmanager
def connect(output):
    output.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(output / "download_state.sqlite3")
    db.execute("""CREATE TABLE IF NOT EXISTS results (
        hcno TEXT PRIMARY KEY, number TEXT NOT NULL, category TEXT NOT NULL,
        state TEXT NOT NULL, reason TEXT NOT NULL, filename TEXT NOT NULL,
        bytes INTEGER NOT NULL, pages INTEGER NOT NULL, observed_at TEXT NOT NULL)""")
    if 'relative_path' not in {r[1] for r in db.execute('PRAGMA table_info(results)')}:
        db.execute("ALTER TABLE results ADD COLUMN relative_path TEXT NOT NULL DEFAULT ''")
        db.commit()
    try:
        with db:
            yield db
    finally:
        db.close()


def save_result(db, row, state, reason, name, size=0, pages=0, relative_path=None):
    with db:
        db.execute("""INSERT INTO results
            (hcno,number,category,state,reason,filename,bytes,pages,observed_at,relative_path)
            VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(hcno) DO UPDATE SET
            number=excluded.number,category=excluded.category,state=excluded.state,reason=excluded.reason,
            filename=excluded.filename,bytes=excluded.bytes,pages=excluded.pages,observed_at=excluded.observed_at,
            relative_path=CASE WHEN ? IS NULL THEN results.relative_path ELSE excluded.relative_path END""",
            (row["官网记录ID"], row["标准号"], row["类别"], state, reason, name,
             size, pages, datetime.now(timezone.utc).isoformat(), relative_path or '', relative_path))


def export_report(db, output):
    with (output / "download_report.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["官网记录ID", "标准号", "类别", "结果", "原因", "文件名", "字节", "页数", "观测时间UTC", "实际相对路径"])
        writer.writerows(db.execute("SELECT * FROM results ORDER BY category,number"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=CATALOG, help="现行国标清单 CSV")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="PDF 和账本目录")
    parser.add_argument("--stop-file", type=Path, help="存在时在当前文件结束后暂停")
    parser.add_argument("--include-foreign", action="store_true", help="兼容历史任务；默认仅中文")
    parser.add_argument("--number", help="只处理指定标准号，用于试跑")
    parser.add_argument("--limit", type=int, help="本次最多处理多少条尚未完成的记录")
    parser.add_argument("--status", action="store_true", help="只查看进度，不联网")
    parser.add_argument("--retry-unavailable", action="store_true", help="重新检查此前无下载按钮的条目")
    parser.add_argument("--insecure-official-tls", action="store_true",
                        help="临时跳过 openstd.samr.gov.cn 的 HTTPS 证书校验（默认关闭）")
    parser.add_argument('--lock-held', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit 必须大于 0")
    rows = catalog_rows(args.catalog, allow_empty=True)
    rows = [r for r in rows if args.include_foreign or r['类别'] != '国家标准外文版']
    output = args.output.resolve()
    if args.status:
        from collections import Counter
        states = {}
        database = output / 'download_state.sqlite3'
        if database.exists():
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
                states = dict(db.execute('SELECT hcno,state FROM results'))
        print('清单条目：', len(rows))
        print('当前清单状态：', dict(Counter(states.get(r['官网记录ID'], 'pending') for r in rows)))
        print('输出目录：', output)
        return 0
    with (nullcontext() if args.lock_held else storage.writer_lock(output)):
        storage.require_no_movement(output)
        return run_download(args, rows, output)


def run_download(args, rows, output):
    with connect(output) as db:
        if args.insecure_official_tls:
            print("临时模式：仅跳过 openstd.samr.gov.cn 的 HTTPS 证书校验；官网证书恢复后请移除此选项。", flush=True)
        organized = any(Path(r[0]).parts and Path(r[0]).parts[0] in storage.FOLDERS.values()
                        for r in db.execute('SELECT relative_path FROM results') if r[0])
        ocr = None
        processed = failures = 0
        halted = paused = False
        failed_items = 0
        try:
            for row in rows:
                if args.stop_file and args.stop_file.exists():
                    paused = True
                    break
                if args.number and row["标准号"] != args.number:
                    continue
                if row["状态"] not in ("现行", "即将实施", "Published"):
                    continue
                hcno = row["官网记录ID"]
                name = filename(row)
                db.row_factory = sqlite3.Row
                found = db.execute("SELECT * FROM results WHERE hcno=?", (hcno,)).fetchone()
                previous = dict(found) if found else {}
                location = dict(previous) if previous else {'filename': name}
                if organized and previous.get('state') != 'downloaded' and not previous.get('relative_path') and row['类别'] != '国家标准外文版':
                    location['relative_path'] = str(Path(storage.FOLDERS[row['状态']]) / name)
                target = storage.pdf_path(output, location, name)
                relative_path = str(target.relative_to(output))
                if previous and previous["state"] == "downloaded":
                    try:
                        if previous['filename'] != name or target.stat().st_size != previous['bytes']:
                            raise ValueError('已下载文件与账本不一致；需要人工核验，禁止覆盖')
                        pdf_pages(target)
                        continue
                    except (OSError, ValueError, fitz.FileDataError) as exc:
                        print(f"本地已下载文件异常，停止以避免重复下载：{target}: {exc}", flush=True)
                        return 1
                if previous and previous["state"] == "unavailable" and not args.retry_unavailable:
                    continue
                if args.limit is not None and processed >= args.limit:
                    break
                try:
                    if target.exists():
                        try:
                            size, pages = target.stat().st_size, pdf_pages(target)
                        except (OSError, ValueError, fitz.FileDataError):
                            raise ValueError("目标存在但不是可用PDF；保留原文件，需先隔离核验")
                        else:
                            save_result(db, row, "downloaded", "已存在并通过 PDF 校验", name, size, pages, relative_path=relative_path)
                    if not target.exists():
                        available, reason = detail(row, args.insecure_official_tls, output)
                        if not available:
                            save_result(db, row, "unavailable", reason or "官网未提供下载按钮", name, relative_path=relative_path)
                        else:
                            if ocr is None:
                                sys.path.insert(0, str(Path(__file__).with_name('_vendor')))
                                import ddddocr
                                ocr = ddddocr.DdddOcr(show_ad=False)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            size, pages = download(row, target, ocr, args.insecure_official_tls)
                            save_result(db, row, "downloaded", "官网 PDF 下载成功", name, size, pages, relative_path=relative_path)
                    failures = 0
                except (HTTPError, URLError, OSError, ValueError, fitz.FileDataError) as exc:
                    save_result(db, row, "failed", str(exc)[:250], name, relative_path=relative_path)
                    failures += 1
                    failed_items += 1
                    if failures >= 5 or isinstance(exc, HTTPError) and exc.code in (403, 429):
                        print("连续失败或网站限制访问，已暂停：", exc, flush=True)
                        halted = True
                        break
                processed += 1
                result = db.execute('SELECT state,reason FROM results WHERE hcno=?', (hcno,)).fetchone()
                print(f"{processed}/{len(rows)} {row['标准号']}: {result[0]} {result[1]}", flush=True)
        except KeyboardInterrupt:
            paused = True
            print("用户暂停，已完成记录均已保存", flush=True)
        finally:
            export_report(db, output)
            print("进度报表：", output / "download_report.csv", flush=True)
        return 2 if paused else (1 if halted or failed_items else 0)


if __name__ == "__main__":
    raise SystemExit(main())
