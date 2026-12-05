# 七联赛赛历核对

以北京时间 2026 年 12 月 5 日 14:13 至次日 14:13 的固定 24 小时为窗，结束时刻不含。比赛名单取自窗口开始时已封存的项目 `fixture_predictions.report`。七联赛有 39 场，按赛事标识去重。以同一个截止时刻，通过历史中心只读接口取当时可见的 2026/27 赛季版本。此次核对衡量赛历覆盖与开球时刻，未评估赛果命中率。

| 联赛 | 市场场次 | OpenFootball 主客一致 | 日期与联赛当地日期一致 | 来源缺钟点 | 来源有钟点、无时区 | 假设为当地钟点后与市场一致 | OpenLigaDB 显式 UTC 与市场一致 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 英超 | 7 | 7 | 7 | 0 | 7 | 4/7 | 7/7 |
| 英冠 | 10 | 10 | 10 | 0 | 10 | 9/10 | 未核 |
| 西甲 | 4 | 4 | 0 | 4 | 0 | 无钟点 | 未核 |
| 意甲 | 3 | 3 | 0 | 3 | 0 | 无钟点 | 未核 |
| 德甲 | 6 | 6 | 6 | 6 | 0 | 无钟点 | 未核 |
| 法甲 | 5 | 5 | 5 | 5 | 0 | 无钟点 | 未核 |
| 荷甲 | 4 | 4 | 4 | 0 | 4 | 4/4 | 未核 |
| 合计 | 39 | 39 | 32 | 18 | 21 | 17/21 | 英超 7/7 |

OpenFootball 的 39 场均缺可直接换算 UTC 的开球时刻。按各联赛当地钟点作诊断，切尔西对利物浦晚 150 分钟、诺丁汉森林对布莱顿早 150 分钟、布伦特福德对曼城早 300 分钟、沃特福德对米尔沃尔晚 150 分钟。西甲 4 场、意甲 3 场的原件日期均比市场比赛的当地日期晚一天。这里各有一个固定版本，无法据此判定谁在何时改期。七场英超 OpenLigaDB 原件均给出带 `Z` 的开球时间及未完赛标记。

OpenFootball 说明当前赛季 JSON 每日 05:00 UTC 构建，上游 Football.TXT 由贡献者更新，无每日自动更新保证。该说明和七份赛季原件均未提供把此次无时区钟点换算成 UTC 的依据。OpenLigaDB 的公开服务由社区维护，本窗口能独立验证的是英超七场。[OpenFootball 发布方说明](https://github.com/openfootball/football.json#readme) · [OpenLigaDB 项目说明](https://www.openligadb.de/)

## 复算

市场名单文件为 `polymarket-coverage-20261205-1413-beijing.json`。逐场输出包括中心发行时刻、成员原始摘要、收件时刻和来源发布时间。三个固定中心批次均在窗口开始前可见，全部八个成员的来源发布时间字段为空；英冠、荷甲的发行方收件时间也为空。

| 中心批次 | 数据集 | 版本 | 清单 SHA-256 |
|---:|---|---|---|
| 1 | peer-openfootball-history | git-e6744429ee39-65dabb82a8e4 | `8e9877b48ca004697f21c466478f446d79560a8f775ea011bdf3c829c471deed` |
| 9 | peer-openfootball-native-football-json | source-f3c8128ba5ff0253fa84 | `9b0e06aa69a649f6037376bfb0d8a67749761a7096a99340fe4225d96ef787c5` |
| 11 | peer-openligadb-epl | source-00576d64d99491634fdd | `77782a4113a8d07c864593a22f6653c918233a18554bdfdeb3e89005e155c55c` |

在仓库根目录运行，`MARKET_SCAN` 指向既有市场名单。此命令只向中心请求已发布的清单和指定成员，输出到标准输出。历史原件继续由中心保管。

```bash
PYTHONPATH=src:. .venv/bin/python -B -m tools.historical_replay.openfootball_calendar_check \
  --market-scan "$MARKET_SCAN" \
  --market-sha256 611a4d863ebfb6b539da877294b817c6e4d430053a40ffd7279be3349d0bc567
```

逐场 JSON 的 SHA-256 为 `84c9661b155926a3ac700151b9105735e74ce24b7e0b31d484cf112d6215c0cf`。逐场核对在前后 14 个日历日内按相同主客配对，重名和反序另列。现有球队名称表之外，处理俱乐部后缀 F.C. 的标点并沿用已登记的桑坦德竞技全称映射。来源没有钟点或时区时保留缺项；当地钟点相等仅计入对照栏。[俱乐部名称表](../../../../src/polymarket_alpha_lab/papersim/football_admission/inputs.py) · [已发布的桑坦德竞技名称映射](../../server-mirror/round32/raw/soccer_scan32.py)
