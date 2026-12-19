#!/usr/bin/env python3
"""把库里每篇法规的展示日期，从「网站发布时间」改成「正文落款的成文日期」。

正文已在 data/full-*.bin 里，不需要重抓页面；直接复用 fetch_new_laws.doc_date 的判定，
生成 patch 交给 update_lite.py 重建（已有 id 会走 updated 分支，版本号 +1）。

  python3 tools/backfill_dates.py            # 只统计
  python3 tools/backfill_dates.py --apply    # 生成 patch 并直接重建
"""

import argparse
import gzip
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BASE, ".."))
DATA = os.path.join(ROOT, "data")
MANIFEST = os.path.join(DATA, "manifest.json")

sys.path.insert(0, BASE)
from fetch_new_laws import doc_date  # noqa: E402

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "state", "date_patch.json"))
    a = ap.parse_args()

    mf = json.load(open(MANIFEST, encoding="utf-8"))
    idx = json.loads(gzip.decompress(open(os.path.join(ROOT, mf["index"]["file"]), "rb").read()).decode("utf-8"))
    bodies = []
    for p in mf["fullParts"]:
        bodies.extend(json.loads(gzip.decompress(open(os.path.join(ROOT, p["file"]), "rb").read()).decode("utf-8")))
    if len(idx) != len(bodies):
        raise SystemExit("索引与正文条数不一致")

    patch, changed, kept, empty = [], 0, 0, 0
    samples = []
    for r, body in zip(idx, bodies):
        old = r[6] or ""
        new = doc_date(body, old)
        if new != old:
            changed += 1
            if len(samples) < 5:
                samples.append((r[0], old, new))
        elif old:
            kept += 1
        if not new:
            empty += 1
        patch.append([r[0], r[1], body, r[3], r[4], r[5], new, r[7], r[8], r[9]])

    n = len(patch)
    print("库内 %d 篇，现版本 %s" % (n, mf.get("version")))
    print("日期需改：%d（%.1f%%）  不变：%d  仍为空：%d" % (changed, changed * 100.0 / max(n, 1), kept, empty))
    for i, o, nw in samples:
        print("  样本 id=%s  %s -> %s" % (i, o or "(空)", nw or "(空)"))

    if not a.apply:
        print("（只统计。确认后加 --apply 才会写文件并重建）")
        return

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(patch, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print("已写 %s" % a.out)
    rc = subprocess.call([sys.executable, os.path.join(BASE, "update_lite.py"),
                          "--patch", a.out, "--note", "日期改用正文落款的成文日期"])
    if rc:
        raise SystemExit("update_lite.py 失败：%d" % rc)
    print("重建完成")

if __name__ == "__main__":
    main()
