# taxlaw-lite-data

税收法规库·轻量版的**云端数据仓库**。每天由 GitHub Actions 自动抓取国家税务总局最新政策，重建索引层与全文层并推回本仓库；页面通过 jsDelivr 读取这里的数据。

本仓库**只存数据与构建脚本**，不含网页外壳。网页本体仍在本站托管。

## 目录

| 路径 | 说明 |
|---|---|
| `data/manifest.json` | 版本清单：版本号、数据截至、总数、索引/分片/申报表的文件与校验值、更新记录 |
| `data/index.bin` | 索引层（gzip JSON）：标题、文号、类别、日期、税号、120 字摘要，页面首屏用它 |
| `data/full-01..12.bin` | 全文层（gzip JSON 数组）：按索引顺序对应的正文 |
| `data/forms.bin` | 申报表 139 张（由本机脚本维护，云端任务不改动） |
| `tools/fetch_new_laws.py` | 抓取增量政策，输出补丁 JSON |
| `tools/update_lite.py` | 按补丁重建索引层与全文层，写版本号与更新记录 |
| `tools/cloud_update.py` | 编排：抓取 → 校验 → 重建 → 写 `state/last_run.json` |
| `.github/workflows/update.yml` | 每天 08:10（北京时间）自动跑；也可手动触发 |
| `state/last_run.json` | 最近一次运行结果 |

## 运行约定

- `cloud_update.py` 退出码：`0` 无新增、`3` 有新增并已重建、`1` 失败。工作流只有拿到 `3` 才提交。
- 提交采用「单提交历史」：每次 `--orphan` 后强推，仓库体积恒定在 ~14MB，不会随更新天数膨胀。
- 版本号形如 `1.2.3-lite`，每次有新数据自动 +1；页面据此判断要不要重新下载。
- 清单里的 `shell` 字段（界面版本）**不参与云端判断**，页面判断界面版本只认本站的 `data/manifest.json`，不要在这里手动改。

## 手动触发

仓库 → Actions → 轻量版数据云端更新 → Run workflow。

- 抓取页数默认 3，一般够用
- 勾选 `dry_run` 只做抓取和校验，不写入数据

## 数据来源

国家税务总局政策法规库（`fgk.chinatax.gov.cn`），公开数据。
