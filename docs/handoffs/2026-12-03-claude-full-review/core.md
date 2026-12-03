# 总体工程与 V1 备线分册（固定提交 3b9ead10）

**结论：P0 0，P1 0，P2 1，P3 3。** V1 未激活期间没有默认或意外的真实模型入口。四条发现都是静态阅读得出的逻辑风险，没有一条是已发生的现场事件。未亲跑任何测试。

## 发现

**1. P2｜证据中（代码与单元文件已读，systemd 行为未实跑）｜数据库单元不跟踪 postmaster，掉库后不自愈**
- 位置：`deploy/systemd/user/pal-euro-soccer-db.service:5-11`（`Type=oneshot`、`RemainAfterExit=yes`，无 `Restart=`）；`pal-euro-soccer-study.service:3-4`。两条扫描只用 `connect_managed`：`tools/sports_market_windows/operating.py:60,76,93`、`src/polymarket_alpha_lab/papersim/euro_soccer_study.py:186,211`。
- 触发：postmaster 异常退出，或有人绕过 systemd 直接执行 `scripts/project_database.py down`。
- 结果：单元仍为 active，`Requires=` 视为满足，不会再执行 `up`；扫描每分钟连接失败，直到人工重启单元。
- 影响：前向采集窗口丢失且补不回。按 `DELIVERY_PLAN.md` §95.3，赛历暂停期间研究单元本来就每分钟退出 1，单元状态分不出“来源暂停”和“库不可用”。与上轮 R13-1 相关，但这条是自愈缺口。
- 测试：`tests/` 只引用 study 单元和新闻钩子，db 单元无用例。
- 最小修复：让 db 单元跟踪 postmaster 并在其退出时重启（如 forking 加 PIDFile 加 `Restart=on-failure`），或在 study 单元前置一次可用性检查并给独立退出码。
- 回归：单元键值断言；原生用例“杀掉 postmaster 后下一次触发恢复，或给出专用原因码”。

**2. P3｜证据强｜第一代 CLI 静默丢弃所选预测器和配置项**
- 位置：`src/polymarket_alpha_lab/cli.py:8294`（`_build_default_cycle_config`）、`:2805-2823`（`_apply_json_config`）、`:3091-3096`、`:4404-4482`。
- 触发与结果（预测器）：`--forecast-provider book_imbalance` 从不写入配置，实际按 naive 运行；`llm` 未带令牌同样降为 naive。退出码 0，无提示。
- 触发与结果（配置文件）：`run --config` 中 argparse 默认值非 None 的键永不生效，包括 `forecast_provider`、`paper_execute`、`max_markets_per_cycle`、`scan_limit`、`archive_root`、`repeat_interval_seconds`、`max_iterations`。`prefilter_by_score` 则总是覆盖显式的 `--no-prefilter`，与函数文档“CLI 优先”相反。
- 影响：报告标注的方法与实际不符；方向偏保守，不会多做模拟成交。属冻结遗留线，不影响模拟盘主线。
- 测试：`tests/test_cli.py:1231-1268` 只测 llm 加令牌；`:11624-11843` 的配置用例只用默认为 None 的键。
- 最小修复：冻结期登记为已知缺陷，不改行为；重新启用时对未生效的组合直接报错。
- 回归：每个配置键一条“生效或拒绝”用例。

**3. P3｜证据强｜唯一可达的真实模型通路在第一代 CLI，注释与实现不符**
- 位置：`cli.py:3088-3101`、`:4413-4423`、`:8294-8298`、`:2788`；`src/polymarket_alpha_lab/llm_research_transport.py:132-150,224-231`。
- 触发与结果：`--forecast-provider llm --llm-api-token <值>` 会向外部模型服务逐市场发请求，不经 OD-A、预算或调用审计。
- 注释不符：`run --config` 的 `llm_api_token` 键会从磁盘 JSON 读入令牌，与 `:3089` 的注释和 FX-21 的前提（`docs/handoffs/2026-11-12-audit/03-fix-list.md:502`）矛盾。
- 对照：V1 统一入口是关的。`research_dispatch_cli.py:241-246` 要求显式开关加调用方注入的工厂，`scripts/manage_research_tasks.py:12` 不注入；演示脚本全用合成模型。
- 影响：需人为提供令牌，不算意外入口，但它在“真实模型调用保持关闭”之外。
- 测试：无用例覆盖配置文件带令牌的情形。
- 最小修复：从配置映射中删掉 `llm_api_token`，或更正注释与 FX-21 文字；是否加备线开关由机主定。
- 回归：配置文件含该键时拒绝。

**4. P3｜证据强（配置事实）、中（影响）｜默认“全量”不含工具目录内的测试，编译检查不含 `tools/`**
- 位置：`pyproject.toml:34`（`testpaths = ["tests"]`）；`scripts/verify_local.py:178,187`。
- 触发与结果：`tools/sports_paper_handoff/**/tests/` 下 12 个测试文件不被默认 `pytest` 或 `verify_local.py --full` 收集，`tests/` 内无引用。编译步骤只覆盖 `src tests scripts`。
- 影响：换版依据的两套全量数字不覆盖这部分取价与通知脚本。它们靠 §95.5 所述的单独回归把关，漏跑时门禁发现不了。
- 最小修复：若这些用例可离线，并入 `testpaths`；否则在换版回执里把这一步列为必填并记数。编译步骤加上 `tools`。
- 回归：收集数断言。

## 已核对、未见问题
- **迁移账本**：两套账本都做清单哈希、严格前缀、DDL 与回执同事务，咨询锁各用各的键（`project_postgres/sql.py:129-192`、`server.py:171-187`、`papersim/migrations.py:66-199`）。`migration_compat.py` 只对一条历史迁移做固定替换，源哈希和生效哈希都钉死。
- **只读纸面**：CLI 的库写入全由环境变量显式开启；`--paper-execute` 必须有本地库（`cli.py:2750-2771`）。
- **打包**：`src/` 下唯一的非 .py 数据文件已在 package-data 中声明；kit 只取 HEAD 已提交字节并拒绝脏工作区（`distribution.py:95-154`）。
- **离线默认**：原生用例由 `POLYMARKET_ALPHA_LAB_RUN_NATIVE_*` 显式开启，`verify_local.py:51-63` 会剥离全部同前缀变量。

## 既有安排，不重复计
- kit 清单的 Python 下限仍写 3.11（`distribution.py:254,294`，§84.3 已登记后继）。
- kit 不含 papersim 数据文件和迁移，因为 kit 是 V1 交付物。
- 令牌走命令行（FX-21）。
- 故障无提示渠道（R13-1）。

## 待核
- `tools/pytest_failure_evidence.py:38-46` 的脱敏不处理回溯里的绝对家目录路径；证据文件是否曾随回执发布未核。
- `tests/` 没有根 `conftest.py`，也就没有全局断网夹具；离线性靠各用例自行注入，未逐一验证。

## 覆盖说明
- **实际打开**：
  - 根文件：`pyproject.toml`、`README.md` 前 536 行、`DELIVERY_PLAN.md` 状态板与 §84.3、§95。
  - 入口：`__main__.py`；`cli.py` 的入口、参数、`strategy-cycle`、`run` 与配置段。
  - `project_postgres/`：`bootstrap`、`sql`、`migration_compat`、`server`、`files`、`cli`、`binding`、`research`、`distribution`。
  - `papersim/`：`migrations.py`；`store_psycopg.py` 连接段。
  - V1 抽样：`research_dispatch_cli.py:205-296`、`llm_research_transport.py`。
  - 脚本：`verify_local`、`start_project`、`build_project_bundle`、`project_database`、`manage_research_tasks`；`run_claude_probe_linux.py` 前 1246 行。
  - 部署与工具：`deploy/systemd` 全部四个文件；`tools/pytest_failure_evidence.py` 及其测试；`run_scans.py`、`dispatch_news_iteration.py`。
  - 测试与上轮：`tests/test_phase1_live_surface_guard.py`、`tests/test_cli.py` 两段；上轮完整审核报告。
- **未覆盖**：
  - `cli.py` 其余约 1.4 万行。
  - `project_postgres` 的 `backup*`、`runtime*`。
  - V1 备线其余模块，只做了入口检索：`research_claude_operator`、各 runner 与 store。
  - `README.md` 后半。
  - `database/migrations.lock.json` 的条目数未与目录逐一点数，只确认代码强制两者相等（`sql.py:170-173`）。
  - 现场 systemd 状态与数据库。
- **是否亲跑测试**：否，本次只有只读工具。

PAL-REVIEW-END
