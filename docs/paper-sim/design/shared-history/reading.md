# 足球和篮球历史资料读口

两个项目在各自的回测入口读取中心 PostgreSQL 的已发布版本。Alpha 发布封存的研究与盘口历史，另一项目发布它已归档的 OpenFootball、OpenLigaDB 和获准 NBA 历史。相同来源的重复路径可以引用同一份字节。若两个项目各自有一次真实收件，保留两个收件编号和各自的时钟。

## 研究调用

在 Alpha 仓根运行以下命令可重建已发表的英超逐场预测。结果写到指定的新位置。

```bash
.venv/bin/python -m tools.historical_replay.epl_scores --predictions /tmp/epl-center-replay.json.gz
```

浏览当前账户能读的版本可以使用以下命令。查看某日中心已经发布的清单时，可加带时区的 `--as-of`。

```bash
.venv/bin/python -m tools.historical_replay.shared_history_reader list
.venv/bin/python -m tools.historical_replay.shared_history_reader manifest \
    --dataset alpha-football-data-history --version 20261201T234000Z-r2 \
    --manifest-sha256 5ac3385f9bac11584eae72a71b1a2c9e23aa22cb8e69d19457282da1ea8e8a46
```

`read` 采用相同的三个参数，另加 `--path` 指定清单中的精确相对路径，原始字节写入标准输出。Python 批量调用使用 `HistoryReader.manifest(dataset, version, manifest_sha256)` 和 `HistoryReader.read(manifest, selected_members)`。客户端先验证原清单 SHA-256，再核对所选文件的字节数与 SHA-256。网络中断、数据缺失和摘要不匹配时，回测会报错。

中心版本截止时间只能回答该时刻已提交了哪些资料。重建比赛前的策略输入时，还需要来源发布时刻、原项目当时实际收到的时间，以及各项目登记的延迟。保留未知时钟的历史文件可以重建比分与统计，它不能提供当时可见性的证据。

## 连接与权限

读口沿用现有受控命令通道，在数据库所在机器运行 PostgreSQL 官方客户端。每次查询都开启只读事务。两个项目各有独立只读角色，公共角色只能读取获准共享的视图。调用方传入的 JSON 不能指定角色、覆盖视图或提交 SQL。正常回测使用项目自己的读口和定版批量读取，无须启动新服务或打开数据库网络监听。

命令协议提供 `list`、`manifest`、`read` 和 `range`。读取清单或正文必须提供 `dataset_id` 和 `version`，批量原件读取还要给出至多 128 个唯一的 `paths`。响应保留原字节、原收件、来源时钟和中心时钟。对于超过 4 MiB 的单件，客户端按路径和字节范围从同一固定版本读取，在临时文件中核对整份正文的 SHA-256，再把结果交给回测。普通调用通过项目侧已安装的 `pm-history-read` 发起，使用其他预配置的只读命令时可设置 `PM_HISTORY_READER`。公共端使用固定的 `pm-history-public-read`。

部署按本机账户保护读角色的运行绑定。读命令只需要自己的只读角色。中心更新按版本发布，传输、写入和重送由独立的发布作业负责。回测只看到已完整提交的批次。Alpha 生产采集、研究库、模拟账本和另一项目的原档案继续各自维护。

研究程序直接调用同一套批量读口。MCP 可以在有交互检索需求时复用 `list`、`manifest` 或有限的 `read`，本轮两个实测回测都已通过 CLI 完成。
