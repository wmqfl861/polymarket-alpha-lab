# 足球和篮球历史资料读口

两个项目在各自的回测入口读取中心 PostgreSQL 的已发布版本。Alpha 发布封存的研究与盘口历史，另一项目发布它已归档的 OpenFootball、OpenLigaDB 和获准 NBA 历史。相同来源的重复路径可以引用同一份字节。若两个项目各自有一次真实收件，保留两个收件编号和各自的时钟。

## 研究调用

在 Alpha 仓根运行以下命令可重建已发表的英超逐场预测。结果写到指定的新位置。

```bash
.venv/bin/python -m tools.historical_replay.epl_scores --predictions /tmp/epl-center-replay.json.gz
```

欧洲篮球的正常入口可直接指定输出文件。运行环境使用项目的 `historical-replay` 可选依赖。

```bash
.venv/bin/python -m tools.historical_replay.basketball /tmp/europe-basketball-center.json
```

另一项目安装的英超命令默认取中心发布的公共赛季。下面的英超注册口径已与两季原库的 752 条逐场输出对齐。既有通用协议省略 `--league epl`，保留其原定的重赛处理，对应 753 条。显式使用原件的完整命令见[安装版英超对账](../../research/shared-history-20261202/peer-epl-default-center.json)。

```bash
pm861 football backtest --league epl --from-season 2022-23 --to-season 2023-24 \
  --horizons 60 --archive-lag-hours 24 --bootstrap 200 --seed 861
```

另一项目用 NBA 数据卷的日常运行账户执行以下安装版命令，读取六季 NBA 赛果。把 `--lag-days` 设为 1 或 2 可以重跑已核对的两种成绩延迟。显式复核原件时追加 `--original-finals "$NBA/history-replay/originals/verified-finals.csv"`。[NBA 安装版对账](../../research/shared-history-20261202/peer-nba-default-center.json)

```bash
NBA="$HOME/.local/share/polymarket861-nba"
"$NBA/venv/bin/pm861" --data-dir "$NBA/history-replay/state" nba model backtest \
  --first-season 2021 --last-season 2025 --lag-days 1
```

浏览当前账户能读的版本可以使用以下命令。查看某日中心已经发布的清单时，可加带时区的 `--as-of`。

```bash
.venv/bin/python -m tools.historical_replay.shared_history_reader list
.venv/bin/python -m tools.historical_replay.shared_history_reader manifest \
    --dataset alpha-football-data-history --version 20261201T234000Z-r2 \
    --manifest-sha256 5ac3385f9bac11584eae72a71b1a2c9e23aa22cb8e69d19457282da1ea8e8a46
```

`read` 采用相同的三个参数，另加 `--path` 指定清单中的精确相对路径，原始字节写入标准输出。Python 批量调用使用 `HistoryReader.manifest(dataset, version, manifest_sha256)` 和 `HistoryReader.read(manifest, selected_members)`。客户端先验证原清单 SHA-256，再核对所选文件的字节数与 SHA-256。网络中断、数据缺失和摘要不匹配时，回测会报错。

来源和版本的迁移清单、当前时间覆盖和各项目可见的范围见[两项目历史库交付记录](../../research/shared-history-20261202/README.md)。

中心版本截止时间只能回答该时刻已提交了哪些资料。重建比赛前的策略输入时，还需要来源发布时刻、原项目当时实际收到的时间，以及各项目登记的延迟。保留未知时钟的历史文件可以重建比分与统计，它不能提供当时可见性的证据。

## 连接与权限

读口沿用现有受控命令通道，在数据库所在机器运行 PostgreSQL 官方客户端。每次查询都开启只读事务。两个项目各有独立只读角色，公共角色只能读取获准共享的视图。调用方传入的 JSON 不能指定角色、覆盖视图或提交 SQL。正常回测使用项目自己的读口和定版批量读取，无须启动新服务或打开数据库网络监听。

命令协议提供 `list`、`manifest`、`read` 和 `range`。读取清单或正文必须提供 `dataset_id` 和 `version`，批量原件读取还要给出至多 128 个唯一的 `paths`。响应保留原字节、原收件、来源时钟和中心时钟。对于超过 4 MiB 的单件，客户端按路径和字节范围从同一固定版本读取，在临时文件中核对整份正文的 SHA-256，再把结果交给回测。普通调用通过项目侧已安装的 `pm-history-read` 发起，使用其他预配置的只读命令时可设置 `PM_HISTORY_READER`。公共端使用固定的 `pm-history-public-read`。

部署按本机账户保护读角色的运行绑定。读命令只需要自己的只读角色。中心更新按版本发布，传输、写入和重送由独立的发布作业负责。回测只看到已完整提交的批次。Alpha 生产采集、研究库、模拟账本和另一项目的原档案继续各自维护。

研究程序直接调用同一套批量读口。MCP 可以在有交互检索需求时复用 `list`、`manifest` 或有限的 `read`，本轮两个实测回测都已通过 CLI 完成。

## 后续历史批次

OpenFootball 已封存的公共赛季由 `polymarket861` 发布。Alpha 若对同一原件有自己的历史收件，引用相同字节并登记自己的收件编号。Alpha 的 Football-Data 赔率、原始订单簿和研究快照按各自已登记的受众发布。对方的 OpenLigaDB 与 NBA 派生资料随对应许可和来源说明发布。两个项目各自负责专有资料和获准披露的来源索引。

发布者从既有归档生成有截止时间的清单，以稳定的数据集编号和新版本调用 `tools.shared_history.bulk_publish`。该工具支持 `--only DATASET` 续传指定数据集。中心先返回未到的成员，发布作业校验每份源文件，再把原字节分为 8 MiB 的内容寻址块，使用系统 Zstandard 和支持 `node:zlib.zstdDecompressSync` 的 Node.js 收发。中断后远端重新确认已收到的块，各块齐全才提交该组。清单完整发布后，读者再锁定新版本。已有回测始终可以按原清单重跑。

既有采集器继续按自己的原有时钟工作。一次性历史补录对减少了多少次上游请求没有证明。新收件、补录、来源修订和各项目首次实际获得资料的时刻分别登记。

Alpha 后续补录研究快照和运行订单簿时，`PREVIOUS_END` 取上次对账窗口的结束时刻，`NEXT_END` 取这次已经过去的截止时刻，两者均用带时区的整秒。下面的提取操作只读两个原库。发布者核对输出的来源计数、披露范围、清单和目录摘要后，传入本次获准的单个目录文件。

```bash
.venv/bin/python -m tools.historical_replay.shared_history_increment \
  --after "$PREVIOUS_END" --through "$NEXT_END" --output "$STAGING"
.venv/bin/python -m tools.shared_history.bulk_publish \
  --transport-dir "$REGISTERED_TRANSPORT" --receipts "$PUBLICATION_RECEIPTS" \
  "$APPROVED_CATALOG"
```

窗口按左开右闭取数。发布成功后，用读者身份查新版本，核对回执和正文摘要，再将这次截止作为下一窗口起点。研究快照和订单簿之外的新增文件由各来源的发布者另行登记。回测复现已有结果时仍使用原来的固定版本。

12-03 起导出从 Alpha 读口取得中心最后一版 `alpha-history-increment-coverage` 的固定清单及 `summary.json`。只有上次截止与本次起点相同，并且两套来源在这个边界的行数和字节数分别一致，才会生成可发布目录。新批次另存各来源截止时按摘要排序的 SHA-256 清单指纹。接在旧版回执后的第一次仅能核对旧回执实际留存的行数、字节。空窗也要发布 coverage，下一次才能接续。

任一来源出现 `predecessor boundary differs`，当窗停止。保留原始行，在同一个只读快照按旧截止列出来源的 SHA-256 与原始字节数。与截至该时点的初始库存、各版 coverage 的 `study-index.json` 或 `runtime-index.json` 逐摘要取差，对迟到原件沿原受众、留出季和披露规则补独立批次。逐件读回、记录新旧累计差和新的经核实边界后再接续。原登记窗口和中心旧回执继续保留。历史补差尚未经核实时，普通增量入口会继续停止。

发布时使用生成的完整目录，包括只续传一个数据集的情况。数据集先发布，coverage 最后发布。中心事务将已核实前驱绑定至唯一后继，拒绝使用同一前驱的不同窗口。coverage 只有在同版所有数据集的 SHA-256 均已发布后才会生效。版本已发布后的重复回执仍可按原编号取得。部署新发布者时中心管理员先按共享库安装说明升级 `access.psql`。

## 恢复旧季工作文件

Alpha 的指定旧季 FotMob 和 Understat 工作入口可以直接读固定版本。在另一目录复核原始文件时，用 `tools.historical_replay.restore_legacy_source` 的 `--path` 指定原相对路径，用 `--output` 指定要创建的文件。普通 Alpha 读口会从批次 46 找到原收件，校验正文，并恢复权限和修改时间。传入的目标文件须尚未存在。[完整示例与实测](../../research/shared-history-20261202/season-retention.md)

## 分联赛、赛季和比赛读取

足球明细索引提供原始收件与逐场正文路径。2025/26 七联赛的受限原件可通过已发布的体育字段索引按比赛 ID 取回，国家队结果可按来源历年选取。各批次的固定版本、普通读口命令和逐季覆盖在[两项目旧赛季续迁记录](../../research/closed-sports-seasons-20261202/README.md)。
