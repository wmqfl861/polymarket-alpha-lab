# 首批共享资料的建库、交付与读回

首批资料取自 `polymarket861` 已封存的 OpenFootball 2022/23 英超文件。目标机器的项目目录下，`publisher` 保留其原字节和来源证据，`center-v2` 放这次修订的程序，原有 `center` 目录也原样保留，`exports` 由中心成功读出一个批次时生成。Alpha 从自己的研究库按本地实际可见时刻读回。两个项目的原有采集和账本继续使用原路径。[双方方案](../shared-sports-data-proposal.md)

## Windows 现有 PostgreSQL 实例

当前 Windows 会话的文件脚本策略为 Restricted。DBA 可以直接在现有实例的 `postgres` 维护库打开已认证的空闲 SQL Shell (psql)，执行下面一行。脚本提示输入 Windows 服务配置中 PostgreSQL 的数据目录。在 2026-12-01 16:28 UTC，试点专用空目录及服务身份的文件权限已现场核对。DBA 的 SQL 执行使用原生 psql，无需调整 Windows 执行策略。

```text
\i 'D:/Projects/polymarket/shared-sports-pilot/center-v2/initialize-from-psql.psql'
```

读回结束后，psql 会话处于 Alpha 的只读角色。需要把清单交给 Alpha 时，在新的空导出目录中按脚本末尾的指令输出 `export.sql` 的单个 JSON 对象。程序打印的观测编号、比赛数、字节数和摘要均来自实际数据库。将数据库输出交付给消费端后，再从 Alpha 私库独立复核。

在现场策略允许文件脚本且已有 DBA 认证的 PowerShell 会话中，也可以使用下面的入口自动生成导出目录。脚本使用现场已经授权的 PostgreSQL 管理身份。只检查身份和原件时可追加 `-CheckOnly`。如果数据库管理员角色名与 Windows 用户名不同，可追加 `-DatabaseRole` 和现场角色名。程序按 Windows 服务配置和数据库自行报告的数据目录确认实例。进入数据库之前就校验发布方四个文件的固定摘要。已有同名异物、非预期权限或输入冲突会终止操作。

```powershell
& 'D:\Projects\polymarket\shared-sports-pilot\center-v2\Initialize-Pilot-f84e65bf.ps1'
```

脚本建立专属表空间和逻辑库，使用四个无登录角色分别担任对象所有者、来源发布者和两项目的读者。发布时切换到发布组，再送一次相同观测并检查批次号。随后分别以两个读者角色调用受限视图，将实际读出的英超原件与 Alpha 格式清单写进新的导出目录。成功时控制台返回批次、目录名、正文与清单的 SHA-256；最后写入该目录的 `complete.json`。中途退出可以重跑。尚未标明归属的同名对象须由 DBA 核实。通过授权角色从读口读取，和两个项目各自的业务进程实际收到数据，是两项独立的事实。[SQL 接口细节](sql-operations.md)

发布者最早的匹配观测由既有表的唯一键证明。中心收件标识为 `observations/v1/` 加下列七项 UTF-8 文本的 SHA-256，各项间插入一个零字节，末尾无分隔符：发布方项目、数据库类别、表名、来源、观测时间原文、文件 SHA-256、原表元数据文本。本样本得到 `observations/v1/31a80197dfd1804302b7f801cef457a00437fbea51bcdb8019e4c238b49a5a32`。文件的来源发布时间与逐文件 HTTP 网络到达时间未知。导出字段 `publisher_received_at` 在此样本表示最早有据的发布方本地归档观测。

## Alpha 自管研究库

从成功批次的 `exports` 目录接收 `manifest.json`、`en.1.json` 和完成回执，先与中心独立输出的清单 SHA-256 和正文 SHA-256 核对。在 Alpha 项目根目录使用既有 Python 环境，将下列变量赋为该次真实中心导出的值后运行。工具会校验上游固定版本、来源许可、文件长度、双方每场对阵与比分、收件身份和时钟。成功后它会自行读回核对。第二条命令可在另一进程按项目自己的可用时刻查询。

```bash
.venv/bin/python -m tools.historical_replay.shared_openfootball_consumer import \
  --manifest "$export_dir/manifest.json" --raw "$export_dir/en.1.json" \
  --manifest-sha256 "$center_manifest_sha256"
.venv/bin/python -m tools.historical_replay.shared_openfootball_consumer readback \
  --publication-id "$center_publication_id" --as-of "$cutoff_utc"
```

消费端对相同清单重送保持幂等。已封存资料和旧模拟单保持原样。中心离线时项目仍从原库读，中心恢复后可以按原观察键重放。完整备份由有权读取原表的管理员执行，应另外保留专属角色及表空间配置；跨介质恢复情况由实际恢复回执登记。

[Alpha 消费工具](../../../../tools/historical_replay/shared_openfootball_consumer.py) · [消费端回归](../../../../tests/test_shared_openfootball_consumer.py)
