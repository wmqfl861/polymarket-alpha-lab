# FX-48 足篮运行层回归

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
