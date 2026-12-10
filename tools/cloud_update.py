#!/usr/bin/env python3
"""云端（GitHub Actions）更新编排：抓取 -> 校验 -> 重建轻量版数据。

只动 data/ 目录，不碰前端。退出码约定：
  0 无新增（数据未改动，不需要提交）
  3 有新增并已重建（工作流据此提交）
  1 失败（抓取/校验/重建任一步出错）

用法：
  python3 tools/cloud_update.py --pages 3
  python3 tools/cloud_update.py --patch-file state/test.json --dry-run
"""

import argparse
import datetime
import gzip
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
DATA = os.path.join(ROOT, "data")
MANIFEST = os.path.join(DATA, "manifest.json")
FETCH = os.path.join(BASE, "fetch_new_laws.py")
UPDATE = os.path.join(BASE, "update_lite.py")
PATCH = os.path.join(ROOT, "state", "patch.json")
RESULT = os.path.join(ROOT, "state", "last_run.json")
MAX_NEW = 100          # 单次新增上限，超出视为抓取异常

OUT = []


def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    OUT.append(line)


def today_cn():
    """北京时间的日期串（跑在 UTC runner 上，不能用 localtime）。

    系统时钟异常时返回空串，由调用方退回数据日期，避免把错误日期写进记录。
    """
    try:
        from zoneinfo import ZoneInfo
        s = datetime.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    except Exception:
        s = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime("%Y-%m-%d")
    try:
        d = datetime.datetime.strptime(s, "%Y-%m-%d")
    except Exception:
        return ""
    return s if 2020 <= d.year <= 2100 else ""


def load_rows():
    mf = json.load(open(MANIFEST, encoding="utf-8"))
    idx = json.loads(gzip.decompress(open(os.path.join(ROOT, mf["index"]["file"]), "rb").read()).decode("utf-8"))
    return idx, mf


def validate(patch, known_ids):
    errors = []
    if not isinstance(patch, list):
        return ["补丁文件不是 JSON 数组"]
    seen = set()
    for i, r in enumerate(patch):
        tag = "第 %d 条" % (i + 1)
        if not isinstance(r, list) or len(r) != 10:
            errors.append("%s 字段数不是 10" % tag)
            continue
        if not isinstance(r[0], int) or r[0] <= 0:
            errors.append("%s id 非正整数" % tag)
        if r[0] in seen:
            errors.append("%s id %s 重复" % (tag, r[0]))
        seen.add(r[0])
        if r[0] in known_ids:
            errors.append("%s id %s 与库内冲突" % (tag, r[0]))
        if not str(r[1] or "").strip():
            errors.append("%s 标题为空" % tag)
        if len(str(r[2] or "").strip()) < 50:
            errors.append("%s 正文过短（%d 字）" % (tag, len(str(r[2] or "").strip())))
        if not str(r[6] or "").startswith(("19", "20")):
            errors.append("%s 日期异常：%s" % (tag, r[6]))
        if not str(r[9] or "").startswith("http"):
            errors.append("%s 原文链接缺失" % tag)
    return errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--since", default="")
    ap.add_argument("--patch-file", help="跳过抓取，直接用指定补丁（测试用）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    os.makedirs(os.path.join(ROOT, "state"), exist_ok=True)
    result = {"time": "", "success": False, "changed": False,
              "added": 0, "message": "", "errors": []}
    code = 1

    try:
        idx, mf_before = load_rows()
        known = set(r[0] for r in idx)
        result["time"] = today_cn() or mf_before.get("dataDate", "")
        result["before"] = len(idx)
        result["version_before"] = mf_before["version"]
        log("库内 %d 篇，版本 %s，数据截至 %s" % (len(idx), mf_before["version"], mf_before["dataDate"]))

        patch_path = args.patch_file or PATCH
        if args.patch_file:
            log("使用指定补丁：%s" % patch_path)
        else:
            cmd = [sys.executable, FETCH, "--pages", str(args.pages), "--out", patch_path]
            if args.since:
                cmd += ["--since", args.since]
            log("开始抓取：%s" % " ".join(cmd))
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, timeout=1500)
            log((proc.stdout or "").strip()[-3000:] or "抓取无输出")
            if proc.returncode != 0:
                raise RuntimeError("抓取脚本退出码 %d" % proc.returncode)

        if not os.path.exists(patch_path):
            raise RuntimeError("补丁文件未生成：%s" % patch_path)
        patch = json.load(open(patch_path, encoding="utf-8"))
        result["added"] = len(patch)
        log("候选新政策 %d 条" % len(patch))

        if not patch:
            result["success"] = True
            result["message"] = "无新增政策，数据未改动"
            code = 0
            log(result["message"])
            return code

        if len(patch) > MAX_NEW:
            raise RuntimeError("新增 %d 条超过上限 %d，疑似抓取异常，已中止" % (len(patch), MAX_NEW))

        errors = validate(patch, known)
        if errors:
            result["errors"] = errors
            raise RuntimeError("校验未通过：" + "; ".join(errors[:5]))
        log("校验通过")

        if args.dry_run:
            result["success"] = True
            result["message"] = "试运行：%d 条通过校验，未写入" % len(patch)
            code = 0
            log(result["message"])
            return code

        note = "云端自动更新 %s：新增 %d 条" % (today_cn() or mf_before["dataDate"], len(patch))
        att_path = PATCH.replace(".json", "_att.json")
        cmd2 = [sys.executable, UPDATE, "--patch", patch_path, "--note", note]
        if os.path.exists(att_path):
            cmd2 += ["--att", att_path]
        proc = subprocess.run(cmd2,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=900)
        log((proc.stdout or "").strip()[-1500:])
        if proc.returncode != 0:
            raise RuntimeError("重建失败，退出码 %d" % proc.returncode)

        # 附件里的 Excel 表样自动并入申报表库（缺解析库时跳过，不影响主流程）
        merger = os.path.join(BASE, "merge_forms.py")
        if os.path.exists(merger):
            proc2 = subprocess.run([sys.executable, merger],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, timeout=600)
            tail = (proc2.stdout or "").strip().splitlines()[-3:]
            log("并入申报表：" + " / ".join(tail))
            if proc2.returncode != 0:
                log("并入申报表失败（忽略，不影响法规更新）")

        idx2, mf_after = load_rows()
        if len(idx2) != len(idx) + len(patch):
            raise RuntimeError("条数异常：预期 %d，实际 %d" % (len(idx) + len(patch), len(idx2)))
        result.update({"success": True, "changed": True, "total": len(idx2),
                       "version_after": mf_after["version"], "dataDate": mf_after["dataDate"],
                       "message": "新增 %d 条，已重建至 %d 篇（%s）"
                                  % (len(patch), len(idx2), mf_after["version"])})
        code = 3
        log(result["message"])

    except Exception as e:
        result["message"] = str(e)
        result["success"] = False
        code = 1
        log("失败：%s" % e)
    finally:
        with open(RESULT, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print("RESULT_JSON=" + json.dumps(result, ensure_ascii=False), flush=True)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            try:
                with open(summary, "a", encoding="utf-8") as f:
                    f.write("### 轻量版云端更新\n\n")
                    f.write("- 结果：%s\n- 说明：%s\n" % ("成功" if result["success"] else "失败", result["message"]))
                    f.write("- 变更：%s\n" % ("是" if result["changed"] else "否"))
                    if result.get("total"):
                        f.write("- 版本：%s → %s（%d 篇）\n"
                                % (result.get("version_before", ""), result.get("version_after", ""), result["total"]))
                    if result["errors"]:
                        f.write("\n```\n" + "\n".join(result["errors"][:10]) + "\n```\n")
            except Exception:
                pass

    return code


if __name__ == "__main__":
    sys.exit(main())
