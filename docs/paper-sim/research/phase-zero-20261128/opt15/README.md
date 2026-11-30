# OPT-15 回放开发集

五个联赛共保留 2023/24 先行季的 1,465 场和 2024/25 开发季的 1,427 场 90 分钟完赛记录。挪超对应 2023、2024 自然年。使用原有球队名称映射核对日期、主客与终场比分后，1,082 场有完整的 Bet365 主、平、客收盘赔率。这是可供候选回放的赔率样本数，各候选可评分的场数还取决于其赛前输入。[开发集](development.json.gz) · [覆盖表](coverage.json)

| 联赛 | 先行季场数 | 开发季场数 | 有三向收盘价且同场 | 日期或队名未匹配 | 同场但收盘价为空 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 葡超 | 306 | 306 | 306 | 0 | 0 |
| 苏超 | 228 | 228 | 228 | 0 | 0 |
| 比甲 | 312 | 312 | 276 | 36 | 0 |
| 挪超 | 240 | 240 | 0 | 30 | 210 |
| 土超 | 379 | 341 | 272 | 69 | 0 |
| 合计 | 1,465 | 1,427 | 1,082 | 135 | 210 |

五份 CSV 都列有 `B365CH`、`B365CD` 和 `B365CA`。挪超 2024 年的 242 行中，三列各自的非空行数都是 0。该赛季的 Bet365 比较样本为零。其余四个联赛的源文件所有赛季行都有完整的三向收盘价。日期或队名未匹配的 135 场保留原始缺口。比分不符、重复歧义、无效赔率和缺列的计数均为 0。[逐联赛、逐字段计数](coverage.json)

事前登记和两条历史台账于 2026-11-30 09:21:54 UTC 记录在 `main` 的 `1adc014ecab6391ad14a50e6520d2cfa8ca1ec0e`。十份原有赛历和挪超多季 CSV 复用同一批登记过的研究库原件。其余四份 Football-Data.co.uk CSV 在 09:28:28 至 09:28:32 UTC 收到，HTTP 状态均为 200。原件与回执在各自提交的研究库事务中保存，开发集只从已提交的原件和回执读取。来源清单列出每份的 URL、字节数、接收时刻和两项哈希。[事前登记](protocol.md) · [候选台账](holdout-ledger.jsonl) · [来源清单](sources.json)

台账的两行均源于已经公布的 1,098 场评估，共用完整的原始精度。历史结果没有开发季分数。本次新增候选及新增留出季评估均为 0。开发集成立后，新候选须通过事前登记的三项目标，冻结开发集分数和候选哈希，登记留出季评估后运行一次。[已有两次评分原件](../opt5/comparison.json) · [留出季台账检查](../../../../../tools/historical_replay/football_holdout_ledger.py)

从仓库根目录运行，只读重建会逐份核对 15 份已提交原文及回执。第一项核对来源表，已归档 URL 从研究库读取。第二项比较开发集和覆盖表。第三项将台账与已发布版本按字节比较，检查追加记录。

```bash
set -euo pipefail
export PYTHONPATH=src
evidence=docs/paper-sim/research/phase-zero-20261128/opt15
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
python3 -m tools.historical_replay.football_development_set source-register "$RESEARCH_CHECKOUT" | cmp - "$evidence/sources.json"
python3 -m tools.historical_replay.football_development_set replay "$RESEARCH_CHECKOUT" --corpus "$scratch/development.json.gz" | cmp - "$evidence/coverage.json"
cmp "$scratch/development.json.gz" "$evidence/development.json.gz"
git show "1adc014ecab6391ad14a50e6520d2cfa8ca1ec0e:$evidence/holdout-ledger.jsonl" > "$scratch/original.jsonl"
python3 -m tools.historical_replay.football_holdout_ledger --previous "$scratch/original.jsonl"
```

开发集压缩文件 SHA-256 为 `3526e03abc4c59d89d2ee841ca30d524f2a0e827767ce5df84c6895565e49485`。只读重建与已发布格式逐字节一致。

新候选冻结与预约使用另行登记的 v2 开发集及其摘要；回放 v1 的命令继续用于核验上面的原始交付。[四对名称、挪超口径和 v2 复算命令](../../recheck-20261201/README.md)
