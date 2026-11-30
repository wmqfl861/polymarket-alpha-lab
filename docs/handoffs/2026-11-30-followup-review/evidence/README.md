# evidence

这一轮审核依据的脚本和它们的输出。脚本都是审计方自己写的，只读：读 git 对象、调 GitHub 的只读接口、执行测试和本地已经发布的复算命令，不改仓库里任何被跟踪的文件。

基线 `3412f874680910964edcab761467aa879254c69d`，被审核的 `main` 是 `3c078d5ae6adba246f0f8c445f1b9025dac039e2`。

## 开头三查和远端

| 文件 | 内容 |
| --- | --- |
| `collect_api.sh` | 可见性、`main` 的保护、规则集、派生仓库、远端引用数、开着的 PR、工作流文件；GitHub 自己记录的 `main` 推送时间 |
| `opening_checks.txt` | 上面脚本的输出，每查一次追加一段；最后一段是 `main` 收到新提交之后查的 |
| `pr_states.tsv` | 四个 PR 的状态 |
| `main_push_record.tsv` | GitHub 收到 `main` 每次推送的时间、推送前后的提交。用来核对"登记先于取数"，也用来给最后四个提交定时间。不含操作者的名字 |
| `refs_delta.py`、`refs_delta_output.txt` | 完整拉取前后两份引用清单的比较：只有 `main` 动了 |

## 本地事实

| 文件 | 内容 |
| --- | --- |
| `collect_local.sh` | 从 git 对象重新得到报告里引用的本地事实，分五段：A 范围和没有改动的文件；B owner 的答复和根规则的相关条文；C 测试那条发现的依据；D 新闻迭代的提交内容；E 上一轮各条在库里的记录 |
| `local_facts.txt` | 它的输出 |

## 审计方自己跑的测试

环境和前几轮相同：Python 3.12.3，pytest 9.1.1，不能装包，没有数据库驱动；环境变量照仓库的 `scripts/verify_local.py`。

| 文件 | 内容 |
| --- | --- |
| `make_test_env.sh`、`run_offline_suite.sh`、`run_offline_suite_args.sh`、`run_compile_step.sh` | 搭环境、跑全量、带附加参数跑全量、编译一步 |
| `offline_suite_as_is.log` | 照仓库默认命令跑的那一遍：三个测试文件导入失败，收集阶段中止，退出码 2 |
| `offline_suite_continue.log` | 加 `--continue-on-collection-errors` 再跑的一遍：1 项失败，44,760 项通过，584 项跳过，3 个收集错误 |
| `junit_compare.py` | 两份 JUnit 结果逐用例比较 |
| `offline_suite_results.txt` | 汇总：两遍的起止时间和退出码；和上一轮 `3412f874` 的结果逐用例比较；和本地 `94a046f4` 离线回执的对账；失败的守卫用例单独跑的输出；三个导入失败的文件在一个只有两个异常名的驱动替身下的结果；编译一步 |

替身放在仓库之外，全文印在 `offline_suite_results.txt` 第 6 段。它只用来确认"除了导入那一行，这三个文件的 33 项用例本身是通过的"，不改变第 1、2 段的结论。

## 本地发布的复算命令

| 文件 | 内容 |
| --- | --- |
| `run_published_recomputations.sh` | 照各个 README 的原文执行 FX-62、OPT-13、OPT-12、OPT-5 和新闻迭代先导研究的复算命令，输出放在检出之外 |
| `published_recomputation_run.txt` | 它的输出。四组比较都是逐字节相同。需要研究库的两条命令没有跑，文件里写明了 |

审计环境里的系统 Python 是 3.13.18，NumPy 是 2.5.3，和本地写明的 3.12.3、2.4.6 不同，结果仍然逐字节相同。

## 审计方另写的重算程序

四个程序都只用标准库，和仓库的代码没有共用部分。前三个带上发布的结果文件作参数时，会把算出来的每个数和发布的数逐个比较，打印比较了多少个数、最大相差多少。

| 文件 | 重算什么 | 比较结果 |
| --- | --- | --- |
| `independent_midpoint_check.py`、`_output.txt` | FX-62：四个合并组的场数、中间价移动、两个半价差、两端手续费、入场成本、旧净变动、分歧斜率，以及模型和市场中间价各自的 Brier | 40 个数，最大相差 1.4e-17 |
| `independent_replay_candidate_check.py`、`_output.txt` | OPT-5：合并和分联赛的三个 Brier、差距缩小比例、三家各三个校准斜率、两个模型各三个联合系数 | 35 个数，最大相差 2.9e-15 |
| `independent_market_history_check.py`、`_output.txt` | OPT-13：60 个价位档的方向数、场数、均价、Yes 率、净收益，前半季选档，6 个校准斜率。OPT-12：严格交集，8 组的校准斜率、联合系数、差值、超过成本的方向数、机械模拟的方向数、场数和收益 | 361 个数，最大相差 6.9e-09；84 个数，最大相差 7.4e-11 |
| `news_layer_magnitude.py`、`_output.txt` | 阵容层把概率改了多少，和基线离市场多远相比；输入是先导研究程序自己生成的逐场表 | 不对应发布的数字 |

发布的结果保留十位小数，所以第三行的差在 1e-9 上下。区间是审计方用自己的随机种子和抽样次数重做的，和发布的区间不逐位相同，结论一致，输出里并排可见。

`independent_market_history_check_output.txt` 的 D 段是审计方用在 `03-optimization-opinions.md` 里的描述性数字，不属于登记的两项研究。

## 扫描

| 文件 | 内容 |
| --- | --- |
| `test_weakening_scan.py`、`_output.txt` | 范围内测试文件的比较：新增 29 个文件、146 个测试函数；改动 1 个文件，函数数不变；没有删除的测试、减少的断言、新增的跳过标记 |
| `address_occurrence_diff.py`、`address_occurrence_output.txt` | 形如公网地址的字符串在两个提交上的出现次数：没有新增 |
| `added_line_sensitive_scan.py`、`_output.txt` | 新增行里形如地址、邮箱、凭据、收件人标识、带用户名路径的字符串。只发布计数和分类说明：25 处命中都读过，没有一处是真实的地址、凭据或个人标识 |
| `published_archives_scan.py`、`_output.txt` | 范围内新增的 9 个压缩文件，解压后数凭据类字样、公网地址形态、邮箱形态：都是 0 |

## 审核期间到达的那个提交

| 文件 | 内容 |
| --- | --- |
| `later_commit_check.sh`、`later_commit_check_output.txt` | 对 `131a0bd1` 的补充核对：它改了哪些文件；在它上面只做收集的结果、守卫用例的结果、它自己新增的测试；它发布的两条复算命令；敏感字符串、压缩文件和测试的扫描。它不在这一轮的范围之内 |

## 复跑

```bash
bash collect_api.sh <仓库目录> <输出目录>
bash collect_local.sh <仓库目录> <输出目录>
bash run_published_recomputations.sh <被审核提交的检出> <临时目录>
python3 -I independent_midpoint_check.py <临时目录>/fx62_sample.json <检出>/docs/paper-sim/research/phase-zero-20261128/fx62/scores.json
python3 -I independent_replay_candidate_check.py <检出>/docs/paper-sim/research/phase-zero-20261128/opt5/predictions.json.gz <检出>/docs/paper-sim/research/phase-zero-20261128/opt5/comparison.json
python3 -I independent_market_history_check.py <检出>/docs/paper-sim/research/market-self-check-20261130/directions.json.gz <同目录>/opt13.json <同目录>/opt12.json
python3 -I news_layer_magnitude.py <临时目录>/pilot/football/matches.csv
```

测试日志和几份输出里出现的 `/home/claude/…` 是审计方沙箱里的路径，不是项目的机器。
