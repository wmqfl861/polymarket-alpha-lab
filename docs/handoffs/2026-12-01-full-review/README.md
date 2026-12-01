# 2026-12-01 第十三轮：完整审核与策略优化

应机主 2026-12-01 17:49（北京时间）的要求：完整审核项目；再看策略段和本地做的回测，找可以优化的地方，写详细计划。

- 被审版本：`main` 的 `e27f6ce6577a2598a1b401859b426e7c87b1b5fe`
- 增量基线：`2f9bcedd539e28aa3a461ed4c2fe37acdedb35e0`（上一轮被审版本）
- 结论：**通过**。P0 0，P1 0，P2 4，P3 3
- 审计方只读，没有改项目代码；本分支只新增这一个目录

## 文件

| 文件 | 内容 |
| --- | --- |
| [01-review-report.md](01-review-report.md) | 完整审核报告：项目全貌、上一轮事项的处理、本轮变更、分系统审核、回测专项、七项发现、跨轮未结事项总表、没有覆盖到的地方 |
| [02-remediation-and-next-steps.md](02-remediation-and-next-steps.md) | 四个修复项（FX-72 至 FX-75）、五个决定项（OD-AT 至 OD-AX）、下一轮会看什么 |
| [03-optimization-report.md](03-optimization-report.md) | 策略段优化报告与详细计划：回测说明了什么、审计方的补算、可以优化的地方、分阶段计划（OPT-17 至 OPT-21）、停止线、算过了不建议再做的事、日历、给机主的三个选择 |
| `04-local-agent-prompt.md` | 给本地 agent 的提示词（在交付提交之后的下一个提交里） |
| [evidence/](evidence/README.md) | 证据：程序、输出、测试结果 |
| `MANIFEST.sha256`、`MANIFEST.json` | 本目录各文件的校验值 |

## 最要紧的三件事

1. **策略的前提没有证据，本轮回测也没有检验它。** 审计方在公布的逐场文件上补算：给定收盘价后模型不再提供信息；照抄闸门算式选出的押注，规则自称每份赚 8.6 美分，实际每份亏 4 到 5 美分。补算是探索性的，对象是研究公式和收盘赔率；现役模型是不是这样，仓库里没有这样的计算。03 号文件的阶段一、二用一到两周回答这个问题。
2. **需要机主本人决定的有三件**，其中苏超新闻摘录范围要在 12 月 7 日 00:00 UTC 之前（02 号文件第 2 节）。
3. **赛历来源一旦被拒绝，五联赛研究会永久停下且没有恢复入口**（R13-1，FX-72）。

## 怎样核对这个包

`MANIFEST.sha256` 每行是"SHA-256 路径"，路径相对仓库根。校验读 git 对象：

```bash
git cat-file blob <交付提交>:docs/handoffs/2026-12-01-full-review/MANIFEST.sha256 | while read -r sum path; do
  test "$(git cat-file blob <交付提交>:"$path" | sha256sum | cut -d' ' -f1)" = "$sum" || echo "MISMATCH $path"
done
```

完整的校验和合入脚本在 `04-local-agent-prompt.md` 第 3、5 节。

## 怎样复跑审计方的程序

四个程序只用 Python 标准库，只读 git 对象，不执行仓库里的任何代码。在任何有完整克隆的机器上：

```bash
python3 -I evidence/independent_epl_replay_check.py <仓库目录> e27f6ce6577a2598a1b401859b426e7c87b1b5fe
python3 -I evidence/epl_strategy_diagnostics.py    <仓库目录> e27f6ce6577a2598a1b401859b426e7c87b1b5fe
python3 -I evidence/opt16_summary_check.py         <仓库目录> e27f6ce6577a2598a1b401859b426e7c87b1b5fe
python3 -I evidence/project_inventory.py           <仓库目录> 2f9bcedd539e28aa3a461ed4c2fe37acdedb35e0 e27f6ce6577a2598a1b401859b426e7c87b1b5fe
```

输出应与 `evidence/` 下同名的 `_output.txt` 一致。

## 写法说明

仓库是公开的。本包按"任何人都能读到"来写：不含服务器地址、端口、凭据、邮箱、机器标识、收件人标识；分叉只写是否公开和最后推送时间。
