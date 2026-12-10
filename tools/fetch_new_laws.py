#!/usr/bin/env python3
"""从国家税务总局政策法规库抓取增量新政策，输出补丁 JSON。

工作流程：
1. 读取库内全量数据（全量版 data/*.gz），收集已有 URL 与标题
2. 调法规库列表接口，翻页取最近 N 条政策
3. 只处理库里没有的条目，抓详情页提取标题/正文/类别/日期/文号/税种
4. 输出 patch_new.json，供 tools/update_data.py 与 tools/update_lite.py 使用

用法：
  python3 fetch_new_laws.py --pages 3
  python3 fetch_new_laws.py --since 2026-11-20
"""

import argparse
import datetime
import gzip
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BASE, ".."))
SRC = os.path.join(ROOT, "data")
API = "https://www.chinatax.gov.cn/getFileListByCodeId"
CHANNEL = "29a88b67e4b149cfa9fac7919dfb08a5"

# 公文落款日期，形如「2026年11月19日」（允许中间有空格）
DOC_DATE_RE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
# 正文尾部的页面残留行，参与日期判定会误伤
# 正文页里的附件下载链接（表样 .xls/.doc、政策原文 .pdf 等）
ATT_RE = re.compile(r'href="([^"]*?/files/[^"]+?\.(xls|xlsx|doc|docx|pdf|wps|et|zip|rar))"', re.I)


def attachments(h, base_url):
    """从正文页提取附件列表：[[文件名, 绝对地址, 扩展名], ...]，去重保序。"""
    out, seen = [], set()
    for raw, ext in ATT_RE.findall(h):
        url = urllib.parse.urljoin(base_url, raw.strip())
        if url in seen:
            continue
        seen.add(url)
        name = urllib.parse.unquote(url.rsplit("/", 1)[-1]).strip()
        if not name:
            name = "附件." + ext.lower()
        out.append([name, url.replace("http://", "https://"), ext.lower()])
    return out


JUNK_LINE_RE = re.compile(r"^(【[^】]{1,8}】|--?>|→|扫一扫.*|分享到.*|关闭窗口.*|打印本页.*)$")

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
    ("土地增值税", ["土地增值税"]), ("关税与进出口税收", ["出口退税", "关税", "进口"]),
    ("税收征管与救济", ["征管", "申报", "行政复议", "税务检查", "处罚", "登记"]),
    ("国际税收", ["跨境", "非居民", "国际税收"]),
]


def norm_url(u):
    u = (u or "").strip().replace("https://", "http://").strip("/")
    return u.replace("http://www.chinatax.gov.cn/zcfgk/", "http://fgk.chinatax.gov.cn/zcfgk/")


def data_shards():
    """库内所有法规数据分片。

    兼容两种命名：老的 index.bin / full-01.bin，新的 index-<版本>.bin / full-<版本>-01.bin。
    （2026-12-10 起改用带版本号的文件名，只为避开 CDN 缓存；这里必须两种都认，
      否则算不出最大 id，新条目会从 1 开始编号并与库内冲突。）
    """
    out = []
    try:
        names = sorted(os.listdir(SRC))
    except FileNotFoundError:
        return out
    for f in names:
        if not f.endswith(".bin") or f == "forms.bin":
            continue          # forms.bin 是申报表，不是法规
        if f.startswith("index") or f.startswith("full-"):
            out.append(os.path.join(SRC, f))
    return out


def existing():
    urls, titles = set(), set()
    files = data_shards()
    if not files:
        # 兜底：极早期的全量版目录用 *.gz
        files = [os.path.join(SRC, f) for f in os.listdir(SRC) if f.endswith(".gz")]
    for p in files:
        try:
            raw = open(p, "rb").read()
            rows = json.loads(gzip.decompress(raw).decode("utf-8"))
        except Exception:
            continue
        for r in rows:
            if r[9]:
                urls.add(norm_url(r[9]))
            titles.add(r[1].strip())
    return urls, titles


def fetch(url, data=None, retry=2):
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, data=data, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                "Referer": "https://fgk.chinatax.gov.cn/zcfgk/c100006/listflfg.html",
                "Content-Type": "application/x-www-form-urlencoded",
            })
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception:
            if i == retry:
                raise
            time.sleep(1.5 * (i + 1))


def clean(htmltext):
    s = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", "", htmltext)
    s = re.sub(r"<br\s*/?>|</p>|</div>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def guess_tax(title, body):
    text = title + body[:1500]
    found = []
    for tax, kws in TAX_RULES:
        if any(k in text for k in kws):
            found.append(tax)
    return ",".join(found[:3]) if found else "其他税费"


def doc_date(body, fallback=""):
    """取正文末尾的成文日期（即文件本身的发文日期）。

    政府公文一般在正文最后一行落款处写「2026年11月19日」，而页面 meta 里的
    PubDate 是「这条内容被发布到网站上的时间」，两者常差几天到几周。
    列表展示应以文件本身的日期为准，取不到才退回 PubDate。

    判定顺序（越靠前越可靠）：
    1. 末尾若干行里「整行只有一个日期」的最后一个 —— 公文落款的标准写法；
    2. 否则退一步，取末尾里出现的最后一个日期；
    3. 都不行就用 fallback（PubDate）。

    两个坑：
    - 正文尾部常混着「【打印】【下载】-->」这类页面残留，先剔除；
    - 末句可能是「本规则自2027年1月1日起施行」且独立成行，
      所以**遇到未来日期就跳过，继续往前找**，落款不会比今天还晚。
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

    tail = "\n".join(lines[-14:])
    for groups in reversed(DOC_DATE_RE.findall(tail[-400:])):
        got = _iso(groups)
        if got:
            return got
    return fallback


def _iso(groups):
    """把 (年,月,日) 转成 YYYY-MM-DD；不合理或明显是未来的日期返回 None。"""
    try:
        y, m, d = (int(x) for x in groups)
        day = datetime.date(y, m, d)
    except Exception:
        return None
    if day > datetime.date.today() + datetime.timedelta(days=7):
        return None          # 未来的日期多半是施行日期，不是落款
    if day.year < 1949:
        return None
    return "%04d-%02d-%02d" % (y, m, d)


def parse_detail(url):
    url = url.replace("http://www.chinatax.gov.cn/zcfgk/", "https://fgk.chinatax.gov.cn/zcfgk/")
    h = fetch(url)
    meta = dict(re.findall(r'<meta name="(\w+)" content="([^"]*)"', h))
    title = meta.get("ArticleTitle", "")
    pub = meta.get("PubDate", "")[:10]
    col = meta.get("ColumnName", "")
    m = re.search(r'class="arc_cont"[^>]*>([\s\S]*?)</div>\s*</div>', h)
    if not m:
        m = re.search(r'class="arc_cont"[^>]*>([\s\S]*?)</div>', h)
    body = clean(m.group(1)) if m else ""
    docno = ""
    m2 = re.search(r'class="arctips"[\s\S]*?<h5[^>]*>([^<]+)</h5>', h)
    if m2:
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
    atts = attachments(h, url)
    row = [0, title.strip(), body, cat, "法规库", aging, pub, docno,
           guess_tax(title, body), url.replace("http://", "https://")]
    return row, atts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--since", default="")
    ap.add_argument("--start-id", type=int, default=0, help="起始 id；不传则自动取库内最大 id+1")
    ap.add_argument("--out", default=os.path.join(ROOT, "state", "patch.json"))
    args = ap.parse_args()

    old_urls, old_titles = existing()
    id_files = data_shards()
    if not id_files:
        id_files = [os.path.join(SRC, f) for f in os.listdir(SRC) if f.endswith(".gz")]
    max_id = 0
    for p in id_files:
        try:
            rows = json.loads(gzip.decompress(open(p, "rb").read()).decode("utf-8"))
            for r in rows:
                if r[0] > max_id:
                    max_id = r[0]
        except Exception:
            pass
    next_id = args.start_id or max_id + 1
    print("库内已有 %d 条 URL / %d 个标题，最大 id=%d，新条目从 %d 起"
          % (len(old_urls), len(old_titles), max_id, next_id))
    candidates = []
    for page in range(1, args.pages + 1):
        data = urllib.parse.urlencode({"codeId": "", "channelId": CHANNEL,
                                       "page": page, "size": 20}).encode()
        try:
            j = json.loads(fetch(API, data))
        except Exception as e:
            print("列表第 %d 页失败: %s" % (page, e))
            continue
        rows = j.get("results", {}).get("data", {}).get("results") or []
        print("列表第 %d 页 %d 条" % (page, len(rows)))
        if not rows:
            break
        for v in rows:
            url = v.get("url", "").strip()
            title = html.unescape(re.sub(r"<[^>]+>", "", v.get("titleHtml", ""))).strip()
            if norm_url(url) in old_urls or title in old_titles:
                continue
            candidates.append((title, url))
        time.sleep(0.6)

    seen, patch, att_map = set(), [], {}
    for i, (title, url) in enumerate(candidates):
        if url in seen:
            continue
        seen.add(url)
        try:
            row, atts = parse_detail(url)
        except Exception as e:
            print("  抓取失败 %s: %s" % (title[:30], e))
            continue
        if not row:
            print("  解析为空 %s" % title[:30])
            continue
        if args.since and row[6] and row[6] < args.since:
            continue
        row[0] = next_id + len(patch)
        patch.append(row)
        if atts:
            att_map[str(row[0])] = atts
        print("  [id=%d] %s | %s | %s" % (row[0], row[6], row[5], row[1][:48]))
        time.sleep(0.6)

    json.dump(patch, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    att_out = args.out.replace(".json", "_att.json")
    json.dump(att_map, open(att_out, "w", encoding="utf-8"), ensure_ascii=False)
    print("\n输出 %d 条 -> %s" % (len(patch), args.out))
    print("附件清单 %d 条 -> %s" % (len(att_map), att_out))


if __name__ == "__main__":
    main()
