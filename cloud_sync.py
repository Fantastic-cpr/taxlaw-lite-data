#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""税收法规库云端同步：全量初始化 + 每日增量，均通过数据面 REST API 读写云数据库。

无第三方依赖，仅用标准库 urllib/gzip/json。可在 WorkBuddy 云端沙箱直接运行。

用法：
  python3 cloud_sync.py --init          # 全量：从 jsDelivr 拉 12145 条写入
  python3 cloud_sync.py --daily         # 增量：从税务总局抓新政策写入
  python3 cloud_sync.py --init --dry-run
  python3 cloud_sync.py --daily --dry-run
"""
import argparse
import datetime
import gzip
import json
import re
import sys
import time
import urllib.parse
import urllib.request

API = "https://tax-law-cloud.app.workbuddy.host/.cloud/database/rest/laws"
FORMS_API = "https://tax-law-cloud.app.workbuddy.host/.cloud/database/rest/forms"
META_API = "https://tax-law-cloud.app.workbuddy.host/.cloud/database/rest/meta"
KEY = "wbpk_apF339x0AhkVGqpvK8Zk1e_TWOPGyRaMJ1T5HMbwqYDJ1UIEzezTZb0"
CDN = "https://cdn.jsdelivr.net/gh/Fantastic-cpr/taxlaw-lite-data@main/"
LOGS = []

# forms.bin 13 列 → 云数据库具名列（顺序与轻量版数组下标一一对应）
FORM_COLS = ["id", "title", "tax", "kind", "doc_no", "pub_date", "url",
             "fmt", "sheets", "num", "sample_html", "guide_text", "law_id"]

# 总局法规库
TAX_API = "https://www.chinatax.gov.cn/getFileListByCodeId"
CHANNEL = "29a88b67e4b149cfa9fac7919dfb08a5"
CAT_MAP = {
    "c100009": "法律", "c100010": "行政法规", "c100011": "税务部门规章",
    "c100012": "税务规范性文件", "c100013": "财税文件", "c100015": "政策解读",
    "c102416": "财税文件", "c102424": "工作通知", "c102439": "其他文件",
    "c103097": "政策解读", "c100016": "其他文件",
}
TAX_RULES = [
    ("增值税", ["增值税", "留抵", "发票"]), ("消费税", ["消费税"]),
    ("企业所得税", ["企业所得税", "所得税"]), ("个人所得税", ["个人所得税", "个税"]),
    ("印花税", ["印花税"]), ("车辆购置税", ["车辆购置税"]),
    ("土地增值税", ["土地增值税"]),
    ("关税与进出口税收", ["出口退税", "关税", "进口"]),
    ("税收征管与救济", ["征管", "申报", "行政复议", "税务检查", "处罚", "登记"]),
    ("国际税收", ["跨境", "非居民", "国际税收"]),
]


def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    LOGS.append(line)


def req(url, data=None, headers=None, timeout=40, retry=2, raw=False):
    h = {"x-wb-webapp-access-key": KEY}
    if headers:
        h.update(headers)
    for i in range(retry + 1):
        try:
            r = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                buf = resp.read()
                return resp.status, (buf if raw else buf.decode("utf-8", "ignore"))
        except Exception as e:
            if i == retry:
                raise
            time.sleep(1.5 * (i + 1))


def db_get_ids():
    """取库内所有 id 和 url，用于去重与定起始 id。"""
    ids, urls = set(), set()
    offset = 0
    while True:
        u = API + "?select=id,url&order=id.asc&limit=1000&offset=%d" % offset
        _, txt = req(u)
        rows = json.loads(txt)
        if not rows:
            break
        for r in rows:
            ids.add(r["id"])
            if r.get("url"):
                urls.add(norm_url(r["url"]))
        offset += len(rows)
        if len(rows) < 1000:
            break
    return ids, urls


def db_newest_date(fallback=""):
    """库里最新一篇的 pub_date。meta 的「数据截至」应当取它，而不是写入当天。"""
    try:
        u = API + "?select=pub_date&order=pub_date.desc&limit=1"
        _, txt = req(u)
        rows = json.loads(txt)
        if rows and rows[0].get("pub_date"):
            return rows[0]["pub_date"]
    except Exception as e:
        log("取最新日期失败：%s" % e)
    return fallback or time.strftime("%Y-%m-%d")


def db_upsert(rows):
    """批量 upsert。rows 为 dict 列表，每批 40 条。"""
    ok = 0
    B = 40
    for i in range(0, len(rows), B):
        batch = rows[i:i + B]
        body = json.dumps(batch, ensure_ascii=False).encode("utf-8")
        st, txt = req(API, data=body, headers={
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        })
        if st not in (200, 201, 204):
            raise RuntimeError("写入失败 HTTP %s: %s" % (st, txt[:300]))
        ok += len(batch)
        log("已写入 %d/%d" % (ok, len(rows)))
    return ok


def norm_url(u):
    u = (u or "").strip().replace("https://", "http://").strip("/")
    return u.replace("http://www.chinatax.gov.cn/zcfgk/", "http://fgk.chinatax.gov.cn/zcfgk/")


def get_manifest():
    _, txt = req(CDN + "data/manifest.json?t=%d" % int(time.time()))
    return json.loads(txt)


def fetch_gz(path, manifest_holder):
    """拉一个 gz 分片；若 404（云端版本在跑的过程中升级），重读 manifest 换文件名重试。"""
    for attempt in range(4):
        urls = [CDN + path + "?t=%d" % int(time.time()),
                "https://raw.githubusercontent.com/Fantastic-cpr/taxlaw-lite-data/main/" + path]
        for u in urls:
            try:
                _, buf = req(u, raw=True, retry=1, timeout=60)
                return json.loads(gzip.decompress(buf).decode("utf-8"))
            except Exception:
                continue
        # 两条源都失败：版本可能变了，重读 manifest 并按序号取新文件名
        mf = get_manifest()
        manifest_holder[0] = mf
        if "index" in path:
            path = mf["index"]["file"]
        else:
            import re as _re
            m = _re.search(r"-(\d+)\.bin$", path)
            seq = int(m.group(1)) if m else path
            cand = [p["file"] for p in mf["fullParts"] if p["file"].endswith("-%02d.bin" % seq)]
            if cand:
                path = cand[0]
        log("分片重试 %d：改用 %s" % (attempt + 1, path))
    raise RuntimeError("分片拉取失败：%s" % path)


def init_from_cdn():
    """从 jsDelivr 拉全量 index+full，合并后写入云数据库。"""
    log("=== 全量初始化开始 ===")
    mf_holder = [get_manifest()]
    mf = mf_holder[0]
    log("云端数据版本 %s，共 %s 篇" % (mf.get("version"), mf.get("total")))

    from concurrent.futures import ThreadPoolExecutor
    idx = fetch_gz(mf["index"]["file"], mf_holder)
    log("索引层 %d 条" % len(idx))

    # 并发拉 12 个全文分片，显著缩短耗时
    paths = [p["file"] for p in mf_holder[0]["fullParts"]]
    with ThreadPoolExecutor(max_workers=6) as ex:
        parts = list(ex.map(lambda p: fetch_gz(p, mf_holder), paths))
    bodies = []
    for part in parts:
        bodies.extend(part)
    log("全文层 %d 条" % len(bodies))

    if len(idx) != len(bodies):
        raise RuntimeError("索引与全文条数不一致：%d / %d" % (len(idx), len(bodies)))

    to_write = []
    for i, r in enumerate(idx):
        to_write.append({
            "id": r[0], "title": r[1], "body": bodies[i], "summary": bodies[i][:120],
            "cat": r[3], "source": r[4], "aging": r[5],
            "pub_date": r[6], "doc_no": r[7], "tax": r[8], "url": r[9],
        })

    # 注意：POC 阶段的假条目 id 12146/12147/999999 不在此数据集中，需另行清理
    log("待写入 %d 条（upsert 覆盖）" % len(to_write))
    n = db_upsert(to_write)
    log("=== 全量初始化完成：写入 %d 条 ===" % n)


def fetch_tax(url, data=None, retry=2):
    h = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Referer": "https://fgk.chinatax.gov.cn/zcfgk/c100006/listflfg.html",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    for i in range(retry + 1):
        try:
            r = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(r, timeout=25) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception:
            if i == retry:
                raise
            time.sleep(1.5 * (i + 1))


def clean(s):
    s = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", "", s)
    s = re.sub(r"<br\s*/?>|</p>|</div>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    import html
    s = html.unescape(s)
    s = re.sub(r"[ \t\r]+", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def guess_tax(title, body):
    text = title + body[:1500]
    found = [t for t, kws in TAX_RULES if any(k in text for k in kws)]
    return ",".join(found[:3]) if found else "其他税费"


DOC_DATE_RE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
JUNK_LINE_RE = re.compile(r"^(【[^】]{1,8}】|--?>|→|扫一扫.*|分享到.*|关闭窗口.*|打印本页.*)$")


def doc_date(body, fallback=""):
    """取正文落款日期（成文日期），取不到退回网站发布时间 PubDate。

    判定：末尾若干行里「整行只有一个日期」的最后一个 → 末尾最后一个日期 → PubDate。
    遇到未来日期跳过（末句常是「自2027年1月1日起施行」），落款不会比今天晚。
    """
    if not body:
        return fallback
    lines = [l.strip() for l in body[-800:].splitlines() if l.strip()]
    lines = [l for l in lines if not JUNK_LINE_RE.match(l)]
    for line in reversed(lines[-14:]):
        m = re.fullmatch(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", line)
        if m:
            got = _iso(m.groups())
            if got:
                return got
    for groups in reversed(DOC_DATE_RE.findall("\n".join(lines[-14:])[-400:])):
        got = _iso(groups)
        if got:
            return got
    return fallback


def _iso(groups):
    try:
        y, m, d = (int(x) for x in groups)
        day = datetime.date(y, m, d)
    except Exception:
        return None
    if day > datetime.date.today() + datetime.timedelta(days=7) or y < 1949:
        return None
    return "%04d-%02d-%02d" % (y, m, d)


def parse_detail(url):
    url = url.replace("http://www.chinatax.gov.cn/zcfgk/", "https://fgk.chinatax.gov.cn/zcfgk/")
    h = fetch_tax(url)
    meta = dict(re.findall(r'<meta name="(\w+)" content="([^"]*)"', h))
    title = meta.get("ArticleTitle", "")
    pub = meta.get("PubDate", "")[:10]
    m = re.search(r'class="arc_cont"[^>]*>([\s\S]*?)</div>\s*</div>', h)
    if not m:
        m = re.search(r'class="arc_cont"[^>]*>([\s\S]*?)</div>', h)
    body = clean(m.group(1)) if m else ""
    docno = ""
    m2 = re.search(r'class="arctips"[\s\S]*?<h5[^>]*>([^<]+)</h5>', h)
    if m2:
        import html
        docno = html.unescape(m2.group(1)).strip()
        if docno in ("（ ）", "()", "") or len(docno) > 120:
            docno = ""
    aging = "未标注"
    if "全文废止" in h or "已废止" in h:
        aging = "全文废止"
    elif "尚未生效" in h:
        aging = "尚未生效"
    elif "全文有效" in h:
        aging = "全文有效"
    cat = "其他文件"
    for k, v in CAT_MAP.items():
        if k in url:
            cat = v
            break
    if not body or not title:
        return None
    pub = doc_date(body, pub)
    return [title.strip(), body, cat, "法规库", aging, pub, docno,
            guess_tax(title, body), url.replace("http://", "https://")]


def daily(pages=3):
    log("=== 每日增量开始 ===")
    ids, urls = db_get_ids()
    max_id = max(ids) if ids else 0
    # 排除测试数据 id
    max_id = max(i for i in ids if i < 1000000) if any(i < 1000000 for i in ids) else 0
    log("库内 %d 条，最大 id=%d" % (len(ids), max_id))

    candidates = []
    for page in range(1, pages + 1):
        data = urllib.parse.urlencode({
            "codeId": "", "channelId": CHANNEL, "page": page, "size": 20,
        }).encode()
        try:
            j = json.loads(fetch_tax(TAX_API, data))
        except Exception as e:
            log("列表第 %d 页失败：%s" % (page, e))
            continue
        rows = j.get("results", {}).get("data", {}).get("results") or []
        log("列表第 %d 页 %d 条" % (page, len(rows)))
        if not rows:
            break
        import html
        for v in rows:
            url = v.get("url", "").strip()
            title = html.unescape(re.sub(r"<[^>]+>", "", v.get("titleHtml", ""))).strip()
            if norm_url(url) in urls or title in []:
                continue
            candidates.append((title, url))
        time.sleep(0.6)

    seen, patch = set(), []
    for title, url in candidates:
        if url in seen:
            continue
        seen.add(url)
        try:
            row = parse_detail(url)
        except Exception as e:
            log("抓取失败 %s：%s" % (title[:30], e))
            continue
        if not row:
            continue
        patch.append(row)
        log("[新] %s | %s" % (row[5], title[:40]))
        time.sleep(0.6)

    if not patch:
        log("=== 无新增政策 ===")
        return

    to_write = []
    for i, r in enumerate(patch):
        to_write.append({
            "id": max_id + 1 + i,
            "title": r[0], "body": r[1], "summary": r[1][:120],
            "cat": r[2], "source": r[3],
            "aging": r[4], "pub_date": r[5], "doc_no": r[6], "tax": r[7], "url": r[8],
        })
    n = db_upsert(to_write)
    # 更新 meta 版本，前端据此提示有新数据
    try:
        ver = time.strftime("%Y%m%d%H%M%S")
        body = json.dumps([
            {"key": "version", "value": "1.0." + ver},
            {"key": "total", "value": str(len(ids) + n)},
            {"key": "dataDate", "value": db_newest_date()},
        ], ensure_ascii=False).encode("utf-8")
        meta_api = API.replace("/laws", "/meta")
        req(meta_api, data=body, headers={
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        })
        log("meta 版本已更新：1.0.%s" % ver)
    except Exception as e:
        log("meta 更新跳过：%s" % e)
    log("=== 每日增量完成：新增 %d 条，当前共 %d 条 ===" % (n, len(ids) + n))


def meta_get(key, default=""):
    """读 meta 表的单个键。"""
    try:
        _, txt = req(META_API + "?select=value&key=eq." + urllib.parse.quote(key))
        rows = json.loads(txt)
        return rows[0]["value"] if rows else default
    except Exception:
        return default


def meta_put(pairs):
    """批量 upsert meta 键值。"""
    body = json.dumps(
        [{"key": k, "value": str(v)} for k, v in pairs], ensure_ascii=False
    ).encode("utf-8")
    st, txt = req(META_API, data=body, headers={
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    })
    if st not in (200, 201, 204):
        raise RuntimeError("meta 写入失败 HTTP %s: %s" % (st, txt[:200]))


def sync_forms(force=False):
    """申报表同步：按 manifest 的 sha256 指纹判断是否需要更新，变了才拉 505KB 正文。

    forms.bin 由轻量版 GitHub Actions 每日并入新法规附件后生成，托管在 jsDelivr。
    这里把它镜像进云数据库 forms 表，前端从库里读，摆脱慢速且不稳定的 CDN 直连。
    """
    log("=== 申报表同步开始 ===")
    # 1) 读云端 manifest（仅约 4KB，很快），取申报表指纹
    _, txt = req(CDN + "data/manifest.json?t=%d" % int(time.time()))
    mf = json.loads(txt)
    finfo = mf.get("forms") or {}
    sha = finfo.get("sha256") or ""
    cnt = finfo.get("count") or 0
    if not sha or not cnt:
        raise RuntimeError("manifest 缺少 forms 指纹字段")
    log("云端申报表 %s 张，sha256=%s" % (cnt, sha[:16]))

    # 2) 指纹未变则跳过，绝大多数日子零下载
    old_sha = meta_get("forms_sha256")
    if old_sha == sha and not force:
        log("=== 申报表无变化，跳过（指纹一致）===")
        return 0

    # 3) 拉 forms.bin（带重试；jsDelivr 对大文件偶发慢/截断）
    last = None
    raw = None
    for attempt in range(4):
        try:
            st, raw = req(CDN + "data/forms.bin?t=%d" % int(time.time()) + "&a=%d" % attempt,
                          timeout=120, retry=0, raw=True)
            if st != 200 or not raw:
                raise RuntimeError("HTTP %s" % st)
            break
        except Exception as e:
            last = e
            log("forms.bin 拉取失败(第%d次)：%s" % (attempt + 1, e))
            raw = None
            time.sleep(2 * (attempt + 1))
    if raw is None:
        raise RuntimeError("forms.bin 拉取失败：%s" % last)

    # 4) 校验 sha256，防止把截断/陈旧的文件写进库
    import hashlib
    got = hashlib.sha256(raw).hexdigest()
    if got != sha:
        raise RuntimeError("forms.bin 校验不一致：期望 %s，实际 %s" % (sha[:16], got[:16]))
    log("forms.bin %d 字节，sha256 校验通过" % len(raw))

    # 5) 解压解析，映射到具名字段
    rows = json.loads(gzip.decompress(raw).decode("utf-8"))
    if len(rows) != cnt:
        log("警告：解析 %d 张，manifest 标称 %d 张" % (len(rows), cnt))
    def clean_ctrl(s):
        """去掉 0x00-0x1F 控制字符（保留换行/回车/制表）。

        部分填报说明抓取时混进了 .doc 二进制头（含大量 NUL），
        PostgreSQL 会报 22P05 unsupported Unicode escape sequence。
        """
        s = s if isinstance(s, str) else ("" if s is None else str(s))
        return "".join(ch for ch in s if ord(ch) >= 32 or ch in "\n\r\t")

    to_write = []
    for r in rows:
        d = {}
        for i, col in enumerate(FORM_COLS):
            d[col] = clean_ctrl(r[i] if i < len(r) else "")
        try:
            d["id"] = int(d["id"])
        except (ValueError, TypeError):
            continue
        to_write.append(d)

    # 6) 批量 upsert（每批 8 条，避免单条 61KB 表样 HTML 撑大载荷）
    ok = 0
    B = 8
    for i in range(0, len(to_write), B):
        batch = to_write[i:i + B]
        body = json.dumps(batch, ensure_ascii=False).encode("utf-8")
        st, tb = req(FORMS_API, data=body, headers={
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        })
        if st not in (200, 201, 204):
            raise RuntimeError("forms 写入失败 HTTP %s: %s" % (st, tb[:200]))
        ok += len(batch)
        log("forms 已写入 %d/%d" % (ok, len(to_write)))

    # 7) 更新指纹与张数，供前端显示与下次比对
    meta_put([
        ("forms_sha256", sha),
        ("forms_count", str(ok)),
        ("forms_date", time.strftime("%Y-%m-%d")),
    ])
    log("=== 申报表同步完成：%d 张，指纹已更新 ===" % ok)
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true", help="全量初始化法规")
    ap.add_argument("--daily", action="store_true", help="每日增量法规")
    ap.add_argument("--forms", action="store_true", help="同步申报表")
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not (args.init or args.daily or args.forms):
        ap.error("需指定 --init、--daily 或 --forms")
    try:
        if args.init:
            init_from_cdn()
        if args.daily:
            daily(args.pages)
        if args.forms:
            sync_forms(force=args.init)
        return 0
    except Exception as e:
        log("失败：%s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
