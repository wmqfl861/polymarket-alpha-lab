# 首个完整采集周的开周前赛程

2026 年 11 月 29 日 UTC，在 11 月 30 日至 12 月 6 日这一周开始前，31 个联赛均已取得独立赛程。23 个联赛当时共排定 944 场，8 个联赛当时为零场。五个欧洲研究联赛的截点为 05:12:24，其余运行联赛为 05:14:14。独立读回校验了 139 份请求回执和 138 份不同的赛程原文，按赛程编号、主客队和 UTC 开赛时间重建了同样的 944 场。

下表用各联赛排定场数单独计算达到 90% 所需的最少三窗齐全场数。赛程在周中可能变动，验收以闭周后封存的独立赛程和逐场盘口为准。零场周按机主登记不给该联赛提供达标证据。

| 联赛 | 已排定 | 按当前场数，三窗应齐全至少 |
| --- | ---: | ---: |
| 东盟俱乐部赛 | 0 | — |
| 比甲 | 0 | — |
| 德国 BBL | 9 | 9 |
| 篮球冠军联赛 | 0 | — |
| 欧洲篮球杯 | 0 | — |
| 法国篮甲 | 8 | 8 |
| 法国篮乙 | 9 | 9 |
| 西班牙 ACB | 9 | 9 |
| 意大利篮甲 | 7 | 7 |
| VTB 联赛 | 5 | 5 |
| 巴西甲 | 10 | 9 |
| 德甲 | 9 | 9 |
| NCAA 男篮 | 362 | 326 |
| 哥伦比亚乙 | 0 | — |
| NCAA 女篮 | 347 | 313 |
| 英冠 | 12 | 11 |
| 英超 | 20 | 18 |
| 荷甲 | 9 | 9 |
| 欧洲篮球联赛 | 10 | 9 |
| 法甲 | 9 | 9 |
| 西甲 | 12 | 11 |
| NBA | 39 | 36 |
| 挪超 | 9 | 9 |
| 葡超 | 10 | 9 |
| 苏超 | 11 | 10 |
| 意甲 | 10 | 9 |
| 土超 | 10 | 9 |
| 欧冠 | 0 | — |
| 欧联 | 0 | — |
| 乌拉圭甲 | 0 | — |
| 乌兹别克超 | 8 | 8 |

NCAA 男、女篮合计 709 场。NBA 已排定 39 场，英超 20 场。每场比赛的首发后、前向和收盘三个时点由原有任务分别采集。[逐联赛日程、原件哈希与截点](schedule-2026-W49-preweek.json)

从仓库根目录运行以下命令，可在受管研究库中按原截点复算本表。环境变量沿用本目录的周报复算命令。

```bash
PYTHONPATH=src:docs/paper-sim/research/market-windows-20261128 \
  .venv/bin/python - "$study_checkout" "$PAL_OPERATING_SPORTS_SCRIPTS" <<'PY'
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import sys

from verify_partial_week import ArchivedCalendars, scheduled_keys
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

sys.path.insert(0, sys.argv[2])
import basketball_feed
import football_feed

report = json.loads(Path("docs/paper-sim/research/market-windows-20261128/schedule-2026-W49-preweek.json").read_bytes())
week = date.fromisoformat(report["week_start_utc"])
checked = {}
with closing(connect_managed(Path(sys.argv[1]))) as db:
    db.read_only = True
    for league, row in report["leagues"].items():
        profile = "operating" if "operating_fixtures_discovered" in row else "europe"
        cutoff = datetime.fromisoformat(report["profiles"][profile]["as_of_utc"])
        entries = row["calendars"]
        archive = ArchivedCalendars(db, entries, cutoff)
        fixtures = scheduled_keys(archive, league, week, entries, football_feed, basketball_feed)
        assert len(fixtures) == row["scheduled"], league
        checked[league] = len(fixtures)
assert len(checked) == 31 and sum(checked.values()) == 944
print("31 league schedules verified, 944 fixtures")
PY
```
