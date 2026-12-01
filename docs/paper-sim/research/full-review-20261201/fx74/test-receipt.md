# FX-74 单场大小球与五五兑付定向测试回执

2026-12-01，从本地干净克隆检出 `20d8d9d3109c2296cd1a196ee528ee10445a09d7`，逐组运行下列用例。扫描实现位于 `c655efd94fd8089c4f25b225692b9e4aa3480eb7`，五五兑付实现位于 `a8d38e38004bb03e2e7fd11ebfde50616f46139e`。运行器核对了 HEAD、检出状态和被导入模块的位置。三组共用 Python 3.12.3、pytest 9.1.1。原生用例使用 PostgreSQL 18.6，在隔离测试目录创建专用库，结束后停止并删除。

## 固定提交的实际结果

下表取自本次 pytest 的 JUnit 用例明细与进程退出码。起止时刻为 UTC，耗时包括 pytest 启动与生成结果文件。

| 测试范围 | 开始 | 结束 | 耗时（秒） | 通过 | 跳过 | 失败 | 错误 | 退出码 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PostgreSQL 结算、迁移与优化登记三个模块 | 14:58:04 | 14:59:49 | 104.78 | 90 | 0 | 0 | 0 | 0 |
| 离线五五兑付、评估 F 和延迟导入三个模块 | 14:59:49 | 15:02:00 | 131.24 | 368 | 0 | 0 | 0 | 0 |
| 单场合约原件的准备与收盘窗口 | 15:02:00 | 15:02:05 | 4.83 | 1 | 0 | 0 | 0 | 0 |

| 用例 | 执行结果 | 核对内容 |
| --- | --- | --- |
| `test_sealed_named_total_binds_over_and_under_in_preparation_and_close_window` | 1 项通过 | 读入 12-01 的英超单场 Gamma 原件，解压后 SHA-256 为 `02630b3b4cb2a7b5fe9c918e409b3403a54958770da5a5b17af3775834964acf`。准备程序、收盘窗口与扫描依据该原件核对 Over 和 Under 的实际代币。 |
| `test_fx74_registered_split_pays_half_the_held_shares` | YES、NO 两个参数分别通过 | 已正式五五兑付的构造原件中，Under 排在 Over 前。Over 持仓 25.01 份，收款 12.505，扣除入场费 0.11 后净盈亏 +2.395。Under 持仓 19.99 份，收款 9.995，扣除入场费 0.11 后净盈亏 −2.115。 |
| `test_fx74_split_terminal_snapshot_books_one_cash_leg_per_held_token[direct_body]` | 原生通过 | 以直接封存的 Gamma 正文核实市场、双向代币及最终兑付。两笔入场在数据库各有一笔对应收款。 |
| `test_fx74_split_terminal_snapshot_books_one_cash_leg_per_held_token[operating_receipt]` | 原生通过 | 通过现行研究采集使用的独立 HTTP 回执核对正文与收件时刻。同一终态在两次登记间复用，重跑结算新增 0 笔。 |

两种原生参数各自验证了四个拒绝例。市场仍在交易、代币与入场不符、条件与入场不符、两方兑付为 0.499 与 0.501 时，数据库中的赛果记录数都保持为零。随后录入正式五五终态，查表读回两笔结算的分类均为 `SPLIT`、胜负为空，唯一 `SETTLE_SPLIT` 收款分别为 12.505 与 9.995。五五兑付采用构造的终态原件，真实取价的双侧候选另见 [现场回执](receipt.json)。

## 早一轮运行

- 在本回执前的工作区上，离线三模块的 pytest 终端输出为 `368 passed in 101.73s`。原生三个模块扩围后的首次输出为 `1 failed, 85 passed, 4 errors in 78.83s`。失败的断言仍写六个迁移，四个准备错误均由临时启动器缺少项目 PostgreSQL 运行时目录引起。
- 现金保护测试随后精确核对七个迁移和第七项文件名，保留原来的数据库权限与禁止改写检查。启动器补齐 PG 运行时目录后，同组输出为 `90 passed in 94.67s`。早两组的逐例 XML 和绝对起止时刻没有留存。上表在已提交的源码上独立重跑并读取了逐例结果。
- 另一次 14:18 UTC 的混合定向运行没有测试专用 owner 夹具，FX-72 的 1 项通过，FX-74 的 2 项原生参数被跳过。上表的原生 90 项均已执行。

## 复跑

从上述提交的仓库根目录用项目 Python 运行。原生三模块要求测试启动器提供一次性本地 PostgreSQL 18 专用库及项目认可的原生运行时。以下环境检查可在缺少原生夹具时使复跑立即退出，且不输出连接内容。

```bash
set -eu
test "$(git rev-parse HEAD)" = 20d8d9d3109c2296cd1a196ee528ee10445a09d7
test "${POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES:-}" = 1
test -n "${PAPERSIM_NATIVE_MANAGED_OWNER_DSN:-}"
test -x "${POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX:?}/bin/postgres"
python -m pytest -q --tb=short \
  tests/test_papersim_settle_store_native.py \
  tests/test_papersim_mo2_migrations.py \
  tests/test_papersim_optimize_registry_native.py
```

离线与单场合约可在普通项目测试环境执行。

```bash
python -m pytest -q --tb=short \
  tests/test_papersim_split_settlement.py \
  tests/test_papersim_evaluation_f.py \
  tests/test_init_lazy_imports.py
python -m pytest -q --tb=short \
  tests/test_papersim_named_soccer_total.py::test_sealed_named_total_binds_over_and_under_in_preparation_and_close_window
```
