# 证据目录（2026-11-30）

基线 `2fc69b0560b073e05718ea335c05388872756e66`，被审核的 `main` 是 `3412f874680910964edcab761467aa879254c69d`。

脚本都是只读的，不向仓库写入。输出里不含服务器地址、端口、邮箱、机器标识、收件人标识和派生仓库所有者的名字。

| 文件 | 内容 | 怎么得到 |
| --- | --- | --- |
| `opening_checks.txt`、`pr_states.tsv` | 可见性、`main` 的保护、规则集、派生仓库、服务器上的引用数、四个 PR 的状态；写报告前和发布前各读一次 | `bash collect_api.sh <仓库目录> <输出目录>` |
| `refs_delta_output.txt` | 拉取前后全部分支、PR 引用的变化 | `python3 -I refs_delta.py <仓库目录> <拉取前的引用表> <拉取后的引用表> <main 提交>` |
| `local_facts.txt` | 报告引用的本地事实，分九段：范围统计、owner 的原话、评分口径、采集、回放、小额定价和留存、运行层和运行库、本地的全量记录、新文件的关键词和主机名 | `bash collect_local.sh <仓库目录> <输出目录>` |
| `published_recomputation_run.txt` | 本地发布的五条离线复算命令，由审计方在独立工作树里各跑一次 | 见文件里的命令 |
| `source_equivalence_run.txt` | 本地给运行层七个包配的逐声明对照程序，由审计方各跑一次 | 见文件里的命令和说明 |
| `independent_benchmark_check.py`、`independent_benchmark_check_output.txt` | 审计方另写的两种基准复算，加一项对单公司基准的联合检验 | `python3 -I independent_benchmark_check.py <new-five-fixtures.json.gz> <closing-odds.json.gz>`；只用标准库，种子固定 |
| `price_move_decomposition.py`、`price_move_decomposition_output.txt` | 审计方把登记的价格变动分拆成价格移动、入场价差、手续费三项；输入是到 11-29 15:17 UTC 为止发布的四份逐场文件 | `python3 -I price_move_decomposition.py <forward-inputs.json> <europe-inputs.json> <increment-1255.json> <increment-1517.json>`；只用标准库，种子固定 |
| `test_weakening_scan_output.txt` | 测试文件有没有被删、被放宽、被跳过 | `python3 -I test_weakening_scan.py <仓库目录> <基线> <main 提交>` |
| `added_line_sensitive_scan_output.txt` | 新增行里像敏感字符串的命中，只有分类计数 | `python3 -I added_line_sensitive_scan.py <仓库目录> <基线> <main 提交>` |
| `address_occurrence_output.txt` | 像公网地址的字符串在两个提交里的出现次数，不打印值 | `python3 -I address_occurrence_diff.py <仓库目录> <基线> <main 提交>` |
| `published_archives_scan_output.txt` | 这一轮新增的七个原件压缩包里，请求头、凭据字样和公网地址样式的计数 | `python3 -I published_archives_scan.py <仓库目录> <main 提交>` |
| `offline_suite_head.log`、`offline_suite_results.txt` | 审计方自己跑的离线测试：原始输出，和上一轮结果的逐例比较，编译步骤 | `make_test_env.sh` 建环境，`run_offline_suite.sh` 跑测试，`junit_compare.py` 比较，`run_compile_step.sh` 跑编译 |

## 几点说明

- **价格变动的拆分。** 登记的分数是"收盘买一 − 前向卖一 − 两端手续费"。逐场输入里同时有所选方向在前向窗口的双边中间价，所以前向买一等于两倍中间价减卖一。于是登记的分数恒等于"收盘买一 − 前向买一"减去"前向卖一 − 前向买一"再减两端手续费，三项分别是价格移动、入场价差、手续费。"每次都押对方向"的上限，假设另一个方向的盘口是这个方向的镜像、价差在两个窗口之间不变，这时它的价格移动就是绝对值。逐场输入只带所选方向的收盘买一；其中 41 行同时带着另一个方向的报价，程序打印了这些行在两个窗口的价差，都是 1 分，所以在这批数据里买一对买一和中间价对中间价是同一个数。"每 1 个百分点分歧价格移动多少"用不带截距的最小二乘，换一侧作参照时两个变量同时变号，斜率不变。同一场比赛、同一个盘口和模型在几份输入里都出现的，只算一次。
- **两种基准的复算。** 单公司赔率用幂次法去水：求一个指数，使各方向赔率倒数的该次幂之和等于 1。校准斜率和联合检验用逻辑回归的最大似然估计，区间按 ISO 周整块重采样 400 次。程序和本地的 `tools/analysis/sports_market_benchmarks.py` 不共用代码。
- **逐声明对照的运行环境。** 审计方的环境没有装 PostgreSQL 驱动。这七个程序在导入阶段就引用了驱动，审计方放了一个只有一行、没有任何功能的同名替身让导入通过。对照本身只做语法树比较，不连数据库。同一个文件里的原生数据库对照没有跑。
- **敏感字符串扫描。** 19 处命中，审计方逐处看过：9 处是上一轮审核包里审计方自己沙箱的路径，其余 10 处是测试编号、一个服务单元名、通用字段名和合成的测试值。地址类字符串在两个提交里共 4 个不同的值，位置和次数没有变化。
- **`opening_checks.txt` 里的"工作流运行 1 次"。** `main` 上没有工作流文件。那一次是 GitHub 自己的依赖关系图更新，不是项目的 CI。
- **离线测试环境。** 和前三轮相同：Python 3.12，pytest 9.1.1，仓库的 `src` 用路径文件加入，时区数据用操作系统自带的一份，不装仓库的其余依赖，不连数据库。
