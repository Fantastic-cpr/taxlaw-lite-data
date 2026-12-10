#!/usr/bin/env bash
# 云端更新兜底触发：先判断云端数据是否落后，落后才触发 GitHub Actions。
#
# 背景：2026-12-10 实测 GitHub 的 schedule 触发器对本仓库不投递事件
#   （连只跑 echo 的 */5 工作流也 0 次运行）。
#   在 GitHub 侧恢复之前，用外部定时器/常开设备每天跑一次本脚本兜底。
#
# 用法：
#   export GH_PAT=github_pat_xxx        # fine-grained PAT，仅本仓库，Actions: Read and write
#   ./tools/dispatch_if_stale.sh        # 落后才触发；已最新则什么都不做
#   ./tools/dispatch_if_stale.sh --force  # 不看新鲜度，直接触发
#
# 幂等性：即使重复触发也无害 —— cloud_update.py 无新增时返回 0，不会产生提交。
#
# 建议频率：每天一次（北京 08:15 左右），比 GitHub 的 08:23 早一点，谁先到算谁。

set -euo pipefail

REPO="${REPO:-Fantastic-cpr/taxlaw-lite-data}"
WORKFLOW="${WORKFLOW:-update.yml}"
SITE="${SITE:-https://tax-law-lite.app.workbuddy.host/}"
# 站点必须带 sharecode，否则返回 403「链接不完整」
SHARECODE="${SHARECODE:-KSFEA55MC7}"
CLOUD_MANIFEST="https://cdn.jsdelivr.net/gh/${REPO}@main/data/manifest.json"
SITE_MANIFEST="${SITE}data/manifest.json?sharecode=${SHARECODE}"

log() { printf '%s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%SZ')" "$*"; }

# 读 manifest 的 total / dataDate（不依赖 jq）
read_field() {
  python3 - "$1" "$2" <<'PY'
import json, sys, urllib.request
url, key = sys.argv[1], sys.argv[2]
try:
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=25) as r:
        m = json.load(r)
    print(m.get(key, ""))
except Exception as e:
    print("", end="")
PY
}

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

if [ "$FORCE" = "0" ]; then
  ct=$(read_field "$CLOUD_MANIFEST" total); cd_=$(read_field "$CLOUD_MANIFEST" dataDate)
  st=$(read_field "$SITE_MANIFEST" total);  sd=$(read_field "$SITE_MANIFEST" dataDate)
  log "云端 total=${ct:-?} date=${cd_:-?} | 站点 total=${st:-?} date=${sd:-?}"

  if [ -n "$ct" ] && [ -n "$st" ]; then
    if [ "$ct" -gt "$st" ]; then
      log "云端比站点多，无需触发（站点可能还没拉取）"; exit 0
    fi
    if [ "$ct" -eq "$st" ] && [ "$cd_" \> "$sd" ]; then
      log "云端与站点条数相同但日期更新，无需触发"; exit 0
    fi
    if [ "$ct" -eq "$st" ] && [ "$cd_" = "$sd" ]; then
      log "云端已是最新，跳过触发"; exit 0
    fi
  else
    log "读数失败，退回无条件触发"
  fi
fi

if [ -z "${GH_PAT:-}" ]; then
  log "缺少 GH_PAT 环境变量，无法触发；请先创建 fine-grained token（本仓库 + Actions: Read and write）"
  exit 2
fi

code=$(curl -sS -o /tmp/_dispatch.out -w '%{http_code}' -X POST \
  -H "Authorization: Bearer ${GH_PAT}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches" \
  -d '{"ref":"main","inputs":{"pages":"3","dry_run":"false"}}')

case "$code" in
  204) log "已触发 ${WORKFLOW}（HTTP 204）";;
  401|403) log "触发失败 HTTP ${code}：令牌无效或权限不足（需 Actions: write）"; cat /tmp/_dispatch.out; exit 3;;
  404) log "触发失败 HTTP 404：确认仓库名/工作流文件名/分支是否正确"; cat /tmp/_dispatch.out; exit 4;;
  422) log "触发失败 HTTP 422：参数不被接受（检查 inputs 定义）"; cat /tmp/_dispatch.out; exit 5;;
  *)   log "触发返回 HTTP ${code}"; cat /tmp/_dispatch.out; exit 6;;
esac
