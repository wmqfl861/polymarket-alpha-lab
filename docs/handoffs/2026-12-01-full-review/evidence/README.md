# 证据目录

被审版本 `e27f6ce6577a2598a1b401859b426e7c87b1b5fe`，增量基线 `2f9bcedd539e28aa3a461ed4c2fe37acdedb35e0`。
所有程序只读；除测试和编译两步外，都只读 git 对象或 GitHub 公开接口，不执行仓库里的代码。输出里没有地址、凭据、邮箱、账户名；分叉的所有者不写。

## 本轮新写的程序

| 程序 | 做什么 | 输出 |
| --- | --- | --- |
| `independent_epl_replay_check.py` | 从公布的逐场文件重算英超回放的全部汇总数；按登记做法重做整周重抽；只用比分从头重建 2025/26 一季的预测 | `independent_epl_replay_check_output.txt` |
| `epl_strategy_diagnostics.py` | 在同一份逐场文件上的十三张探索性补算表：平均概率、校准斜率、联合检验、按分歧分组、入场规则选中了什么、混合权重、差距在哪里、联赛水平平移、对数损失、样本量、按价格分段、含折扣的照抄、反向 | `epl_strategy_diagnostics_output.txt` |
| `opt16_summary_check.py` | 从公布的逐场表重算 OPT-16 的汇总 | `opt16_summary_check_output.txt` |
| `production_model_vs_polymarket.py`（更正时新增） | 仓库 11 月 19 日七联赛对照：先重算它公布的分联赛汇总，再算现役模型对 Polymarket 价格的合并差值、给定市场后的系数、闸门算式选中了什么 | `production_model_vs_polymarket_output.txt` |
| `project_inventory.py` | 全仓库清点；冻结文件是否改动；边界扫描（签名与钱包库、私钥字样、下单字样、非 GET 请求、联网主机名、启动外部程序的位置）；区间内的提交身份 | `project_inventory_output.txt` |
| `collect_local.sh` | 发现所依据的本地事实：区间统计、根规则摘要、暂停记录的全部引用、合约绑定的代码行、三处实现、回放工具评的是什么、被引用的记录 | `local_facts.txt` |

`epl_strategy_diagnostics.py` 和 `production_model_vs_polymarket.py` 的补算表没有事前登记。后者的价格来自公开的价格历史接口，不是可成交的卖一价。前者：价格是发布方的平均收盘赔率按比例归一，不是 Polymarket 的成交价；模型是回放用的研究公式，不是现役模型。读法见 [03 号文件](../03-optimization-report.md) 第 2 节。

## 沿用往轮的程序

| 程序 | 做什么 | 输出 |
| --- | --- | --- |
| `collect_api.sh` | 开场检查（可见性、分支保护、规则集、分叉、引用数、开着的拉取请求、工作流文件）、拉取请求状态、GitHub 对 `main` 的推送记录 | `opening_checks.txt`、`pr_states.tsv`、`main_push_record.tsv` |
| `refs_delta.py` | 全量拉取前后远端引用的变化 | `refs_delta_output.txt` |
| `test_weakening_scan.py` | 区间内测试有没有被删、检查有没有变少、有没有新增跳过标记 | `test_weakening_scan_output.txt` |
| `added_line_sensitive_scan.py` | 区间内新增行的敏感样式扫描（只打印位置和打了码的样式） | `added_line_sensitive_scan_output.txt` |
| `address_occurrence_diff.py` | 两个版本之间公网地址样式的出现次数 | `address_occurrence_diff_output.txt` |
| `published_archives_scan.py` | 区间内新增压缩文件的内容扫描 | `published_archives_scan_output.txt` |
| `make_test_env.sh`、`run_offline_suite.sh`、`run_compile_step.sh`、`junit_compare.py` | 建测试环境、跑离线全量、跑编译步骤、与上一轮逐用例比较 | `offline_suite_results.txt`、`offline_suite.log` |

## 关于测试的两次运行

第一次运行有 20 个用例在准备阶段出错，全部在同一个测试文件里，原因在审计方自己的环境：本地克隆是按需取文件对象的克隆，两个冻结库提交的 16 个文件对象当时不在本地，测试用的临时仓库又没有远端可取。补齐对象后，该文件单独重跑和第二次全量运行都没有失败。两次运行的结果都写在 `offline_suite_results.txt` 里；`offline_suite.log` 是第二次运行的完整日志。

## 没有跑的

本轮公布的三条复算命令（英超回放、OPT-16、故障复盘）都要读研究数据库，审计方没有，所以没有跑；代之以上面三个从公布文件出发的独立重算。原生 PostgreSQL 的那套全量测试没有环境跑。
