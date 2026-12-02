# 两项目旧赛季历史数据续迁

2026 年 12 月 2 日，在已经登记的 46 个中心版本上补齐来源和赛季能单独核实的历史数据。足球与篮球按各赛事的官方赛季划界。本季采集、生产账本、封存原件和原有项目权限继续由原项目维护。研究使用普通 PostgreSQL 读口，对每次读取核对固定清单、收件、字节数和 SHA-256。[上一轮基数与保留范围](../shared-history-20261202/season-retention.md) · [两项目历史读口](../../design/shared-history/reading.md)

## 足球比赛本身和原收件

- **批次 47** 为葡超 90、苏超 61、比甲 82、土超 96、挪超 83 场加入了 FotMob 原始比赛明细及其原始收件，合计 412 场。跨年联赛为 2024/25，挪超为 2024。只按两季正式开发赛历中的 ID 选取源库收件，再核主客、开球和终场比分。十份原始赛历共有 2,897 个不同 ID，其中 2,821 个通过原有赛程解析。其余 76 个在源库没有对应的比赛明细收件。更早的五个先行季保留空明细索引，对应赛季赛历原件仍可读。412 份正文、412 份原收件和 10 份索引均由普通读口逐字节验回，合计 107,185,609 字节。[各季覆盖](five-league-fotmob-coverage.json) · [普通读回](five-league-fotmob-readback.json) · [与另一项目对账](peer-fotmob-overlap.json)
- **批次 48** 将 2025/26 赛季的 863 个源端比赛 ID 对到中心已有的官方赛历及 xG 汇总。英超 192、英冠 223、法甲 51、德甲 126、意甲 145、西甲 126。荷甲在这 863 个里为零。此次只发布七份索引，普通读口逐场重建了 861 场完赛和 2 场中止。两场中止的最终比分字段为空，重赛各有独立 ID。含联系信息的详情原件留在源端，本次没有读取、转发或删除它们。旧缓存没有原始 HTTP 收件时刻，字段保留为空。[逐场复核](seven-league-fotmob-readback.json) · [中心重合检查](seven-league-fotmob-dedup.json)
- **批次 52** 包含国家队赛果 47,063 场，日期从 1872 年至 2024 年 3 月 20 日，共 153 个有比赛的来源历年、207 个赛事标签。两个原路径指向相同内容，两者共同登记为来源别名。按来源历年保留 CSV 表头和原始行字节。最早的国家队留出边界为 2024 年 3 月 21 日，该日以后的记录保留在原混年文件。首次盘点对混年 CSV 做了全表计数，范围越过留出边界。实际导出工具仅读取边界行的日期前缀，校验获准前缀固定摘要，未发布后段、未作评分。源站的实际原收件时刻未知。[来源范围](international-source-coverage.json) · [普通读回](international-readback.json) · [与另一项目对账](peer-international-overlap.json)

## 通过日常只读入口取数据

以下命令在 Alpha 仓根执行，结果写至标准输出。比赛日前研究使用真实收件时间。项目日后补录的赛果或 xG 作为历史资料单独标记。

```sh
.venv/bin/python -m tools.historical_replay.shared_history_reader read \
    --dataset alpha-fotmob-historical-match-reports --version 20261202-development-seasons-r1 \
    --manifest-sha256 ff8fb2824997fc61b4d05a53c1737d087a1a7c37bb861fb483a22cbc76790daf \
    --path index/por/2024-2025.json

.venv/bin/python -m tools.historical_replay.football_facts read \
    --manifest-sha256 acdb927e112f224bbba5850a31a7354e8ca988c45ae089c1de5d68cea1fa18f2 \
    --league 48 --match 4825251

.venv/bin/python -m tools.historical_replay.shared_history_reader read \
    --dataset alpha-international-football-results-by-year --version 20261202-preholdout-r1 \
    --manifest-sha256 9464315e93340c2a84209efd833b13ed7e6b26e4823c0ff2ef510a91bd7cc687 \
    --path results/2002.csv
```

第一条返回该赛季的比赛 ID、时刻、主客、赛果、双方 xG、可用首发名单，以及可通过相同读口取回的 `body_path`、`receipt_path`。第二条核对所引原件后返回指定英冠比赛，中止记录同时有当时比分和空的最终比分。第三条返回一个历年的国家队 CSV。共享来源通过两个项目各自的读角色读取，Alpha 私有发布使用 Alpha 的正常只读角色。

## 欧冠和欧联

批次 53 按原采集范围发布六份 ESPN 赛季文件。2023/24 欧冠 122 场、欧联 137 场。2024/25 与 2025/26 两项赛事各 144 场。共 835 个不同终场观测，附 1,220 条逐日请求记录。原采集只为 `STATUS_FULL_TIME` 保留逐场比分，另有两场加时和五场点球只留日计数。联赛码 `uefa.champions` 与 `uefa.europa` 使用各自的来源赛季。六份文件全部经普通读口重建。[两杯分季读回](uefa-club-readback.json)

## 篮球分季资料

欧洲篮球联赛与欧洲杯已在批次 18 保存 2018/19 至 2024/25 的 14 个赛季原件，普通读口本次复验了 8,729,359 字节。批次 49 加入 BCL 与 VTB 的旧季档案、来源和索引，21 个成员共 4,805,366 字节。BCL 在两个年份的 BetExplorer 文件只有早先的 HTTP 429 诊断，逐季清单另记原因。批次 50 包含 NCAA 男、女篮 2024/25 的 17 个获准字段及来源登记，5 个成员共 346,710 字节。四处原文件别名共享已登记的内容。[逐季来源、表示与别名](europe-ncaa-season-members.json) · [普通账号逐件读回](europe-ncaa-readback.json)

批次 51 从意大利 LBA 的四次实际收件取出 1974/75 至 2024/25 的赛事目录，共 51 季、82 项。批次 54 从西班牙 ACB 的四次收件核出 1983/84 至 2024/25 连续 42 季的赛季选择目录。同内容只保留一份，各次真实收件继续可追踪。这里按赛季和目录项计数。源端 Kaggle v3 的底表同时含保护季和本季，对其六个 Parquet 表只核 ZIP 成员目录、文件页脚及物理分区索引。[LBA 读回](lba-editions-readback.json) · [ACB 读回](acb-editions-readback.json) · [物理分区实证](domestic-basketball-archive-metadata.json)

批次 55 另含德国 BBL 1966/67 至 2024/25 的 59 个赛季选择项，以及 VTB 2009/10 至 2024/25 的 16 个官方赛季目录项。六个成员均与对应收件和摘要相符。[BBL、VTB 目录读回](bbl-vtb-editions-readback.json)
