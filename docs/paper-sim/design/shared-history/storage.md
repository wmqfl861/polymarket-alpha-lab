# 按版本发布历史原件

在已经标记的独立试点库，以有权切换到 `sports_share_pilot_owner` 的数据库管理会话执行 `psql -X -d pm_shared_sports_pilot -f schema.psql`。新增对象在 `sports_history` 命名空间。安装仅依赖 PostgreSQL 内置函数，检查旧试点的标记、逻辑库与所有者，重复安装会核对对象与读写权限。已有试点的表和记录继续使用原结构。

## 发布

12-03 起安装时将本目录的 `.psql` 文件一起提供给客户端。`schema.psql` 在同一事务校验 PostgreSQL 18 对核心 8 个函数、6 个视图的定义摘要，并将首次通过的 `core-v1` 指纹和时间写入安装台账。重复运行核对原台账。指纹不符时保留现场，与新建隔离实例的函数和视图逐项比对。原有正式批次和迁移记录继续封存。随后运行 `access.psql`，以安装带前驱检查的增量发布入口。

### 中心历史原件保管与恢复

中心库管理方保管正式全量备份和一次跨故障域恢复的证明。两个项目各自保管仍在原处的原件，并保留固定清单和读回证据。在正式回执具备前暂停后续旧季本地副本清理。前次单件试点和 12-03 的两个临时实例使用同一实验环境，证明范围限于程序和测试数据。

正式演练使用现有批准的运维连接和已登记的备份设施。在源库开启可重复读只读事务，以 `pg_export_snapshot()` 导出的同一快照同时运行 `pg_dump -Fc --snapshot` 及 `psql -XAtq -v snapshot_id=... -f restore-inventory.psql`。保留该事务直至两个操作都完成。还原清单的 `access_definition_sha256` 核对访问层的函数、视图、发布表、列、约束、对象所有者和实际授权。摘要使用逻辑名称，回执只输出摘要。另行核对实例级角色与成员关系。用另一故障域的隔离目标恢复归档，使用 `pg_restore --exit-on-error --single-transaction`，再用相同脚本生成还原后的清单。脚本校验正文及其跨受众引用、固定清单、观测和批次各表的摘要，以及受管核心定义。

回执登记批准的备份截止、归档字节数及 SHA-256、两份清单及其比较结果、恢复起止时间、受众读回结果、两个故障域的独立保管证明。正式确认上述证据后才重新评估清理。本机实验的完整恢复回归位于同目录 `test_native.py` 的 `roundtrip_archive`。

1. 库主为每一种已获准入库的资料执行 `register_dataset(dataset_id, publisher, source, audience, rights_basis)`。发布者填写 `polymarket-alpha-lab` 或 `polymarket861`。范围 `shared` 允许两个项目读取，`alpha` 和 `peer` 分别限于来源所属项目。同一数据集的来源、权利依据与受众固定。若来源尚未许可将原文存入中心，只登记获准共享的索引或统计。
2. 用原始 UTF-8 清单及其独立 SHA-256 调用 `begin_batch(dataset_id, version, manifest_bytes, manifest_sha256)`，返回内部暂存号。文件条目在此时一次性索引，重放要求清单字节完全一致。在大型档案中，一个有序分卷可作为一个版本。清单示例见下文。
3. 每份调用 `put_file(dataset_id, version, path, body)`。它核验清单长度和 SHA-256，返回原摘要。可将若干文件作为一个独立事务提交。中断后 `missing_files(dataset_id, version)` 按清单原顺序返回尚未收齐的 `path, sha256, byte_length`。空文件送零字节。SQL NULL 表示引用该发布者在该权利范围内已有依据的原件，或此前已经向该项目发布的共享原件。其他项目私库里可能存在的相同摘要不能用来填空。
4. `publish_batch(dataset_id, version)` 在核对完整性和修订关系后一次性公开整个批次，返回全库递增的 `batch_id`。重送不改变原来的编号或收件时刻。接受修订时填写 `supersedes_receipt_id`，前件须在相同来源、发布方和允许的范围内已发布，或为当前分卷中顺序较早的成员。引用以前已经接受过的回执不会产生第二次观测。

```json
{"format":"shared-history-v1","dataset_id":"dataset","version":"volume-001","files":[{"path":"season/file.csv","receipt_id":"producer/original-observation-id","sha256":"<64 lowercase hex characters>","bytes":123,"source_published_at":null,"publisher_received_at":null,"supersedes_receipt_id":null}]}
```

上述函数均位于 `sports_history`。库主可导入登记过的任一来源。`sports_share_publisher` 只可上传 `polymarket861` 登记的资料。若管理员已另设专用无登录组 `sports_history_alpha_publisher`，安装脚本也会赋予它 Alpha 的发布接口。两个读取组均不能登记、上传或改变授权。已有试点的数据库连接与 TEMP 权限沿用原有分配。

集合上传可在有 TEMP 权限的可信导入会话中使用一张会话临时表。使用客户端参数或二进制安全的 COPY 传送实际 bytes。下例的冒号变量为操作者选择的数据集和分卷。没有 TEMP 的受限写入组可在一个事务内分批调用绑定参数的 `put_file`。

```sql
CREATE TEMP TABLE transfer(path text PRIMARY KEY, body bytea) ON COMMIT PRESERVE ROWS;
-- 仅向会话临时表 COPY 当前子批。begin_batch 已成功登记整份清单。
SELECT sports_history.put_file(:'dataset', :'version', path, body) FROM transfer;
```

## 两项目的读取

Alpha 组读取 `alpha_versions`、`alpha_files`、`alpha_raw`。另一项目的相同接口前缀为 `peer_`。均只返回已经完成发布的分卷。

| 视图 | 读取的字段 |
| --- | --- |
| `*_versions` | `batch_id, dataset_id, version, publisher, source, audience, rights_basis, manifest_sha256, manifest_bytes, file_count, byte_count, published_at` |
| `*_files` | `batch_id, dataset_id, version, path, publisher, source, audience, receipt_id, sha256, byte_length, source_published_at, publisher_received_at, center_received_at, supersedes_receipt_id, published_at` |
| `*_raw` | 文件视图全部字段和 `body bytea`。读原件时应同时限定数据集、版本和路径，与清单所列长度、摘要对账。 |

增量读取由上次确认的 `batch_id` 继续，按升序消费。`published_at` 为发布事务封存时的中心时钟，`center_received_at` 为这条观测第一次由中心登记的时刻。两项目仍在各自权威库记录自己的真实首次取得和持久化时刻，前向回放使用相应项目在截止前可见的版本。来源时间未知的原件保留 NULL。补录、中心读回或批次发布时间均不会凭空变成项目历史可见时间。中心恢复后按两侧最后共同批次与清单摘要核对，必要时从共同点重新投递。

原试点已保存的 OpenFootball 文件以旧原件为后端，历史资料库只存摘要、范围和归属各自回执的元数据。若带入原来同一条发布方回执，也核对其两个源时刻及修订引用，保留它原先的中心收件时刻。随后收到的相同字节有新的收件编号时单列。

## 原生回归

从项目根目录运行以下命令。它用独立测试目录创建只接受私有 Unix socket 的新 PostgreSQL，并在结束时销毁。唯一需要的项目原件是此前已经交付的 116,149 字节 OpenFootball 英超文件。

```sh
.venv/bin/python docs/paper-sim/design/shared-history/test_native.py \
    --pg-bin "$PG_TEST_BIN" --pilot-original "$OPENFOOTBALL_ORIGINAL"
```

2026-12-01 23:50:57 至 23:51:01 UTC，在 PostgreSQL 18.6 通过上述验证，退出码 0。用例覆盖旧原件零复制、受众与发布身份隔离、相同 SHA 的独立回执、私有摘要猜测、空时钟、不完整批次、冲突、不可变旧行、修订、并发发布和额外权限。另用 2,000 条路径、10 份不同正文实测两次 COPY，在中间按暂存缺项恢复，核对发布分母、正文数量与另一项目的不可见性。
