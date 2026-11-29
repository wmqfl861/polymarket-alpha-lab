# 足球赛程扫描与共享队列

原定时器执行 `football_daily.py scan`。项目入口从既有公开赛程发现、球队资料和原模型生成同一批赛前候选。它维护 `fixture`、`fixture_alias` 以及原消费方读取的 `job` 表，扫描状态和来源缓存在 `scan_state`、`source_cache`。改期时，原版本的未完成任务转为抑制状态，新版本按既有固定时间窗排队。来源返回部分结果时沿用原规则，保留未出现赛事的缺失计数。

使用已登记的业务系统用户、`PAL_PG_DATABASE` 和 `PAL_PG_ROLE`。普通模式取原扫描锁并在事务内锁定共享队列，`--check-database` 只读检查表和既有激活状态，`--preview` 只读执行发现并返回汇总。

```sh
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_scan --check-database
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_scan
```

项目复用已有的原生数据库连接器、球队名称与赛事输入、篮球既有资料校验，以及原足球阵容历史采集。原现场的球队种子资料根为当前业务用户家目录下的 `paper-sim`。扫描对既有激活状态的要求保留，数据库只向扫描进程返回布尔值。已发布的历史模拟、准入和结算沿用各自登记。

下列命令从已发布版本和 FX-50 结构守卫差异还原原件，核对声明，并用两个独立 PostgreSQL 业务库对照原、新扫描。对照同时调用既有消费方的赛前取数 SQL，比较取到的每条队列任务及其版本。公开 API 响应和时钟使用隔离样本，五张数据库表参与逐行核对。`PG_PREFIX` 是本机 PostgreSQL 安装目录，`RECEIPT` 是复核人选择的输出文件。[声明映射](source-map.json) · [原生对照回执](../../../../docs/paper-sim/design/fx-48/2026-11-29-football-scan-native.json)

```sh
PYTHONPATH=.:src python -B -m tools.sports_paper_handoff.fx48.football_scan.verify_source
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" FOOTBALL_SCAN_TRIAL="$RECEIPT" \
  python -B -m pytest -q tools/sports_paper_handoff/fx48/football_scan/compare_native.py
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" python -B -m pytest -q tests/test_sports_paper_football_scan.py
```
