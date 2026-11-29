# 足球模拟准入入口

原定时器执行 `football_learning.py admission`。项目入口先在足篮库的原互斥锁下登记符合条件的前向研究、计算准入状态，把本次变化写入准入历史。随后把评估时间、分类计数、获准和新增获准的范围、研究数写入 `source_cache` 的 `football_learning/admission`。重复执行相同输入时，状态和历史的校验值控制幂等。更新摘要遇到错误时，下一次执行会补写摘要。[原声明目录](source-map.json) · [源码核对](verify_source.py)

从指定检出的 `src` 加载项目入口。运行进程沿用已登记的 `PAL_PG_DATABASE`、`PAL_PG_ROLE` 逻辑名称和原系统用户。项目的共用连接器核对专用 PostgreSQL 服务、Unix 对端和 FX-50 原接管回执。普通业务账户写入准入登记、状态、历史及一项缓存。已有现金、持仓和价格只出现在隔离验收的前后比对中。

```sh
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_admission --check-database
PYTHONPATH="$PWD/src" python -P -B -m polymarket_alpha_lab.papersim.football_admission
```

正式晋级证据沿用原服务的 `PAPERSIM_MANAGED_REPO_ROOT` 选项，默认使用现有主项目目录。它与持有准入状态的足篮库分别绑定。主项目库有实例登记且已有可核实的前向合同时，原评估器在 `REPEATABLE READ READ ONLY` 事务中核对晋级证据。实例登记、合同或原证据缺失时使用原有的具体原因。`--check-database` 从开始即使用只读连接，检查八张业务表、当前角色的相应权限及原主项目实例登记文件是否存在。它只检查后者的存在性。

公开还原和现场完整文件的两处数据根差异已经核对。准入策略的项目根沿用现场默认路径，研究档案从固定检出读取，并按照原件的 SHA-256 验证。原 `football_model` 的默认冷启动数据根只用于其他业务，准入用到的竞赛登记和时间窗与公开原件一致。注册表沿用已发布的球队别名、历史输入、参数和指标。该入口复用篮球研究中已收录的八个相同字段处理函数、缓存写入和项目 PostgreSQL 适配器。[原生对照](../../../../docs/paper-sim/design/fx-48/2026-11-29-football-admission-native.json)

源码核对需要保留的运行层分支对象。下列命令从两个空的原生业务库运行原、新入口各两遍，并对正式证据库设置只读角色，保留已登记的打开连接权限。`PG_PREFIX` 指向含 `bin/initdb` 的本机 PostgreSQL 前缀。回执路径由复核人指定。

```sh
PYTHONPATH=.:src python -m tools.sports_paper_handoff.fx48.football_admission.verify_source
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" ADMISSION_TRIAL_RECEIPT="$PWD/admission-trial.json" \
  python -m pytest -q tools/sports_paper_handoff/fx48/football_admission/compare_native.py
PYTHONPATH=.:src POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES=1 \
  POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX="$PG_PREFIX" python -m pytest -q tests/test_sports_paper_football_admission.py
```
