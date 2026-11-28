"""Collect the four published national-standard lists from openstd.samr.gov.cn."""
import argparse
import csv
import gzip
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from openpyxl import Workbook


BASE = "https://openstd.samr.gov.cn/bzgk/std/"
TYPES = {1: "强制性国家标准", 2: "推荐性国家标准", 3: "指导性技术文件", 6: "国家标准外文版"}
SIZE = 50
HEADERS = ["类别", "标准号", "语种", "是否采标", "标准名称", "状态", "发布日期", "实施日期", "官网记录ID", "官网详情页"]
gate = threading.Lock()
next_request = 0.0
stop_file = None
status_filter = "PUBLISHED"
STATUS_NAMES = {"PUBLISHED": "现行", "TOBEIMP": "即将实施"}


def check_stop():
    if stop_file and stop_file.exists():
        raise InterruptedError('用户暂停目录采集；可续跑')


def url(kind, page):
    return BASE + "std_list_type?" + urlencode({"page": page, "pageSize": SIZE, "p.p1": kind,
                                                "p.p5": status_filter, "p.p90": "circulation_date", "p.p91": "desc"})


def fetch(kind, page):
    global next_request
    for attempt in range(3):
        check_stop()
        try:
            with gate:
                time.sleep(max(0, next_request - time.monotonic()))
                next_request = time.monotonic() + 0.6
            with urlopen(Request(url(kind, page), headers={"User-Agent": "Mozilla/5.0"}), timeout=25) as response:
                if response.status != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                    raise ValueError("Unexpected HTTP response")
                return response.read()
        except (OSError, ValueError):
            check_stop()
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def parse(raw, kind, page, expected):
    soup = BeautifulSoup(raw, "html.parser")
    table = soup.select_one("table.result_list")
    if not table:
        raise ValueError(f"{kind}/{page}: missing result table")
    match = re.search(r"(?:共|Total)\s*(\d+)\s*(?:条标准|standards)", soup.get_text(" ", strip=True), re.I)
    if not match or int(match[1]) != expected:
        raise ValueError(f"{kind}/{page}: total changed or missing")
    bodies = table.find_all("tbody", recursive=False)
    if len(bodies) != 2:
        raise ValueError(f"{kind}/{page}: table structure changed")
    rows = []
    for index, tr in enumerate(bodies[1].find_all("tr", recursive=False), (page - 1) * SIZE + 1):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td", recursive=False)]
        if len(cells) != (7 if kind in (3, 6) else 8) or cells[0] != str(index):
            raise ValueError(f"{kind}/{page}: row sequence or columns changed at {index}")
        link = tr.select_one("a[onclick*='showInfo']")
        identity = re.fullmatch(r"showInfo\('([0-9A-F]{32})'\);?", link["onclick"].strip()) if link else None
        if not identity or not cells[1] or not cells[3] or cells[4] not in (("现行", "Published") if status_filter == "PUBLISHED" else ("即将实施", "暂不实施")):
            raise ValueError(f"{kind}/{page}: identity or status missing at {index}")
        if kind == 6:
            number, language, title, status, published = cells[1:6]
            adopted, implemented = "", ""
        elif kind == 3:
            number, adopted, title, status, published = cells[1:6]
            language, implemented = "", ""
        else:
            number, adopted, title, status, published, implemented = cells[1:7]
            language = ""
        rows.append([TYPES[kind], number, language, adopted, title, status, published[:10], implemented[:10],
                     identity[1], BASE + "newGbInfo?hcno=" + identity[1]])
    if len(rows) != min(SIZE, expected - (page - 1) * SIZE):
        raise ValueError(f"{kind}/{page}: incomplete page")
    return rows


def main(argv=None):
    global stop_file, urlopen, status_filter
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("current_gb_20261125"))
    parser.add_argument('--status', choices=STATUS_NAMES, default='PUBLISHED')
    parser.add_argument('--all-languages', action='store_true', help='兼容历史采集；默认仅中文')
    parser.add_argument('--insecure-official-tls', action='store_true')
    parser.add_argument('--stop-file', type=Path)
    args = parser.parse_args(argv)
    stop_file = args.stop_file
    status_filter = args.status
    if args.insecure_official_tls:
        from download import opener_for
        urlopen = opener_for('', True).open
        print('临时模式：仅跳过 openstd.samr.gov.cn 的证书校验', flush=True)
    kinds = TYPES if args.all_languages else {k: v for k, v in TYPES.items() if k != 6}
    output = args.output.resolve()
    pages_dir = output / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    expected = {}
    for kind in kinds:
        raw = fetch(kind, 1)
        soup = BeautifulSoup(raw, "html.parser")
        match = re.search(r"(?:共|Total)\s*(\d+)\s*(?:条标准|standards)", soup.get_text(" ", strip=True), re.I)
        if not match:
            raise ValueError(f"{kind}: missing total")
        expected[kind] = int(match[1])
        parse(raw, kind, 1, expected[kind])
        with gzip.open(pages_dir / f"{kind}_0001.html.gz", "wb") as file:
            file.write(raw)
    print("Official totals:", expected, "sum:", sum(expected.values()), flush=True)
    tasks = []
    for kind, total in expected.items():
        for page in range(2, math.ceil(total / SIZE) + 1):
            target = pages_dir / f"{kind}_{page:04}.html.gz"
            if target.exists():
                try:
                    with gzip.open(target, "rb") as file:
                        parse(file.read(), kind, page, total)
                    continue
                except (OSError, ValueError):
                    target.unlink()
            tasks.append((kind, page, target))

    def save(task):
        kind, page, target = task
        raw = fetch(kind, page)
        parse(raw, kind, page, expected[kind])
        with gzip.open(target, "wb") as file:
            file.write(raw)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save, task) for task in tasks]
        for done, future in enumerate(as_completed(futures), 1):
            future.result()
            if done % 50 == 0 or done == len(tasks):
                print(f"Saved {done}/{len(tasks)} pending pages", flush=True)
    records = []
    for kind, total in expected.items():
        for page in range(1, math.ceil(total / SIZE) + 1):
            with gzip.open(pages_dir / f"{kind}_{page:04}.html.gz", "rb") as file:
                records.extend(parse(file.read(), kind, page, total))
    if len(records) != sum(expected.values()) or len({r[-2] for r in records}) != len(records):
        raise ValueError("Final count or record-ID uniqueness check failed")
    for kind in kinds:
        raw = fetch(kind, 1)
        if [r[-2] for r in parse(raw, kind, 1, expected[kind])] != [r[-2] for r in records if r[0] == TYPES[kind]][:SIZE]:
            raise ValueError(f"{kind}: first page changed during collection")
    csv_path = output / (STATUS_NAMES[status_filter] + "国家标准清单.csv")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(HEADERS)
        writer.writerows(records)
    book = Workbook(write_only=True)
    sheet = book.create_sheet(STATUS_NAMES[status_filter] + "国家标准")
    sheet.append(HEADERS)
    for row in records:
        sheet.append(row)
    xlsx_path = output / (STATUS_NAMES[status_filter] + "国家标准清单.xlsx")
    book.save(xlsx_path)
    (output / "采集说明.txt").write_text(
        f"来源：{BASE}std_list_type；筛选：{status_filter}；采集结束（UTC）：{datetime.now(timezone.utc).isoformat()}\n"
        + "分类条数：" + ", ".join(f"{TYPES[k]} {v}" for k, v in expected.items()) + f"；总数 {len(records)}。\n"
        + "每条保留官网记录ID和详情链接；原始分页响应保存在 pages 目录。列表为逐页采集，非网站原子快照。\n", encoding="utf-8")
    print(f"Complete: {len(records)} records; {xlsx_path}", flush=True)


if __name__ == "__main__":
    main()
