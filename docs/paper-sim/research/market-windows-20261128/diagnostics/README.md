# 运行层盘口覆盖缺口，2026-11-29

截至 00:18 UTC，现有 26 个运行联赛中，12 个在本部分周有已封存的采集时点。169 个前向时点收到了同批盘口，完整数为 0。首发后与收盘各有 2 个完整时点，三次均完整的比赛为 0。该组与单独运行的五个欧洲研究联赛分别统计。[时点数量、原始缺口标签和哈希](operating-windows.json)

| 时点 | 已封存 | 收到盘口 | 同批齐全 | 含时间缺口 | 缺可成交双边 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首发后 | 29 | 29 | 2 | 14 | 26 |
| 前向 | 171 | 169 | 0 | 125 | 97 |
| 收盘 | 172 | 170 | 2 | 118 | 99 |

**前向的 171 个时点可以逐项对齐。** 96 个同时有报价时间及双边缺口，3 个只有时间缺口，1 个只有双边缺口。43 个只有胜负条款缺口，26 个兼有该条款和时间缺口。余下 2 个的 Gamma 原件将赛事标为已开始，采集器没有请求盘口。

- **报价时间。** 125 个前向时间缺口中，96 个至少有一份报价早于接收时间五分钟。其余 29 个的全部超限报价都在五分钟以内，但来源时间早于窗口起点。收盘的 118 个时间缺口按同一口径分为 74 和 44 个。没有报价来源时间晚于接收时刻的样本。
- **挂牌范围和双边。** 与 458 份事件及时点组合的 Gamma 原文逐一核对，9,261 个入选合约实例全部在登记类型内、开放挂牌、开球时间相符，符合这些条件而漏选的实例为 0。所有已接收批次均返回所请求的全部方向。97 个前向时点在原文中确实有方向缺少买盘或卖盘。其中 30 个足球前向时点的胜平负与大小 2.5 全部方向均已齐全，当场其他已登记的挂牌合约仍有缺口。
- **挂牌和胜负条款。** 69 个女子大学篮球前向时点都有明确挂牌的胜负合约和可识别的官方结算来源。69 份前向和 69 份对应收盘合约的原始说明均缺少正常比赛时球队胜负如何结算的条款。当前数据中的 `contract_identity_or_rules_unverified` 和 `match_winner_missing` 同时来自这一点。后一个字段按“已验证的胜负合约数”生成，这 69 个时点应解释为“胜负盘已挂牌、条款未核实”。另 2 个无盘口的时点有独立的赛事状态冲突。
- **篮球首发。** 141 个篮球前向样本中，44 场使用运行层身份，另外 97 场有可验证的官方赛程身份。其首发窗口内已保存 4,362 个 ESPN 请求回执，按场合计 4,098 份不同响应。97 场均有身份、开球时间及赛前状态匹配的原件。这些原件的 `rosters` 与 `boxscore.players` 均没有可供核对的球员行。其他联赛没有已封存样本、独立周赛程不足等情况，须在各联赛分母和时间窗中另行计算。[按联赛的原件核对](basketball-lineups.json)

## 用既有原件复核一场

女子大学篮球 Colorado Buffaloes 对 Maryland Eastern Shore Hawks 的公开比赛号为 `401903576`，11 月 28 日 16:00 UTC 开始。Gamma 在 15:30:20.856994 UTC 返回开放胜负盘，来源条款保留了取消或没有正式结果时 50–50 结算的规则。CLOB 在 15:30:21.249527 UTC 返回同一批的两个方向，两者价格均新鲜、双边可成交。原文 SHA-256、请求回执 SHA-256、条款摘要和原始标签见 `reproducible_public_case`。[公开样本](operating-windows.json)

在项目根目录运行以下命令，`RESEARCH_REPO_ROOT` 指向既有独立研究 PostgreSQL 的受管项目目录，`PYTHON` 可指定项目虚拟环境的解释器。命令从只读事务重新算四份原件与条款的哈希，并核对同一份原始请求中的方向、费率、收取时间和双边报价。

```bash
"${PYTHON:-.venv/bin/python}" - "$RESEARCH_REPO_ROOT" <<'PY'
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json, sys
from pathlib import Path
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

summary = Path("docs/paper-sim/research/market-windows-20261128/diagnostics/operating-windows.json")
case = json.loads(summary.read_bytes())["reproducible_public_case"]
with closing(connect_managed(Path(sys.argv[1]))) as connection:
    connection.read_only = True
    def read_original(digest):
        data = bytes(snapshots.read_snapshot(connection, digest)["content"])
        assert sha256(data).hexdigest() == digest
        return data

    bodies = {}
    for kind in ("gamma", "book"):
        ref = case[kind]
        body = read_original(ref["sha256"])
        receipt = read_original(ref["receipt_sha256"])
        receipt = json.loads(receipt)
        assert receipt["body_sha256"] == sha256(body).hexdigest() == ref["sha256"]
        assert receipt["received_at"] == ref["received_at"]
        bodies[kind] = json.loads(body)
        if kind == "book":
            requested = {row["token_id"] for row in receipt["request"]["body"]}
market, = bodies["gamma"]["markets"]
assert market["sportsMarketType"] == "moneyline" and market["acceptingOrders"] and not market["closed"]
assert market["feesEnabled"] and market["feeSchedule"]["rate"] > 0
assert sha256(market["description"].encode()).hexdigest() == case["provider_description_sha256"]
assert "50-50" in market["description"] and not any(
    "will resolve to" in line.lower() and "50-50" not in line for line in market["description"].splitlines()
)
books = bodies["book"]
assert requested == set(json.loads(market["clobTokenIds"])) == {book["asset_id"] for book in books}
assert len(books) == len(requested) == 2
received = datetime.fromisoformat(case["captured_utc"])
opening = datetime.fromisoformat(case["kickoff"]) - timedelta(minutes=30)
for book in books:
    assert book["market"] == market["conditionId"]
    parsed = pm._parse_order_book(book["asset_id"], book)
    assert max(opening, received - timedelta(minutes=5)) <= parsed.book_observed_at <= received
    assert parsed.best_bid.price < parsed.best_ask.price and min(parsed.best_bid.size, parsed.best_ask.size) > 0
print("verified CWBB original terms, request and both contemporaneous books")
PY
```
