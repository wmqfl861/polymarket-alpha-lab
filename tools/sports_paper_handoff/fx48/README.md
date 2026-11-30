# FX-48 足篮运行层回归

## 仓内源码回归

运行层历史套件共 136 项。20 份原测试模块的 SHA-256 均与登记相符。90 项含七个项目包或人民币模拟账本的业务断言。其中 83 项在普通 pytest 中沿用原用例名称，另 7 项覆盖混合用例中的项目行为。大学篮球的同一美东日、前一日和满两日分别验证，合计 92 个 pytest 用例。其余 43 项是个人提醒、候选消息和工作线程的测试，另有 3 项是个人格式化测试。每个历史用例的对应关系和每项离线跳过的原因可查阅回执。[原件校验值](test-files.json) · [逐项回执](../../../docs/paper-sim/design/fx-48/2026-11-30-source-runtime-regressions.json)

首次原生运行中，4 项 NBA 回归触发同一个错误。结算代码在没有变体名称的历史回放模块里读取 `VARIANT_NAMES`。结算现在直接复用篮球扫描建模时使用的变体名称。另外两项分别修复了测试中的受管数据库发现和结算时钟。提交 `5bf68a9d` 在 Python 3.12.3、pytest 9.1.1 下的结果如下。

| 专项测试环境 | 收集 | 通过 | 跳过 | 失败 | 错误 | 退出码 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 离线，未提供 PostgreSQL 软件目录 | 92 | 54 | 38 | 0 | 0 | 0 |
| 一次性原生 PostgreSQL 18 | 92 | 92 | 0 | 0 | 0 | 0 |

从仓库根目录运行。原生一组的 `PG_PREFIX` 指向含 `bin/postgres` 的 PostgreSQL 18 软件目录。夹具会创建独立的临时集群。

```bash
cases=(
  tests/sports_runtime
  tests/test_papersim_sports_paper_pricing.py::test_displayed_price_keeps_every_other_gate
  tests/test_sports_paper_cny_portfolio.py::test_win_loss_refund_and_half_payout_use_original_contract
)
env -u POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES -u POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX \
  PYTHONPATH=.:src python -m pytest -q "${cases[@]}"
POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" \
  PYTHONPATH=.:src python -m pytest -q "${cases[@]}"
PYTHONPATH=.:src python -m tools.sports_paper_handoff.fx48.verify_source_imports
```

导入检查读回固定时刻采集的足球、篮球、赛历和数据库依赖，以及七个入口、变体名称和人民币账本的加载路径。15 项均在仓库 `src/` 下。检查还扫描了 3,411 个默认测试目录内的 Python 文件和 83 个采集及运行层 Python 文件，对历史平铺模块和运行目录的引用为 0。历史对照还原程序及其证据另有归档。[检查程序](verify_source_imports.py)

## 历史套件

11 月 27 日两个原始日志都列出同样的 22 个失败用例。基线有 102 项通过，候选有 111 项通过，两边各有 2 项按现有条件跳过。重新运行了留存的 20 个测试模块，其中 21 个失败需要把模拟投递替身挂到工作线程实际调用的函数上，另一个需要在计划定时任务中核对首次阵容采集。该用例仍核对两次扫描、首次采集和随后无新增采集、原始阵容与时间，以及下游的正式模拟决策。用例中的工作线程启动映射到同一个单元选择函数，实际工作线程由用例按原顺序直接运行。[逐项结果](../../../docs/paper-sim/design/fx-48/2026-11-28-runtime-suite.json)

| 运行镜像与断言 | 通过 | 既有条件跳过 | 失败 | 错误 |
| --- | ---: | ---: | ---: | ---: |
| 11 月 27 日的候选镜像，修正替身和阵容入口 | 134 | 2 | 0 | 0 |
| 11 月 28 日的部署镜像，同一套断言 | 132 | 2 | 2 | 0 |
| 11 月 28 日的部署镜像，完整报价预期含新增容量证据 | 134 | 2 | 0 | 0 |

后两次运行使用同一价格记录实现 `c07e7296`。两个新失败都发生在比较完整报价时。测试夹具提供的模拟报价没有快照，FX-57 会写入 `best_ask_coverage = {"status": "unknown", "reason": "missing_snapshot"}`。部署版的期望报价加上这个精确值；原有的报价字段、资金优先序、模拟金额和余额断言继续逐项生效。两项原有的格式化集成用例各依赖一个本地可选安装，本次两个对应环境均缺失。[部署版完整差异](deployed-coverage.patch)

11 月 27 日的候选日志记有 135 项，留存文件复跑收集到 136 项。留存的卖一测试文件最后一次写入晚于该日志，原日志只逐项列出失败。上表的历史对照逐个使用日志里的 22 个失败 ID。[公共差异](runtime-tests.patch) · [20 份测试的原始及还原后校验值](test-files.json)

## 普通 pytest 中的小额模拟准入回归

普通测试已收集现场套件的 7 个卖一价准入用例。它们使用仓内模拟定价模块，把三个不同挂量与排列的卖盘逐一同现行研究闸门对照，核对完整判定、执行优势、概率折减后的优势、最差变体优势和变体间距。覆盖手续费、风险状态、无新闻与价格窗口外等情形。运行只需项目测试环境，输入均为合成盘口。

```sh
python -m pytest -q -k test_displayed_price_keeps_every_other_gate
```

专项复跑也复用这一组断言，并以其选定版本实际还原的定价模块执行。11 月 29 日离线实测，仓内定价模块的 16 项与已部署版本还原后复用的 7 项共 23 项通过、0 项跳过、0 项失败。完整现场套件的 134 项通过、2 项按原条件跳过仍见上表。[普通测试](../../../tests/test_papersim_sports_paper_pricing.py) · [专项入口](../tests/test_sports_best_ask.py)

## 在持有现场测试原件的检出复跑

需要固定的 20 份测试原件、对应日期的完整运行镜像、既有研究归档、项目测试环境和本地 PostgreSQL。以下命令从项目根目录执行，分别将三个环境变量指向原件目录、原件中引用的脚本位置、待测镜像的脚本目录。已有两个可选格式化环境时，原用例会执行各自的纯文本检查。本工具将测试复制到临时目录，按文件校验，应用完整差异，再核对全部 20 个生成文件的 SHA-256。只有测试中原本固定的脚本目录按传入的镜像路径改写。

```bash
env -i PATH="$PATH" LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  PYTHONPATH="$PWD/src" .venv/bin/python tools/sports_paper_handoff/fx48/run_suite.py \
  --release 2026-11-28-deployed --original-tests "$RUNTIME_ORIGINAL_TESTS" \
  --original-runtime-path "$RUNTIME_ORIGINAL_SCRIPTS" --runtime-scripts "$RUNTIME_TEST_SCRIPTS"
```

复跑 11 月 27 日镜像时，指定该镜像的脚本目录及 `--release 2026-11-27`。运行器只允许测试的临时数据库进程和原用例的纯文本格式化检查。历史测试原件及两种完整现场镜像由本机保管。仓内另有可从固定 Git 底本还原的公开价格适配器和专项用例。[价格与原文专项复跑](../fx57_deployed/README.md)

## 11 月 29 日接管后的运行版本

上面的命令也支持 `--release 2026-11-29-schema-managed`。使用相同的 20 份测试原件和接管后的运行脚本目录。首次运行前需准备原夹具约定的临时目录 `~/test-sandbox/tmp`。运行器先核对八个已安装业务文件的完整摘要，再逐个在本次新建的 PostgreSQL 测试集群中置备结构。它使用接管演练的 PostgreSQL 18 视图定义，核对全部 33 个业务表所在结构的登记指纹。三组研究夹具还原其原有的隔离条件，以便检查研究入口会不会创建模拟账表。六份含夹具改动的测试模块均比对文件摘要及每个测试函数的语法树，含装饰器和断言。[夹具差异](managed-fixtures.patch) · [六份文件的校验值](managed-fixtures-sha256.json)

实测收集到相同的 136 个测试 ID。首次对所有模块统一置备 33 表，131 项通过、2 项原有条件跳过，3 项因研究夹具原先要求模拟账表不存在而失败。恢复这三组研究夹具并采用原登记的视图解析结果后，134 项通过，仍为相同的 2 项按原条件跳过。另在完整结构中预先写入一个合成账户和一笔持仓，实际执行职业篮球前向采集、大学篮球前向采集和篮球关注推荐，逐行内容、事务版本与结构指纹均保持一致。[逐次结果和逐个测试 ID](../../../docs/paper-sim/design/fx-50/2026-11-29-business-runtime-regression.json)
## 11 月 22 日固定足球窗口的只读查阅

保留标签 `evidence/fx48-legacy-integrity-20261126` 指向 `7f73a3e5e2cf1519ee1b18104950eabacaf3be26`。从仓库根目录运行以下命令可以在新建的目录中还原该提交的加载器、两份固定源码和公开合成样例。还原器按提交读取四个 Git 对象并分别核对 SHA-256。加载器在实际查阅时再次检查两份组件的长度和 SHA-256，然后编译刚核验的字节。

```sh
python3 tools/sports_paper_handoff/fx48/legacy_profile.py /path/to/new-review-directory
PYTHONPATH=.:src python3 -m tools.sports_paper_handoff.fx48.rehearse_legacy_profile
```

第二条命令在临时目录通过正常入口 `football_legacy.review` 分别查阅五场的 T−90 和 T−30，每个窗口核对开窗前、开窗时、窗口结束、开球四个时刻。T−30 窗末恰好是开球。公开合成样例在 12:02 UTC 得到 `qualified`，在 12:07 UTC 得到 `clob_book_stale`。原来具有读取权限的操作员还可以对同一命令提供 `--historical-baseline` 和 `--eredivisie-xg`，分别指向留存的早盘原件目录和荷甲原件。本次用这两项读到了四份与公开源码固定 SHA 相符的真实早盘原件，五场取得对应的历史模型输入。[现场与离线回执](../../../docs/paper-sim/design/fx-48/2026-11-29-historical-window-profile.json)

正常业务绑定需要将 `PAL_LEGACY_RUNNER` 指向还原目录中 `legacy/window_runner.py` 的绝对路径，将 `PAL_LEGACY_WINDOW_DIR` 指向当初的分场数据根，将 `PAL_LEGACY_BASELINE_DIR` 指向早盘原件目录。只有荷甲基准模型读取还需 `PAL_LEGACY_EREDIVISIE_XG`。这些都是业务数据路径。现场旧两份源码只用于静态差异检查。加载器的九个查阅函数和普通分派 `football_daily.fetch_review` 的语法树均与保留版本一致。读取分场输入和早盘模型的两个函数在替换三种数据根表达式后，语法树也一致。

现存业务库保留五场十窗的十条结果，原因都是 `legacy_evidence_incomplete`。原分场数据目录已经缺失。所查留存中未找到十个固定分场模型及盘口原件，也未找到十窗的 `window-assessment.json`。正式查阅若要按原输入重算，仍需从历史备份补回并核定这批原件。在这之前，现场回执分别记录旧结果读回、真实早盘输入和离线合成样例。部署状态为候选已演练。

在原业务库的只读事务中，可用下面的查询复核这十条既有结果。

```sql
SELECT f.legacy_id, j.stage, j.detail #>> '{pregame_review,reason_code}' AS reason
FROM football_notify.fixture AS f
JOIN football_notify.job AS j ON (j.fixture_key, j.revision) = (f.id, f.revision)
WHERE f.legacy_id IN ('5781804', '5795521', '5802993', '5802994', '5868133')
  AND (f.kickoff AT TIME ZONE 'UTC')::date = DATE '2026-11-22'
  AND j.stage IN ('t90', 't30')
ORDER BY f.legacy_id, j.stage;
```


## 从独立检出运行每日篮球研究

原分派 `sports_runtime.py basketball-study` 的研究、缓存、互斥锁及逐日写入已收进 `src/polymarket_alpha_lab/papersim/basketball_study/`。运行时从这一检出读取登记的 NBA 和欧洲篮球归档及 `tools/wp_nba_validate.py`。普通导入支持只装项目基本依赖的环境，连接数据库时需要 PostgreSQL 可选依赖和支持 `require_auth` 的 libpq 16 或以上。部署时须用原业务绑定向该进程提供 `PAL_PG_DATABASE` 和 `PAL_PG_ROLE`，再从完整 Git 检出运行。

```sh
PYTHONPATH="$PWD/src" python -m polymarket_alpha_lab.papersim.basketball_study --check-database
PYTHONPATH="$PWD/src" python -m polymarket_alpha_lab.papersim.basketball_study
```

第一条命令从打开连接起使用只读事务，核对身份、两张业务表以及普通角色在这两张表上所需的查询、插入和更新权限。第二条从原库读取 `source_cache` 的 `basketball/1`，沿用 `basketball_daily_study` 与两份缓存（`basketball/1`、`basketball/study`）的原有键和更新逻辑。

连接由现有的 `papersim.store_psycopg` 适配器建立，范围是第 91.5 节批准的足篮原生库。它向当前操作系统用户的 systemd 查询原篮球服务所依赖的固定数据库单元，核对主进程、数据目录和私有套接字目录的属主及文件身份，用项目唯一的 DSN 校验器核验推导出的本地连接。客户端要求对端属主匹配，使用本机 peer 认证。连接之后再次核对 Linux 套接字实际对端的 PID 与 UID、systemd 主进程、两端的 Unix 通道、实际监听状态、目录、库名及角色。当前角色必须拥有 FX-50 接管时创建的台账命名空间和表，读取的原始基线回执还须匹配登记的四个身份字段和原始登记时间。全部通过后才设置业务查询路径并执行日常研究。应用拒绝环境中的 libpq 覆盖项。入口对连接或研究异常只报告类型。

复核需有项目的开发与 PostgreSQL 依赖，以及保留分支 `handoff/sports-runtime-20261123` 的 Git 对象。程序在临时目录还原 11 月 28 日发布源码和 11 月 29 日结构检查差异。它逐文件核对原始 SHA-256，逐项比对九个模块收录的声明。原入口的局部导入改指包内模块，欧洲归档的 ZIP 成员读取显式指定文件名和只读模式，四个数据库公共定义复用已有模块。模型输入、参数和版本沿用原文。JSON 类型包装由共用数据库适配器提供。[来源与声明](basketball_study/source-map.json)

```sh
python -m pytest -q tests/test_sports_paper_basketball_study.py
env -i PATH="$PATH" HOME=/nonexistent LC_ALL=C.UTF-8 PYTHONPATH=.:src PYTHONDONTWRITEBYTECODE=1 \
  "$VIRTUAL_ENV/bin/python" -m tools.sports_paper_handoff.fx48.basketball_study.verify_native --pg-bin "$PG_BIN"
```

原入口和检出入口在不同的一次性库里各运行两遍。两边从原始 ESPN 字节读入同一份 12 场赛程，用各自的正常研究和 SQL 调用完成日研究。其他公开响应模拟缺失，数据库与来源时钟固定。两边得到相同的 210 场 NBA 历史、86 场市场记录与 9 个欧洲赛事的研究范围。完整报告、两份缓存和命令输出一致，同一份报告的行版本在重复运行后保持原值。另一个临时 postmaster 上放入同名库、相同角色和相同台账行，检出入口拒绝该实例。锁冲突、错误库、台账所有者和登记时间不符也有独立读回。

11 月 29 日只读核对确认，现场原篮球定时器实际触发的业务服务仍依赖登记的数据库单元，主进程、目录身份、套接字权限均可由系统独立定位。现场检出、绑定的读回、切换和自然研究写入仍待部署时确认。[原生对照和现场元数据回执](../../../docs/paper-sim/design/fx-48/2026-11-29-basketball-study-native.json)
