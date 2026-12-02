# 两项目旧赛季历史数据续迁

2026 年 12 月 2 日，在已经登记的 46 个中心版本上补齐来源和赛季能单独核实的历史数据。足球与篮球按各赛事的官方赛季划界。本季采集、生产账本、封存原件和原有项目权限继续由原项目维护。研究使用普通 PostgreSQL 读口，对每次读取核对固定清单、收件、字节数和 SHA-256。[上一轮基数与保留范围](../shared-history-20261202/season-retention.md) · [两项目历史读口](../../design/shared-history/reading.md)

截至 16:19 UTC，两方分工涉及本轮新发的 16 个版本（批次 47 至 62），共 1,235 个清单成员，引用正文合计 211,840,303 字节。相同内容可以服务多个收件或多个路径。两个普通角色在同一截止时间核对了各自可见的固定清单。[每批发布者范围、版本、清单摘要及大小](verified-center-versions.json)

## FX-72 换版和现场读回

修正提交 `c046a80985f8a7ef0888aa018dad3dce0e83b76a` 的离线全量在 14:57:31 至 16:00:40 UTC 运行，45,022 项通过、594 项跳过、0 失败、0 错误，退出码 0。原生 PostgreSQL 全量在 15:13:35 至 18:17:54 UTC 运行，45,522 项通过、94 项跳过、0 失败、0 错误，harness 和 pytest 退出码均为 0。运行环境为 Python 3.12.3、pytest 9.1.1、psycopg 3.3.4、PostgreSQL 18.6。两套全量均在同一修正提交上。[离线回执](football-full-offline-c046.json) · [原生回执](football-full-native-c046.json)

通过预检后，现场绑定在 18:20 UTC 切到该提交。18:30:02 至 18:31:04 UTC 的自然扫描正常结束，发现 356 场，匹配和建模均为 0，未产生部分结果。FotMob 先返回 401，程序记录 `http_refused` 暂停，自动恢复为 false。状态读回为暂停、起始 18:31:03 UTC。原来的暂停记录未被覆盖或删除。[现场读回](football-live-readback.json)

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

英超十变体的历史评分另需 Understat 2020/21 至 2025/26 六份逐场原始响应和收件。原研究库在同一只读事务内命中五份 Football-Data 对照原件及五个已知收件摘要，正式 xG 加载器返回六季全缺。原登记显示首季收到 26,719 字节 HTML，解析失败，其余五季当时未请求。中心批次 12 中的三个 2025/26 路径实际是同一份 596,904 字节的解析后 JSON，含 380 场双边 xG，缺原 HTTP 收件时刻。本次核查新增源站请求和模型评分均为零。[源库、固定中心版本与六季逐项结果](epl-historical-xg.json)

## 欧冠和欧联

批次 53 按原采集范围发布六份 ESPN 赛季文件。2023/24 欧冠 122 场、欧联 137 场。2024/25 与 2025/26 两项赛事各 144 场。共 835 个不同终场观测，附 1,220 条逐日请求记录。原采集只为 `STATUS_FULL_TIME` 保留逐场比分，另有两场加时和五场点球只留日计数。联赛码 `uefa.champions` 与 `uefa.europa` 使用各自的来源赛季。六份文件全部经普通读口重建。[两杯分季读回](uefa-club-readback.json)

批次 59 保留同次采集的三份原件，分别为逐日检查点、抓取汇总和比赛加工表。三件共 1,341,458 字节，普通读口完整复原。另附一份来源登记。源文件中的 2026-11-04 04:20:26 UTC 是汇总表生成时刻。每次请求的收件时刻和上游首次发布时间均未知。[原件与来源登记](uefa-club-originals.json)

WP-P5 的日常回测默认从批次 12、17、59 取原始赛果、俱乐部输入、固定的逐日拟合缓存及已发布基准。在空目录复算得到 396 场，其中欧冠 250 场、欧联 146 场。2024/25 计 196 场，2025/26 计 200 场。6,793 字节的结果与原发布逐字节相同。以下命令使用项目的历史回测依赖，只在指定位置生成报告。显式复核源端冻结档案时可传 `--origin ARCHIVE OUTPUT`，原来的两个位置参数仍适用。[空目录重算回执](uefa-center-replay.json)

```sh
.venv/bin/python -m tools.historical_replay.european_cups /tmp/european-cups-recomputed.json
```

以前归为混合资料的 1,281 个路径已按冻结登记重新分组。三份双杯赛原件已归档。六份可核的赛程原件没有额外旧季终场观测。653 个是盘口或价格容器，112 个是市场、新闻或混合研究，25 个属于国际比赛探查或其他来源分工，余下 482 个凭冻结元数据无法证明有可归档的额外旧季赛果。其中 30 份 EFL 订单簿缺来源证据，仍保留在原位。[逐类范围及赛事核对](remaining-football-source-scope.json) · [原有中心批次对照](mixed-source-prior-center.json)

## 篮球分季资料

欧洲篮球联赛与欧洲杯已在批次 18 保存 2018/19 至 2024/25 的 14 个赛季原件，普通读口本次复验了 8,729,359 字节。批次 49 加入 BCL 与 VTB 的旧季档案、来源和索引，21 个成员共 4,805,366 字节。BCL 在两个年份的 BetExplorer 文件只有早先的 HTTP 429 诊断，逐季清单另记原因。批次 50 包含 NCAA 男、女篮 2024/25 的 17 个获准字段及来源登记，5 个成员共 346,710 字节。四处原文件别名共享已登记的内容。[逐季来源、表示与别名](europe-ncaa-season-members.json) · [普通账号逐件读回](europe-ncaa-readback.json)

批次 51 从意大利 LBA 的四次实际收件取出 1974/75 至 2024/25 的赛事目录，共 51 季、82 项。批次 54 从西班牙 ACB 的四次收件核出 1983/84 至 2024/25 连续 42 季的赛季选择目录。同内容只保留一份，各次真实收件继续可追踪。这里按赛季和目录项计数。[LBA 读回](lba-editions-readback.json) · [ACB 读回](acb-editions-readback.json)

批次 55 另含德国 BBL 1966/67 至 2024/25 的 59 个赛季选择项，以及 VTB 2009/10 至 2024/25 的 16 个官方赛季目录项。六个成员均与对应收件和摘要相符。[BBL、VTB 目录读回](bbl-vtb-editions-readback.json)

**批次 60 有逐场赛果。** 原 Kaggle v3 Parquet 将新旧赛季存入同一行组。同一发行的两个封存容器另有 CSV。程序从每行前三列取得赛季，只有确认获准后才读取比赛比分与其余字段。两份容器独立取出的旧季前缀均为 32,168 行、含表头 3,896,825 字节。遇到第 32,169 行时止于赛季字段。普通中心读口从 117 份赛事赛季文件重建了完整前缀，字节一致。来源首次发布和原始收件时刻未知。[混季分区](domestic-basketball-archive-metadata.json) · [读取边界](basketball-games-source-boundary.json) · [边界回归](basketball-prefix-guard.json) · [普通读回](basketball-games-readback.json)

| 赛事 | 首季 | 末季 | 有记录赛季 | 场次 |
| --- | --- | --- | ---: | ---: |
| EuroLeague | 2007/08 | 2024/25 | 18 | 4,530 |
| EuroCup | 2008/09 | 2024/25 | 17 | 3,398 |
| 法国 Pro A | 2007/08 | 2024/25 | 18 | 5,131 |
| 法国 Pro B | 2015/16 | 2024/25 | 10 | 3,094 |
| 德国 BBL | 2007/08 | 2024/25 | 18 | 5,708 |
| 意大利 Serie A | 2007/08 | 2024/25 | 18 | 4,686 |
| 西班牙 ACB | 2007/08 | 2024/25 | 18 | 5,621 |

例如，以下命令取该来源 2008/09 EuroCup 的逐场 CSV。官方篮联与 Kaggle 各自的标识、观测和收件分别保留，跨源合并比赛时需要按赛事、赛季、对阵及日期核对。

```sh
.venv/bin/python -m tools.historical_replay.shared_history_reader read \
    --dataset alpha-kaggle-europe-club-basketball-results --version 20261202-preholdout-prefix-r1 \
    --manifest-sha256 2baeaaf5aeed990ade28bb6385609de184711da050fc265a663db6503c08454f \
    --path games/eurocup/2008-09.csv
```

批次 61 收录法国 Pro B 与旧季比赛 ID 可以绑定的三种价格历史。收盘赔率 143,949 行，涉及 3,001 场。逐次报价 1,038,723 行，涉及 2,995 场。开盘及收盘记录 177,369 行，涉及 2,947 场。三种记录共 1,360,041 行，各表内完全相同的源行均为零。普通读口重建的三个原始前缀均与源文件逐字节相同。这些是来源中的历史赔率。球员和球队技术统计表在第一条记录就遇到未获准比赛 ID，仅核其 ID，入库行数为零。[三表逐件验回](basketball-prices-readback.json) · [篮球空缺、日期与八批清单](basketball-history-summary.json) · [跨批摘要对账](basketball-publication-overlap.json)

另外对同版 Parquet 的 34,644 个比赛 ID、赛事与赛季列做了全量核对。符合历史范围的 ID 恰为 1 至 32,168。其余 2,184 个标为 2025/26，292 个标为 2026/27。三种价格表按比赛 ID 得到的合格行数分别与中心逐行文件一致，两份技术统计表的合格 ID 数均为零。此次列读取向解码器只提供键列和必要的文件元数据。[Parquet 全部键列核验](basketball-season-key-census.json)

一次查找代码引用的仓库文本搜索范围过宽，输出中出现了既有法国 Pro B 留出评估 CSV 的部分派生字段，含价格、概率和结果标记。发生时间可限定为 16:23 至 16:28 UTC。未重新打开该表，也未用这段输出评分、选择样本、调整模型或决定入库范围。[搜索范围与处理记录](derived-holdout-search-exposure.json)

## 两项目分工、并读和回测

Alpha 负责已有的 FotMob、国际足球赛果和本项目取得的官方赛事资料。另一项目负责 OpenFootball、OpenLigaDB、其 NBA 派生资料和注册回测。两边按内容摘要对重，各自的收件与来源时钟独立保存。批次 57 和 58 由对方组包并指定唯一代收者发布，两批共五件、111,826 字节，记录九个独立来源事件，新增比赛和盘口行各零。双方普通角色均已按固定清单逐字节读回。另一次实测让 Alpha 和公共读者同时取同批同一成员，两者都读到相同的 9,246 字节、相同的摘要。[双方签收及固定版本](peer-registered-handoff.json) · [并读实测](concurrent-shared-read.json)

另一项目的 11 个扩展足球联赛均实际跑过安装版默认入口。10 个有固定历史数据，韩国 K1 缺固定来源。共读 70 个赛季文件，19,314 场可用、16,812 场按原协议评分。与逐份指定原件的对照运行相比，原生评分字段差异为零。中心输入转读本地的次数为零，154 场使用原有模型的预测回退。上游发布和原始收件时间均未知。英超原登记口径另有 752 条，NBA 另有 6,150 条评分和 1,080 场预热。[分联赛样本、补充回测与缺源](peer-registered-handoff.json)

对方另将西甲、意甲、德甲、法甲各自的 2023/24 单季按中心与原件逐行对照，分别得到 375、373、299、302 条评分，共 1,349 条。加上单独核过的英超和 NBA，17 个不同竞赛均有实际回执，16 个有评分。各口径分别报告样本。主交接稿的完整 SHA-256 和长度已获对方签收。[17 个竞赛及签收记录](peer-seventeen-competitions.json)

## 本地旧工作副本

Alpha 另清掉 60 个篮球旧工作路径，含两次回测各自解包的 28 份文件和四份重复探查件，涉及 28 种正文。逐件先从普通读口恢复并核对原字节、权限和纳秒修改时间。全部隔离后，日常篮球回测仍生成相同的 2,996 条评分。解除最后一个链接实际释放 25,473,024 字节。批次 56 保存工作路径、文件属性和原批次收件的对应关系。另一项目的 95 个旧工作路径在上轮已移除，本轮新增移除零个。其 25 个本季工作路径、五个冻结工作路径和 189 个上一季或更早的权威发行原件已复核。[Alpha 逐件清理](basketball-ordinary-copy-release.json) · [对方工作路径](peer-registered-handoff.json)

批次 47 和 52 本轮新建的 988 个临时传输文件在验回后移除，共释放 113,582,080 字节文件分配空间。研究库中的原收件和混季国家队原件继续保管。[传输文件逐批核销](football-transfer-copy-release.json)

杯赛另有十个本轮生成的暂存文件，验回后释放 1,789,952 字节。篮球六个发布目录同样移除了核准的 190 个临时正文，释放 97,894,400 字节。临时读回缓冲独立核销。本轮用于比对的临时索引在清单核对后另释放 76,034,048 字节。这些是迁移过程产生的文件。[杯赛传输清理](uefa-transfer-copy-release.json) · [篮球传输清理](basketball-transfer-copy-release.json) · [临时索引回执](center-index-retirement.json)

下面的命令从中心恢复一个欧篮工作副本。目标应在已存在的目录内，并使用新文件名。对该例的现场复验检查了 651,427 字节正文、权限和纳秒修改时间。[独立恢复回执](basketball-file-recovery.json)

```sh
.venv/bin/python -m tools.historical_replay.restore_legacy_source \
    --copy-class research-replay-extraction --path E2018.json --output /tmp/E2018-recovered.json
```

## 五项已注册的其他足球训练历史

批次 62 发布了五项已登记赛事的 Alpha 私有训练前缀。按固定截止日 2026-01-01 核验了 14 个完整旧赛季，共 3,949 场。东盟俱乐部赛事另有 2025/26 的 18 条注册训练前缀，合计 3,967 条。中心保存 16 份成员，包含核准的比赛字段和来源摘要，共 1,195,188 字节。Alpha 普通读口 16/16 逐字节一致，公共普通读口不可见。真实 `football registered --training-only` 入口重建五份训练 SHA。完整历史评分仍须原项目既有后续赛段和登记模型，不能把训练前缀当作完整回测。五项的正式旧季数据没有和现有 48 个 Alpha 发行正文重复。

[逐项训练审核](alpha-five-training-audit.json) · [中心写入回执](registered-football-center-write.json) · [真实训练入口](registered-football-cli.json) · [普通读回](registered-football-readback.json) · [训练清单](registered-football-training.json)
