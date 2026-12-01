# OpenFootball 试点库的原生 PostgreSQL 接口

一期仅接收 `polymarket861` 提供的 OpenFootball 2022/23 英超原文件。许可为 CC0-1.0，上游文件为 `2022-23/en.1.json`，初次登记提交为 `e6744429ee395bc86f247348c6184bb08d4eb361`。每个发布批次恰有一份原文件，其全部字节须同时匹配已登记的版本、SHA-256 和字节数。中心仅保留实际来源回执和入库时刻。Alpha 是否在某一截止点见过该资料，由 Alpha 的私库收件证明。[试点来源与分工](../shared-sports-data-proposal.md)

## 安装

管理员预建专用库 `pm_shared_sports_pilot`，预期默认表空间为 `pm_shared_sports_pilot_ts`。三个专用权限组为 `sports_share_publisher`、`sports_share_alpha_reader`、`sports_share_peer_reader`，均为无登录、无管理权限的组。连接资格、角色成员及表空间由现场管理员在授权范围内分配。既有只读导出通道可使用相应读取组。以下命令从本目录运行，使用现场已提供的连接方式。

```powershell
psql -X -d pm_shared_sports_pilot -v ON_ERROR_STOP=1 -f schema.sql
```

`schema.sql` 由库主或获准建 schema 的管理角色运行，使用 PostgreSQL 内置 SHA-256。所有表、视图、函数、权限和首个来源登记均在一个事务中安装。再次执行会核对已有安装。未识别的同名 schema、停用的只追加触发器和额外授权会使安装失败。脚本只在新建的 `sports_share` 中授权。管理员可从数据库目录核查实际默认表空间。

```sql
SELECT d.datname, t.spcname AS default_tablespace
FROM pg_catalog.pg_database AS d JOIN pg_catalog.pg_tablespace AS t ON t.oid = d.dattablespace
WHERE d.datname = current_database();
```

## 收件

在 PowerShell 中先将 `$sourceFile` 指向从发布方已有归档交付的原文件，`$receiptId` 取自发布方原回执。缺少赛季当时收件凭据的历史交付，可使用发布方可追溯的本次归档交付编号，两个来源时刻留空。重送使用同一个编号。仅当发布方保留了另一条独立收件证据时，才使用另一个编号。模拟复送的编号和时间仅限回归库使用。

```powershell
$encoded = [Convert]::ToBase64String([IO.File]::ReadAllBytes($sourceFile))
"\set body_b64 $encoded" | psql -X -q -d pm_shared_sports_pilot -v ON_ERROR_STOP=1 -v "original_receipt_id=$receiptId" -f - -f ingest.sql
if ($LASTEXITCODE -ne 0) { throw 'Shared sports import failed' }
```

正文经过本机二进制读取，以单行 ASCII 送入 psql 的标准输入，数据库还原为 `bytea`。若原方有独立证据，可分别以 `-v upstream_published_at=...` 和 `-v producer_observed_at=...` 传递含 UTC 偏移的原时刻。未提供即为 SQL NULL。`imported_at` 在中心实际首次插入该收件时由数据库时钟填写。

发布组仅可执行 `sports_share.ingest_openfootball(original_receipt_id, upstream_commit, body, upstream_published_at, producer_observed_at, supersedes_receipt_id)`，后三项可省略。完全一致的复送返回原 `batch_id`，相同编号配不同字节、修订或时刻会被拒绝。同字节的两次有据收件共用一份正文，保留两个批次。获准的新上游修订由管理员另增一条来源登记，发布者以自己的新收件编号和 `supersedes_receipt_id` 关联旧收件。当前源表仅登记上述一个公开文件的一个版本。

## 只读核对与导出

```powershell
psql -X -d pm_shared_sports_pilot -v ON_ERROR_STOP=1 -v "original_receipt_id=$receiptId" -f readback.sql
if ($LASTEXITCODE -ne 0) { throw 'Shared sports readback failed' }
```

预期初始原件为 116,149 字节，重新计算的 SHA-256 为 `8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b`，20 队、38 轮、380 场。读回在单个只读事务中按 UTC 展示时刻。导出模式返回一行 JSON，其中 `body_b64` 是原文件，`manifest_b64` 是中心在同一只读语句中生成的 UTF-8 清单字节，`manifest` 仅供便捷查看。两个角色分别读回时，按各自清单核对原文，再对比发布批次的稳定字段。`center_read_at` 由各自的读取语句记时。Alpha 保存自己收到的清单原字节。以下示例由操作者将 `$exportDir` 设为尚未使用的本地目录名。目录或文件已存在时，操作报错。

```powershell
$response = @(psql -X -qAt -d pm_shared_sports_pilot -v ON_ERROR_STOP=1 -v "original_receipt_id=$receiptId" -f export.sql)
if ($LASTEXITCODE -ne 0 -or $response.Count -ne 1) { throw 'Incomplete shared sports export' }
$envelope = $response[0] | ConvertFrom-Json
$bytes = [Convert]::FromBase64String($envelope.body_b64)
$manifestBytes = [Convert]::FromBase64String($envelope.manifest_b64)
$null = New-Item -ItemType Directory -Path $exportDir -ErrorAction Stop
$exportFile = Join-Path $exportDir 'en.1.json'
$manifestPath = Join-Path $exportDir 'manifest.json'
$manifestStream = [IO.File]::Open($manifestPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
try { $manifestStream.Write($manifestBytes, 0, $manifestBytes.Length) } finally { $manifestStream.Dispose() }
$stream = [IO.File]::Open($exportFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
Get-FileHash -Algorithm SHA256 -LiteralPath $exportFile
```

两个读取组只可查询 `sports_share.openfootball_batches`。增量查询用 `WHERE batch_id > ... ORDER BY batch_id`。摄入串行分配可见批次，回滚可能留下编号空隙。消费侧核对每批的发布方、原回执、摘要和长度，连同本项目实际收件与游标在本地事务落库。中心从备份恢复后应先核对最后共同批次及摘要，再按方案补投。

## 隔离回归

在单独的 `pm_shared_sports_pilot_regression` 测试库先安装，再执行下列事务回归。测试操作者须能切换到三个测试权限组。脚本核对专库名及初始状态，以构造字节建立临时来源版本，然后回滚。它验证幂等复送、重复观测、修订引用、拒收不完整字节、同键冲突、空来源时刻、实际入库时刻、两类权限与旧行不可修改。

```powershell
psql -X -d pm_shared_sports_pilot_regression -v target_db=pm_shared_sports_pilot_regression -f schema.sql
psql -X -d pm_shared_sports_pilot_regression -f regression.sql
```

本地 PostgreSQL 18.6 的独立临时实例实测了非超管安装、再次安装、同名冲突、运行库名拒跑回归、上述事务回归和跨两个连接的发布次序。原生 psql 摄入与导出另用含非 ASCII 字符及 CRLF 的文件验证，读回字节逐一相等。正式 Windows PG19 的版本、真实样本和两项目私库收件以各自现场回执为准。
