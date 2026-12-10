#!/usr/bin/env python3
"""轻量版数据更新工具：新增/修订/删除法规后重建索引层与全文层。

用法:
  python3 tools/update_lite.py --patch new_laws.json --note "2026-12-09 新增政策"

patch 为 JSON 数组，每条 10 字段: [id,title,body,cat,source,aging,date,docNo,tax,url]
id 已存在则覆盖，不存在则追加。--delete ids.json 可传要删除的 id 数组。
"""

import argparse
import gzip
import hashlib
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
MANIFEST = os.path.join(DATA_DIR, "manifest.json")
SNIPPET = 120
CHUNK = 1100


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def write_gz(name, obj):
    raw = gzip.compress(dump(obj), compresslevel=9, mtime=0)
    with open(os.path.join(DATA_DIR, name), "wb") as f:
        f.write(raw)
    return {"file": "data/" + name, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest()}


def bump(v):
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(-lite)?$", v or "1.1.0-lite")
    if not m:
        return "1.1.1-lite"
    return "%s.%s.%d-lite" % (m.group(1), m.group(2), int(m.group(3)) + 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--patch")
    ap.add_argument("--delete")
    ap.add_argument("--note", default="")
    ap.add_argument("--att", default="", help="附件清单 JSON（不传则自动找 patch 同名的 _att.json）")
    args = ap.parse_args()
    if not args.patch and not args.delete:
        ap.error("至少指定 --patch 或 --delete")

    mf = json.load(open(MANIFEST, encoding="utf-8"))
    # 版本号先算出来：数据文件名带上版本，CDN 缓存就不会串版本
    newv = bump(mf.get("version"))
    idx = json.loads(gzip.decompress(open(os.path.join(ROOT, mf["index"]["file"]), "rb").read()).decode("utf-8"))
    bodies = []
    for p in mf["fullParts"]:
        bodies.extend(json.loads(gzip.decompress(open(os.path.join(ROOT, p["file"]), "rb").read()).decode("utf-8")))
    rows = []
    for i, r in enumerate(idx):
        rows.append([r[0], r[1], bodies[i], r[3], r[4], r[5], r[6], r[7], r[8], r[9]])
    before = len(rows)
    added = updated = removed = 0
    added_titles = []

    if args.delete:
        ids = set(json.load(open(args.delete, encoding="utf-8")))
        rows = [r for r in rows if r[0] not in ids]
        removed = before - len(rows)

    if args.patch:
        patch = json.load(open(args.patch, encoding="utf-8"))
        existing = {r[0]: i for i, r in enumerate(rows)}
        for r in patch:
            if len(r) != 10:
                raise SystemExit("条目字段数必须为 10: %r" % (r[:2],))
            if r[0] in existing:
                rows[existing[r[0]]] = r
                updated += 1
            else:
                existing[r[0]] = len(rows)
                rows.append(r)
                added_titles.append(r[1])
                added += 1

    rows.sort(key=lambda r: r[0], reverse=True)
    old = [mf["index"]["file"]] + [p["file"] for p in mf["fullParts"]]
    if mf.get("attachments"):
        old.append(mf["attachments"]["file"])

    # 附件清单：在旧清单基础上合并本次新增的（按法规 id 归属）
    att = {}
    if mf.get("attachments"):
        try:
            att = json.loads(gzip.decompress(open(os.path.join(ROOT, mf["attachments"]["file"]), "rb").read()).decode("utf-8"))
        except Exception:
            att = {}
    att_src = args.att or ((args.patch or "").replace(".json", "_att.json"))
    base_n = len(att)
    if att_src and os.path.exists(att_src):
        att.update({str(k): v for k, v in json.load(open(att_src, encoding="utf-8")).items()})
    if att:
        print("附件清单：原有 %d 篇，合并后 %d 篇" % (base_n, len(att)))
    if args.delete:
        for i in json.load(open(args.delete, encoding="utf-8")):
            att.pop(str(i), None)

    new_idx = [[r[0], r[1], r[2][:SNIPPET], r[3], r[4], r[5], r[6], r[7], r[8], r[9]] for r in rows]
    new_bodies = [r[2] for r in rows]
    index_meta = write_gz("index-%s.bin" % newv, new_idx)
    index_meta["rows"] = len(new_idx)
    full = []
    for i in range(0, len(new_bodies), CHUNK):
        part = write_gz("full-%s-%02d.bin" % (newv, i // CHUNK + 1), new_bodies[i:i + CHUNK])
        part["rows"] = len(new_bodies[i:i + CHUNK])
        full.append(part)
    if att:
        a_meta = write_gz("att-%s.bin" % newv, att)
        a_meta["count"] = len(att)
        mf["attachments"] = a_meta
    else:
        mf.pop("attachments", None)

    for name in old:
        path = os.path.join(ROOT, name)
        if os.path.exists(path) and name not in [index_meta["file"]] + [p["file"] for p in full]:
            os.remove(path)

    dates = [str(r[6]) for r in rows if len(r) > 6 and str(r[6])]
    mf["version"] = newv
    mf["dataDate"] = max(dates)
    mf["total"] = len(rows)
    mf["index"] = index_meta
    mf["fullParts"] = full
    if args.note:
        mf["note"] = args.note
    if added or updated or removed:
        rec = {
            "date": mf["dataDate"],
            "v": mf["version"],
            "total": len(rows),
            "added": added,
            "updated": updated,
            "removed": removed,
            "note": args.note or "",
            "titles": added_titles[:6],
        }
        mf["release"] = ([rec] + list(mf.get("release") or []))[:15]
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(mf, f, ensure_ascii=False, indent=2)

    print("更新完成: %d -> %d 篇（新增 %d / 修订 %d / 删除 %d）" % (before, len(rows), added, updated, removed))
    print("版本 %s，索引 %.2f MB，全文 %.2f MB" %
          (mf["version"], index_meta["bytes"] / 1024 / 1024,
           sum(p["bytes"] for p in full) / 1024 / 1024))
    print("重新发布轻量版目录即可，同事打开会自动拉新版本。")


if __name__ == "__main__":
    main()
