# 两个完整 UTC 周的采集表复算

`collect.py` 是 12 月 1 日已排程的导出器，11,804 字节。读取代码固定为 `653e998cfb41d1d66fd45e1b6a7596cff40f28b0`。两个登记周从 11 月 30 日、12 月 7 日开始。12 月 14 日闭周后，已有本地取件入口为 `$HOME/.local/share/polymarket-alpha-lab/calendar-delivery-20261201/run`，四份周原件齐备后会生成两张表和回执。[排程与原登记摘要](../calendar-delivery.md) · [导出器](collect.py)

从仓库根目录核对导出器，再用固定版本的读取代码验证交付包。`DELIVERY` 指向已交付的 `two-weeks-2026-12-14` 目录，`READER` 指向上述提交的读取源码目录。第一项检查回执列出的四份 JSON、两份 Markdown 的实际字节。随后将 JSON 重新包入原研究键，核对四个 PostgreSQL 封存摘要及跨表、跨周关联。

```bash
printf '%s  %s\n' 8600c78574bb3370ca43909fa9a1d64584da111bc6c776e30299347348a5d9f4 \
  docs/paper-sim/research/full-review-20261201/calendar-reader/collect.py | sha256sum -c -
PYTHONPATH="$READER/src" python3 - "$DELIVERY" <<'PY'
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
import json, sys
from pathlib import Path
from polymarket_alpha_lab.papersim.euro_soccer_store import document_bytes

folder = Path(sys.argv[1])
receipt = json.loads((folder / 'receipt.json').read_bytes())
weeks = ['2026-11-30', '2026-12-07']
assert receipt['reader_commit'] == '653e998cfb41d1d66fd45e1b6a7596cff40f28b0' and receipt['weeks'] == weeks
expected = {'legacy.md', 'focus.md'} | {f'{kind}-{w}.json' for w in weeks for kind in ('legacy', 'focus')}
assert set(receipt['export_sha256']) == expected
for name in sorted(expected):
    assert sha256((folder / name).read_bytes()).hexdigest() == receipt['export_sha256'][name], name
read_at = datetime.fromisoformat(receipt['read_at_utc'])
digests = []
for week in weeks:
    close = datetime.combine(date.fromisoformat(week) + timedelta(days=7), time(), UTC)
    pair = []
    for name, prefix in [('legacy', 'sports-market-coverage-week-v1/'), ('focus', 'sports-focus-coverage-week-v1/')]:
        doc = json.loads((folder / f'{name}-{week}.json').read_bytes())
        assert doc['week_start_utc'] == week and close <= datetime.fromisoformat(doc['sealed_at_utc']) <= read_at
        pair.append(sha256(document_bytes(prefix + week, doc)).hexdigest())
    assert doc['legacy_week_sha256'] == pair[0]
    digests.append(pair)
assert digests == receipt['archive_envelope_sha256']
assert doc['two_complete_weeks']['weeks'] == weeks and doc['two_complete_weeks']['first_week_sha256'] == digests[0][1]
print('four sealed originals and two exported tables verified')
PY
```

卷容量以相应 `capacity-2026-12-07.json`、`capacity-2026-12-14.json` 的 `as_of_utc` 为实测时刻，取闭周后第一次成功读取的值。复算时保留这两份读数。日后读取磁盘只能得到日后的容量。
