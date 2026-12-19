# taxlaw-lite-data

税收法规库·轻量版的**云端数据仓库**。每天自动抓取国家税务总局最新政策，重建索引层与全文层并推回本仓库；页面通过 jsDelivr 读取这里的数据。

本仓库**只存数据与构建脚本**，不含网页外壳。网页本体仍在本站托管。

## 目录

| 路径 | 说明 |
|---|---|
| `data/manifest.json` | 版本清单：版本号、数据截至、总数、索引/分片/申报表的文件与校验值、更新记录 |
| `data/index-<版本>.bin` | 索引层（gzip JSON）：标题、文号、类别、日期、税号、120 字摘要，页面首屏用它 |
| `data/full-<版本>-01..12.bin` | 全文层（gzip JSON 数组）：按索引顺序对应的正文 |
| `data/forms.bin` | 申报表 139 张（由本机脚本维护，云端任务不改动） |
| `tools/fetch_new_laws.py` | 抓取增量政策，输出补丁 JSON |
| `tools/update_lite.py` | 按补丁重建索引层与全文层，写版本号与更新记录 |
| `tools/cloud_update.py` | 编排：抓取 → 校验 → 重建 → 写 `state/last_run.json` |
| `tools/dispatch_if_stale.sh` | 外部兜底触发：先比新鲜度，落后才调 `workflow_dispatch` |
| `.github/workflows/update.yml` | 每日更新的主流程 |
| `state/last_run.json` | 最近一次运行结果 |

> 数据文件名**带版本号**（如 `index-1.2.3-lite.bin`），这样 CDN 不会把新旧版本混在一起；`manifest.json` 路径固定，靠主动刷新缓存。

## 运行约定

- `cloud_update.py` 退出码：`0` 无新增、`3` 有新增并已重建、`1` 失败。工作流只有拿到 `3` 才提交。
- **幂等**：没有新法规时不产生任何提交。重复触发（外部定时器与 GitHub 自带 schedule 同时命中）是安全的。
- 提交采用「单提交历史」：每次 `--orphan` 后强推，仓库体积恒定在 ~14MB，不会随更新天数膨胀。
- 版本号形如 `1.2.3-lite`，每次有新数据自动 +1；页面据此判断要不要重新下载。
- 清单里的 `shell` 字段（界面版本）**不参与云端判断**，页面判断界面版本只认本站的 `data/manifest.json`，不要在这里手动改。

## 定时触发（重要：不要依赖准点）

**结论先说**：schedule 只保证「每天试一次」，**不保证几点**。实测 GitHub 对某些仓库的排程会晚几分钟到几小时，甚至完全不投递。

所以下游判断「今天有没有更新」时，**请看数据内容**（`manifest.json` 的 `total` / `dataDate`），不要看「几点跑的」，也不要写「08:10 必须已更新」这种假设。

当前触发渠道：

| 渠道 | 时间 | 说明 |
|---|---|---|
| cron-job.org（外部定时器） | 每天 08:15 北京时间 | 调 `workflow_dispatch`，**不依赖 GitHub 排程** |
| GitHub 自带 `schedule` | 每天 08:23 北京时间 | 2026-12-10 实测对该仓库不投递，保留等其恢复，作为双保险 |

两个渠道同时命中不会出问题，原因见上面的「幂等」。

### 想做到「落后才触发」

cron-job.org 只能无条件发请求，不能先判断。要真正的条件触发，用下面任一方式跑 `tools/dispatch_if_stale.sh`：

```bash
export GH_PAT=github_pat_xxx   # fine-grained，仅本仓库，Actions: Read and write
./tools/dispatch_if_stale.sh        # 云端落后才 dispatch；已最新则直接退出
./tools/dispatch_if_stale.sh --force # 不看新鲜度，直接触发
```

可以挂在常开设备的 crontab、Cloudflare Workers Cron、或本机计划任务上。脚本会先 GET 云端与站点的 `manifest.json` 比对 `total` / `dataDate`，避免重复跑。

## 手动触发

仓库 → Actions → 轻量版数据云端更新 → Run workflow。

- 抓取页数默认 3，一般够用
- 勾选 `dry_run` 只做抓取和校验，不写入数据

## 人工改动的注意事项

推送步骤会 `git checkout --orphan` + 强推重写历史，目的是让仓库体积恒定。这带来两个后果：

1. **文件内容不会丢**：机器人的提交基于运行时的工作区，你推上去的配置（cron、脚本、README）都会被带上。
2. **提交历史会被压平**：跑完之后本地 `git fetch` 会看到 forced update，需要 `git reset --hard origin/main` 才能继续推送。

为降低误覆盖风险，工作流里加了两道保护：

- 推送前 `git fetch` 比对远端 `main`，若在本次运行期间被别人改动过，**放弃本次推送并报错**（下次定时任务会带上最新提交重来）；
- 推送改用 `--force-with-lease=<sha>`，服务端若发现远端已变化会直接拒绝。

结论：**改配置请在这个仓库正常提交即可**，不需要另开分支；但不要指望提交历史长期保留。

## 数据来源

国家税务总局政策法规库（`fgk.chinatax.gov.cn`），公开数据。
