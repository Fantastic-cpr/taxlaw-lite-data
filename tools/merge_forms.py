#!/usr/bin/env python3
"""把法规附件里的 Excel 表样自动并入申报表库（data/forms.bin）。

规则
----
- 只看扩展名 xls / xlsx 的附件
- 文件名必须像一张表（含「表」），排除「目录 / 清单 / 名单 / 说明」
- 按附件 URL 去重，已在库里的不重复并入
- 税种、文号、日期取自所属法规；日期用法规的落款日期
- 预览：解析第一个工作表，生成 `<div class="fsheet">` + `<table class="ft">`，
  与既有 139 张表的渲染格式保持一致（表头行用 class="hd"）

用法
----
    python3 tools/merge_forms.py --dry-run    # 只列出会并入哪些，不写文件
    python3 tools/merge_forms.py              # 写入 data/forms.bin 并更新清单

依赖 xlrd（.xls）与 openpyxl（.xlsx）。云端跑的时候在 workflow 里 pip 安装。
"""

import argparse
import gzip
import hashlib
import html
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BASE, ".."))
DATA = os.path.join(ROOT, "data")
MANIFEST = os.path.join(DATA, "manifest.json")

EXCEL_EXT = ("xls", "xlsx")
NAME_OK = re.compile(r"表")
NAME_NO = re.compile(r"目录|清单|名单|说明|通知|公告|批复|函")
MAX_ROWS = 120
MAX_COLS = 30

UA = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Referer": "https://fgk.chinatax.gov.cn/zcfgk/",
}


def log(msg):
    print(msg, flush=True)


def fetch_bytes(url, retry=2):
    for i in range(retry + 1):
        try:
            safe_url = urllib.parse.quote(url, safe=":/?&=#%")
            req = urllib.request.Request(safe_url, headers=UA)
            with urllib.request.urlopen(req, timeout=45) as r:
                return r.read()
        except Exception:
            if i == retry:
                raise
            import time
            time.sleep(1.5 * (i + 1))


def esc(s):
    return html.escape(str(s), quote=False).replace("\n", " ").strip()


def sheet_html(name, grid, merges):
    """把表格渲染成表样 HTML。

    - 还原合并单元格（colspan/rowspan）——政府表样大量合并，不还原会挤成一列
    - 每行只画到最后一个有内容的列，避免整排空格子
    - 整行只有一个格子 → 当作整行标题，colspan 铺满
    - 第一行「有多个格子」的内容行 → 表头，用 class="hd"
    """
    if not grid:
        return ""
    nr = len(grid)
    nc = max((len(r) for r in grid), default=0)
    if not nc:
        return ""

    span, covered = {}, set()
    for r1, r2, c1, c2 in merges:
        r1, r2 = max(0, r1), min(nr, r2)
        c1, c2 = max(0, c1), min(nc, c2)
        if r2 <= r1 or c2 <= c1:
            continue
        span[(r1, c1)] = [r2 - r1, c2 - c1]
        for rr in range(r1, r2):
            for cc in range(c1, c2):
                if (rr, cc) != (r1, c1):
                    covered.add((rr, cc))

    out = ['<div class="fsheet">' + esc(name) + '</div><table class="ft">']
    header_done = False
    for r in range(nr):
        row = grid[r]
        lastc = -1
        for c in range(nc):
            if (r, c) in span or (c < len(row) and str(row[c]).strip()):
                lastc = c
        if lastc < 0:
            continue
        cells = []
        for c in range(lastc + 1):
            if (r, c) in covered:
                continue
            val = row[c] if c < len(row) else ""
            rs, cs = span.get((r, c), [1, 1])
            cells.append((val, cs, rs))
        if not cells:
            continue
        if len(cells) == 1 and cells[0][1] == 1 and cells[0][2] == 1:
            out.append('<tr><td colspan="%d" class="cap">%s</td></tr>' % (nc, esc(cells[0][0])))
            continue
        cls = ""
        if not header_done and len([c for c in cells if str(c[0]).strip()]) >= 2:
            cls = ' class="hd"'
            header_done = True
        tds = []
        for val, cs, rs in cells:
            attr = ""
            if cs > 1:
                attr += ' colspan="%d"' % cs
            if rs > 1:
                attr += ' rowspan="%d"' % rs
            tds.append("<td%s%s>%s</td>" % (cls, attr, esc(val)))
        out.append("<tr>" + "".join(tds) + "</tr>")
    out.append("</table>")
    return "".join(out)


def parse_workbook(blob, ext):
    """返回 [(工作表名, 单元格网格, 合并范围), ...]，最多 3 张表。"""
    if ext == "xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets[:3]:
            rows = []
            for r in ws.iter_rows(values_only=True):
                rows.append(["" if v is None else v for v in r])
                if len(rows) >= MAX_ROWS:
                    break
            mg = [(m.min_row - 1, m.max_row, m.min_col - 1, m.max_col) for m in ws.merged_cells.ranges]
            out.append((ws.title, rows, mg))
        return out
    import xlrd
    bk = xlrd.open_workbook(file_contents=blob)
    out = []
    for sh in bk.sheets()[:3]:
        rows = []
        for ri in range(min(sh.nrows, MAX_ROWS)):
            rows.append([sh.cell_value(ri, ci) for ci in range(min(sh.ncols, MAX_COLS))])
        merges = [(rlo, rhi, clo, chi) for rlo, rhi, clo, chi in sh.merged_cells]
        out.append((sh.name, rows, merges))
    return out


def keywords(name, law_title):
    base = re.sub(r"[《》()（）\[\]【】]", " ", name)
    words = [w.strip() for w in re.split(r"[\s,，、]+", base) if len(w.strip()) >= 3]
    seen, out = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return ",".join(out[:8]) or name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="最多并入几张（调试用）")
    args = ap.parse_args()

    mf = json.load(open(MANIFEST, encoding="utf-8"))
    idx = json.loads(gzip.decompress(open(os.path.join(ROOT, mf["index"]["file"]), "rb").read()).decode("utf-8"))
    by_id = {r[0]: r for r in idx}

    att = {}
    a_meta = mf.get("attachments")
    att_file = os.path.join(ROOT, a_meta["file"]) if a_meta else ""
    if att_file and os.path.exists(att_file):
        att = json.loads(gzip.decompress(open(att_file, "rb").read()).decode("utf-8"))
    if not att:
        log("没有附件清单，先跑抓取")
        return

    forms_path = os.path.join(DATA, "forms.bin")
    forms = json.loads(gzip.decompress(open(forms_path, "rb").read()).decode("utf-8")) if os.path.exists(forms_path) else []
    have = {r[6] for r in forms}
    next_id = max((r[0] for r in forms), default=0) + 1
    log("库内已有 %d 张，附件清单 %d 篇" % (len(forms), len(att)))

    added, skipped_name, skipped_dup, failed = [], 0, 0, 0
    for sid, items in att.items():
        law = by_id.get(int(sid))
        if not law:
            continue
        for name, url, ext in items:
            if ext not in EXCEL_EXT:
                continue
            if url in have:
                skipped_dup += 1
                continue
            if NAME_NO.search(name) or not NAME_OK.search(name):
                skipped_name += 1
                continue
            try:
                blob = fetch_bytes(url)
                sheets = parse_workbook(blob, ext)
            except Exception as e:
                failed += 1
                log("  解析失败 %s：%s" % (name[:36], e))
                continue
            if not sheets:
                failed += 1
                continue
            title = re.sub(r"\.(xls|xlsx)$", "", name, flags=re.I)
            preview = sheet_html(sheets[0][0], sheets[0][1], sheets[0][2])
            entry = [next_id, title, law[8] or "其他税费", "表样", law[7] or "",
                     law[6] or "", url, ext, keywords(title, law[1]), 0,
                     preview, "", len(sheets)]
            forms.append(entry)
            have.add(url)
            added.append(title)
            next_id += 1
            log("  + [%d] %s" % (entry[0], title[:44]))
            if args.limit and len(added) >= args.limit:
                break
        if args.limit and len(added) >= args.limit:
            break

    log("\n并入 %d 张；跳过：重名/重复 %d、不像表 %d、解析失败 %d"
        % (len(added), skipped_dup, skipped_name, failed))
    if args.dry_run or not added:
        if added:
            log("（dry-run，未写文件）")
        return

    forms.sort(key=lambda r: r[0])
    raw = gzip.compress(json.dumps(forms, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                        compresslevel=9, mtime=0)
    open(forms_path, "wb").write(raw)
    mf["forms"] = {"file": "data/forms.bin", "bytes": len(raw),
                   "sha256": hashlib.sha256(raw).hexdigest(), "count": len(forms)}
    json.dump(mf, open(MANIFEST, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    log("申报表库已更新：%d 张，%.0f KB" % (len(forms), len(raw) / 1024))


if __name__ == "__main__":
    main()
