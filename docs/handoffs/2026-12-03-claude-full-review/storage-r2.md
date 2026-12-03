# 公用历史库与本机 PostgreSQL 审计分册（3b9ead10）

**结论**：未见 P0/P1。读、写两条路径的校验与幂等实现扎实，风险集中在中心库的保管、演进和增量连续性。上次完整审核未涉及本子系统，以下均为新范围。

## 路径追踪
- **读（`epl_scores` 默认入口）**：`tools/historical_replay/epl_scores.py:68-84,205`，经 `shared_history_reader.py:44-119`、`tools/shared_history/reader_command.py:43-55`、`read_gateway.py:19-77`，落到 `schema.psql:280-303` 只含已发布批次的视图。清单按固定 SHA-256 钉住，每份正文再核长度与摘要，失败即报错。侧向核实：`src/` 内无任何中心读口引用，生产采集与账本不依赖中心。
- **写（重复导入/回滚）**：`bulk_publish.py:294-383` 调 `schema.psql:133-267`。同版本同清单重入返回原键，分组事务连同大对象整体回滚，发布由表锁串行化，重发返回原批次号。

## 状态分层
- **已接线且有读回记录**：按版本发布、受众隔离、定版读取、单文件恢复（`scope-readback.json`、`season-retention-readback.json`）。
- **有代码无现场证据**：`test_native.py` 原生回归在 `tests/` 之外，仅 `storage.md:49` 自述通过；读角色的组成员和只读默认值无仓内脚本。
- **仅提案**：跨源比赛/队伍身份表（`shared-sports-data-proposal.md:43,48`）。中心无此表，身份仍由各工具按日期加队名匹配并显式计数（`football_development_set.py:62-107`，属冻结安排）。

## 发现

**1. P2（现场确认无异地备份则按 P1）· 中心已是旧季原件唯一保管处，备份与规则未跟上**
- 已发生：12 月 2 日移除 5,274 个本地源文件（`season-retention.md:7-16`；`season-retention-readback.json:95-101,401-411` 自称 center-only）。
- 风险：`storage.md:36` 的恢复办法是"重新投递"，对已删原件不成立；FotMob 来源暂停（方案 `:23,72`），无法重取。
- 方案要求的异地备份和恢复演练（`shared-sports-data-proposal.md:35,61,64,76`）只见试点期同存储演练（`shared-sports-pilot-20261201/isolated-real-sample.json:23`）；`AGENTS.md` 数据库条款未写入中心库。
- 证据：删除为强，无备份为"未见"。测试：有单文件恢复，无库级恢复。
- 决定项与推荐：暂停后续本地清理，先做一次异地逻辑备份并留恢复回执，再把保管责任写进根规则。回归：恢复库逐批对账清单摘要、件数、字节。

**2. P2 · 增量窗口按来源时钟取数，迟提交或补录的行会永久漏出**
- 位置：`shared_history_increment.py:127-130,233-235,256`。窗口按收件时钟取 (after, through]，`through` 可贴近当前时刻；该时钟由调用方给出，早于提交（`papersim/snapshots.py:74-79`、`euro_soccer_store.py:245-246`、`basketball_study/book_archive.py:19-26`）。
- 触发与结果：导出快照之后才提交、或以旧时钟补录的行，本窗不可见，下窗又落在下界以下；`:273-275` 的对账在同一快照内，恒成立。
- 现场：未发生，两窗累计数首尾相接（`increment-20261202T014000Z.json:96-114` 对 `…T024000Z.json:115-133`）。证据：逻辑强。无测试。
- 修复：强制比对上窗 upper 与本窗 lower，不等即停并按摘要补差；`through` 留余量。回归：注入旧时钟新行应报错。

**3. P2 · 中心库无迁移账本与定义指纹**
- 位置：`schema.psql:17-18,312-324`。重装只核对象数量和权限，不核函数体与视图定义。
- 触发与结果：脚本改动后重跑仍通过却不生效，线上函数是否等于本提交无法证明，也没有升级路径。原生库有散列清单加事务账本（`project_postgres/sql.py:129-192`、`papersim/migrations.py:167-199`）。现场是否漂移待核。
- 测试：`test_native.py:90-91,255-263` 只测同内容重装和权限漂移。
- 修复：校验段加定义散列，升级走带账本的增量脚本。回归：改一个函数体后重装应失败。

**4. P3 · 未发布批次的副作用不可回滚**
- 位置：`schema.psql:198-202,224-233` 在 `put_file` 即写入正文与观测，`:90-99` 连库主也不能删。
- 触发与结果：清单写错后弃用，其回执号永久绑定错误的时刻或修订关系，正确清单沿用原号报 23505；误传正文永久留库。`test_native.py:199-204` 断言的就是此行为。
- 影响：回放按登记回执号选件（`epl_scores.py:77-81`），被占用即无法以原号发布。现场已有 r2/r3 版本（`replay-entries.md:37-43`），前序弃用版是否占号待核。
- 修复：观测改在 `publish_batch` 落定。回归：错清单弃用后，正确清单同回执号应成功。

**5. P3 · 写入登录兼两个发布身份，且可自行登记受众**
- 位置：`access.psql:20-25` 把登记权给了写入登录，`test_native.py:280` 按"安装名"同授两个发布组，`bulk_publish.py:297-300` 直接按目录行登记；`storage.md:7` 写的是库主登记。
- 触发与结果：目录行的受众或发布方写错，即不可逆地对另一项目可见，也可冒名发布。无正文时仍不能跨受众引用，这点设计有效。现场成员关系待核，无对应测试。
- 修复：登记收回库主，或发布前比对机主批准的登记表。回归：写入登录登记应得 42501。

**6. P3 · 传输暂存无回收条件**
- 位置：`bulk_publish.py:240-249` 只在本组成功后清理（`stage-bulk.cjs:61-72`）；中断重组或丢失确认后，旧组不再被访问。
- 现场：已留 16 块约 74.8 MB（`season-retention.md:38`），原始字节在库权限之外。
- 测试只覆盖成功后清理（`tests/test_shared_history_bulk_publish.py:76-91`）。修复：增加按时限清扫并记入回执。

## 待核与轻微
- `psql-stdio.cjs:27` 的登录白名单含超级用户名。
- `list` 无批次游标参数。
- `published_at` 取插入时刻而非提交时刻。

## 覆盖说明
- **已打开**：设计目录六个文件；`tools/shared_history/` 全部；`shared_history_{reader,increment,fotmob_cache}.py`、`shared_history_alpha_inventory.py` 前 260 行、`epl_scores.py`、`book_history_inputs.py`、`entry_closing_marks.py` 相关段、`restore_legacy_source.py`、`retained_fotmob.py`、`shared_openfootball_consumer.py`；`project_postgres/{sql,backup}.py`、`papersim/{migrations,snapshots}.py`、`store_psycopg.py:100-360`、核心迁移前 140 行；三个相关测试文件；共享方案与交付、保留记录。
- **未覆盖**：其余回放入口；`project_postgres` 的 server、bootstrap、binding、runtime；DSN 校验器正文；试点 SQL；大型读回 JSON 全文。快照无 Git，未做两版差异。未访问任何服务器。
- **测试**：未亲跑，本会话只有读取与检索工具。两次全仓检索超时、结果不全，已改用限定路径重查。

PAL-REVIEW-END
