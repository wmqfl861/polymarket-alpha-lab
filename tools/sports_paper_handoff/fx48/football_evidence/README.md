# 足球前向证据采集

现有足球 evidence 定时任务执行 `football_learning.py evidence`。同一任务可从指定项目检出的 `src` 启动，使用原业务系统用户以及已登记的 `PAL_PG_DATABASE`、`PAL_PG_ROLE`。项目连接器核对本机 PostgreSQL 对端、业务库和 FX-50 接管回执。

```sh
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_evidence --check-database
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_evidence
```

`--check-database` 在只读会话核对赛程表、来源缓存、七张前向证据表和两个索引。普通运行按原有互斥锁和截止时间执行四项工作。

| 工作 | 原有输入与结果 |
| --- | --- |
| 补全已发布方向 | 从已有的推荐、观察记录读出赛前方向，复核比赛、盘口条件及合约标识，写入 `football_forward_contract`。 |
| 采集收盘盘口 | 从匹配合约的公开盘口取买价、卖价、中间价等摘要，连同时间和来源写入 `football_forward_close`。 |
| 登记赛前预测 | 从赛程、球队资料、阵容新闻和已登记模型生成预测，按原有条件把版本、决定和依据写入 `football_forward_observation`。 |
| 登记赛果 | 复核公开赛况中的比赛身份、终场状态及常规时间比分，把该合约的结算结果写入 `football_forward_result`。 |

任务沿用 `football_forward_work` 的重试时刻和原因，汇总写入 `source_cache` 中的 `football_learning/evidence`。共享声明从项目现有足球准入、篮球公共数据及数据库适配器导入。源码核对从已发布部署版本和 FX-50 的 schema 检查差异还原原入口。[声明映射](source-map.json)

原生对照从相同的 PostgreSQL 模板准备两个独立业务库。原、新入口使用相同的固定比赛、公开盘口响应和观测时刻，各运行两次。逐行核对合约、预测、收盘、赛果、工作进度和摘要，并对比两次命令的完整输出。另验证已占用的互斥锁和缺少业务索引时的结果。收盘、预测和赛果样本均为合成数据。[隔离验收回执](../../../../docs/paper-sim/design/fx-48/2026-11-29-football-evidence-native.json)

源码核对和原生对照需可读取原运行层的 Git 对象。`PG_PREFIX` 为包含 `bin/initdb` 的本机 PostgreSQL 安装目录，`RECEIPT` 为复核人选择的输出文件。

```sh
PYTHONPATH=.:src python -B -m tools.sports_paper_handoff.fx48.football_evidence.verify_source
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" FOOTBALL_EVIDENCE_TRIAL="$RECEIPT" \
  python -B -m pytest -q tools/sports_paper_handoff/fx48/football_evidence/compare_native.py
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" \
  python -B -m pytest -q tests/test_sports_paper_football_evidence.py
```
