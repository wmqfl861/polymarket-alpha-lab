# FX-60 历史足球和篮球回放

从新五联赛登记的 1,637 份原文及各自的接收回执，重建了 1,289 场比赛的逐场文件。胜平负有 1,225 场可与市场同场比较，大小 2.5 有 998 场。生成的 `new-five-fixtures.json.gz` 与发布版逐字节相同，SHA-256 为 `cfd2aefebec960fe2c8adf2e94a894e7d91b9b0bee779b2f1af77d4fc252318e`。

11 份完整导出和 11 月 19 日的 5 个组成文件逐字节一致。两份足球报告各有一个时间字段无法按发布值重建。挪超 16 场价格补充的全部已留价格和分数可复算，完整价格曲线的响应原文缺失。逐文件大小、两端 SHA-256、差异字段与受影响的比赛在 [results.json](results.json)。

## 新五联赛

使用项目 Python 3.12 环境，从仓库根目录执行。`study_checkout` 指向保存五联赛专用原生研究库的检出，`out` 指向仓库外的新输出目录。五联赛程序按名称、摘要、字节数和接收回执逐件查原文，校验所用模型和相关代码等于登记的提交。赛前 30 分钟为重建截止时刻，历史完场沿用登记的 48 小时发布延迟。程序使用既有模型逐场算概率，按原始输出格式序列化并比较压缩字节。

```bash
export PYTHONPATH=src
python -B tools/historical_replay/new_five.py "$study_checkout" "$out"
python -B tools/historical_replay/new_five_check.py "$study_checkout" "$out"
```

第一条命令同时重建 `new-five.json`，其中前向状态取原查询时点之前已接收的研究快照。第二条按赛历核对目标、历史比赛集合、比分、单场和各联赛的 Brier。解压后逐场文件的 SHA-256 为 `703e8de552f096f822c4e11ac541e578839a4b348eb468ea4950bf898e54797c`。历史研究未带来新的正式模拟准入。

## 原七联赛、另五项登记赛事及大小球

还原 11 月 28 日发布的程序后，沿用受管足球库的本机只读运行环境与历史比分种子。以下 `release` 为新的还原目录，`bookmaker_2025_26` 为登记的 2025/26 收盘 CSV 目录。每组输出文件各写一次。重放固定发布日的观察、结果、模型版本和规则。可变赛历缓存只有在历史输入指纹吻合时才会用于重建。

```bash
python -B tools/sports_paper_handoff/restore.py "$release" --release 2026-11-28
scripts="$release/docs/paper-sim/runtime/scripts"
python -B tools/historical_replay/football.py domestic "$scripts" "$out"
python -B tools/historical_replay/football.py registered "$scripts" "$out"
python -B tools/historical_replay/football.py totals "$scripts" "$out" --book-dir "$bookmaker_2025_26"
python -B tools/historical_replay/football.py gaps "$scripts" "$out"
python -B tools/historical_replay/football.py prematch "$scripts" "$out"
```

- 原七联赛 565 场、57 轮、25,990 个比赛/模型/盘口评估项。每个联赛以登记的 xG 缓存摘要和各轮全部输入的摘要核对。赛历供应方已刷新当日缓存，较晚缓存中可恢复的历史切片通过了这两项核对。
- 另五项登记研究的现役模型 1,192 场，挑战模型 620 场，两组有重叠。各自以赛前截点的球队、日期和比分历史指纹核对。
- 大小球回放保留 399 场切分留出、1,212 场独立样本和其中 1,146 场收盘配对。登记缺口诊断同时复现了不同批次报价不能组成完整同场盘口的记录。
- 真实 T−30 至 T−20 观察的 43 场、2,048 个方向、900 个比赛/模型/盘口组合、846 个市场配对均复现。唯一差异是 `football-genuine-pregame.json.gz` 的 `admission_evaluated_utc`。原值 `2026-11-28T07:24:01.460462Z`。评估缓存覆盖了该次时间，历史表只留发生变化的决策。程序按截点重建每个范围的决策，把无法恢复的时间写为 `null`，给出字段名和非零状态。完整逐场数据和其余所有字段经比较相同。

11 月 19 日两组归档可以单独从仓内冻结输入重放。该命令需要安装了 `requests` 的 Python，子进程只调用归档程序的 `score`。七联赛 369 场胜平负、370 场大小 2.5 的汇总，以及另五项 1,150 场留出的预测和指标，共 5 个文件通过逐字节比较。`football-archives-byte-check.json` 的 `at_utc` 记录每次核验发生的实时时间，两次时间分别保存在结果清单中。

```bash
python -B tools/historical_replay/football_archives.py "$out/football-archives-byte-check.json"
```

## 篮球、杯赛和国家队

篮球程序复用已登记的固定模型、欧洲篮球归档、NBA 和 NCAA 观察。赛果和盘口来源补件为 11 月 23 日封存的 `college-scores.json.gz`（SHA-256 `7b2288ef1f35c3558a13fe1c157acc05985ba82351142f390bb865d4131f1676`）及 `basketball-sources.json.gz`（`663f0995c88297ef7046b7958520dc735425e5fcd4d2b93e0e27164514607116`）。核对还原程序版本后重新评分，`basketball.json` 逐字节相同。NBA 正式优化运行和原始记分卡只读回。

```bash
python -B tools/historical_replay/basketball.py "$scripts" "$nov23_college_scores" "$nov23_market_sources" "$out/basketball.json"
```

欧战两赛季的 WP-P5 固定评分程序已入库。研究归档提供八份带摘要的输入、预先拟合的逐日缓存和原报告。原件可保留在既有归档位置，也可按原文件名放在同一个目录内。程序还原原缓存键，核验数据和数学模块摘要，按比赛时间重算 396 场。11 月 24 至 26 日比赛另用仓内保留的赛果及赛前观察评分。

```bash
published=docs/paper-sim/research/sports-historical-20261128
python -B tools/historical_replay/european_cups.py "$wp_p5/two_season" "$out/european-cups.json"
python -B "$published/november-cup-matchdays/score.py" > "$out/november-cup-matchdays-results.json"
cmp "$out/european-cups.json" "$published/european-cups.json"
cmp "$out/november-cup-matchdays-results.json" "$published/november-cup-matchdays/results.json"
```

国家队由两个冻结输入时点产生两份中间结果。`intl` 指向同时保有快照和原预先缓存资料的归档目录。最后一步从这两份新结果计算比分、盘口和四张冻结记分卡的汇总。

```bash
python -B tools/wp_intl_validate.py validate --snapshot "$intl/snapshot_20261112.json" --cache-dir "$intl" --skip-pm --out-dir "$out/intl"
python -B tools/wp_intl_validate.py totals-replay --snapshot "$intl/snapshot_20261117_refreshed.json" --date-lo 2024-01-01 --date-hi 2026-11-17 > "$out/nations-totals.json"
python -B tools/historical_replay/nations.py . "$out/intl/results.json" "$out/nations-totals.json" "$out/optimizer-and-nations.json"
cmp "$out/optimizer-and-nations.json" "$published/optimizer-and-nations.json"
```

## 挪超 16 场留存价格

原采集器保存了每条曲线的原文摘要、获取时间、价格选择窗口、点数和选中的点。独立研究库按 32 条曲线及一次公告复取的已登记 SHA-256 回查，命中原文均为 0。留存采集目录有筛选后的目录和程序。原 HTTP 响应字节无法复现，无法重新判定 32 条曲线上各个未选中的原始点。逐场标识和相应的曲线摘要见 [results.json](results.json)。

仓内原验证程序能用逐场文件和所留双边报价核对 16 场的球队赛果、时刻、报价组合和分数。16 场模型的 Brier 为 0.22818796384044213，归一化双边市场分数为 0.20805。

```bash
python -B - <<'PY'
from pathlib import Path
import runpy

program = Path("docs/paper-sim/research/sports-historical-20261128/verify.py")
print(runpy.run_path(str(program))["verify_norway"]())
PY
```
