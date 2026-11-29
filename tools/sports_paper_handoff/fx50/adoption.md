# FX-50 足篮原生运行库的结构台账

基线对象是既有 `football_notify` 业务结构。保存的完整规范 SQL 有 37,482 字节，SHA-256 为 `5718a561266c2eb48efca2b8e5e0505a6643002f13ca313177e32cb8e759e4b4`。清单另有七类目录的排序摘要 `ecccb658c204a352ed864f80ad1a3c0514bc03903866f49b1e99d30a55cdbe30`。完整结构由独立只读事务的同快照 `pg_dump` 取得，含表、序列、视图和约束定义。它不含业务行、所有者和 ACL。[基线](migrations/20261129000000_existing_football_notify.sql) · [清单](migrations.lock.json) · [规范导出程序](schema_export.py)

## 现有库的登记和读回

从含运行工具与已登记基线的同一检出运行以下命令。环境中的 `runtime_scripts` 指向现有应用脚本目录，`pg_dump` 指向已核验的 PostgreSQL 18 可执行文件。应用模块只认可普通运行入口收紧前、后的两份精确整文件 SHA-256。两个版本都另查同一份 `connect` 函数源码摘要，均须通过既有的本机连接核验。命令接受这两个文件系统参数，输出的 JSON 只含模式、迁移名、条数、UTC 时间与摘要。

```sh
python -m tools.sports_paper_handoff.fx50.adoption adopt --runtime-scripts "$runtime_scripts" --pg-dump "$pg_dump"
python -m tools.sports_paper_handoff.fx50.adoption verify --runtime-scripts "$runtime_scripts" --pg-dump "$pg_dump"
```

首次 `adopt` 在一个可写事务中完成全文、结构与台账比对。业务定义必须与保存的 SQL 逐字节相同。随后只新建私有的 `football_notify_migrations` 命名空间、`history` 表和一条回执，再导出业务结构逐字节核对后提交。基线 SQL 永远不在现有库执行。多次调用共用第一次的记录时间和唯一键。存在但为空的台账、已有条目与清单不匹配、结构异常和额外对象都会令操作失败。

写事务使用 READ COMMITTED、事务级 advisory lock 及当前库 15 个结构目录上的 `SHARE ROW EXCLUSIVE NOWAIT`。完整名单在 `CATALOG_LOCKS` 中。已有台账另锁 `history`，保护正在核验的记录。目录锁也短时限制同数据库其他命名空间内的 DDL。事务、单语句、普通锁等待分别限制在 15 秒、6 秒、1.5 秒，每份完整导出的预算为 3 秒。非协作的并发 DDL 可被阻塞至其自身时限或事务结束，已有目录锁冲突则接管直接失败。隔离演练覆盖持锁时业务插入、更新和查询，另一个连接创建表、视图、索引、加列均被阻止。普通 `verify` 走应用只读连接，在 REPEATABLE READ READ ONLY 快照复核一次完整定义，不取得目录写锁。

提交前断开则整个事务回滚，下次调用重新核对。成功回执只在事务提交后返回。提交响应丢失时先执行只读 `verify` 查看实际台账。它逐项核对已登记的前缀，`pending` 显示清单中尚未应用的条数。

## 以后增加一份迁移

SQL 按 `14位时间_名称.sql` 命名，放在 `migrations/`，按递增顺序向清单追加 `apply_new` 条目。将隔离演练产生的变更后完整规范 SQL 放在 `expected/` 下的同名文件，登记其 SHA-256、变更 SQL 的 SHA-256 和变更后目录摘要。程序在打开事务前检查这三者的文件、顺序与清单范围。

`changes` 采用相同的连接参数，每次最多处理下一条已登记的迁移。现有清单只含基线。可执行的语法限于在业务命名空间创建普通表、增加内置类型列以及对简单列建立普通或唯一索引。超出该语法的变更须随实际需求另行实现。执行后在同一事务中比较目录摘要，同步记入包含整条清单规范摘要的台账。目录摘要不符时 DDL 与回执同时回滚。

后续变更写入业务结构时，另一个后端的 pg_dump 只能在提交后看见新定义，工具会用新只读事务复核完整结构和刚提交的迁移名。若此时导出失败或结果不符，命令返回 `migration_committed_full_readback_failed`。这时 DDL 和回执已同时提交，须先用只读 `verify` 查明原因，不可重放既有迁移。首次基线接管的两次完整导出均可在其写事务内验证，因为业务定义本身没有改动。

## PostgreSQL 18 隔离复验

在启用了 PostgreSQL 18 本地软件目录的项目测试环境运行：

```sh
POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX=/usr/lib/postgresql/18 PYTHONPATH=.:src python -m pytest -q tests/test_sports_paper_runtime_adoption.py
```

同一命令在测试路径后加 `::test_pg18_plain_dump_restore_relabels_four_union_outputs` 可单独复现 PG18 对视图的二次解析。将保存的原始基线直接导入一个全空库，再规范导出会得到 37,518 字节，SHA-256 为 `17919f7eb0827f9925b63f8388881b86305f8be64e95b1694649ad13c8632c93`。相差的 36 字节来自两个 UNION ALL 分支的四个输出列。每个分支各给已显式转成 text 的字面量增加一次 ` AS text`，给已显式转成 double precision 的 NULL 增加一次 ` AS float8`。原始转储为这四个输入写出了类型转换。PG18 根据再次解析时的表达式为未显式命名的列分配标签。隔离接管演练在新库里用两个无显式转换的字符串、两个无显式转换的 NULL 重现该原始解析树，并先断言其规范导出与发布基线逐字节相同，才运行接管。两种建库方式都有独立断言。基线文件原文和生产核验规则不参与转换。
