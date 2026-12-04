from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import sports_paper_pricing, strategy_weekly
from polymarket_alpha_lab.papersim.strategy_diagnostics import week_mean


def test_weekly_information_and_realization_match_two_known_probabilities_by_layer():
    monday = datetime(2026, 11, 23, tzinfo=UTC)
    rows = []
    for group, (model, market, wins, count) in enumerate(((0.5,0.8,4,5), (0.75,0.5,3,4))):
        for i in range(count):
            rows.append({"layer":"repository_scan","queue":"soccer/total","fixture":(group,i),
                         "market":(group,i),"side":"over","kickoff":monday+timedelta(days=i),
                         "model":model,"mid":market,"payout":int(i<wins),"rate":0.05,
                         "price_basis":"recorded_entry","price":0.4 if group else None})
    rows.append({**rows[-1],"layer":"small_cny","payout":0.5})
    result = strategy_weekly.weekly_report(rows,monday,monday+timedelta(days=7))["layers"]
    b1 = result["repository_scan"]["queues"]["soccer/total"]
    assert b1["information"]["market"]["estimate"] == pytest.approx(1)
    assert b1["information"]["model"]["estimate"] == pytest.approx(1)
    assert b1["information"]["model"]["interval_95"] is None
    line = b1["realization"]["primary"]
    assert line["bets"] == 4
    assert line["claimed_cents"] == pytest.approx(33.8)
    assert line["realized_cents"] == pytest.approx(33.8)
    small = result["small_cny"]["queues"]["soccer/total"]
    assert small["information"]["fixtures"] == 0
    assert small["realization"]["primary"]["realized_cents"] == pytest.approx(8.8)


def test_realization_interval_requires_two_selected_weeks_and_every_draw():
    one = week_mean([("w1", -3)], ["w1", "w2"])
    assert one["mean"] == -3 and one["selected_blocks"] == 1
    assert one["interval_95"] is None and one["interval_status"] == "insufficient_selected_weeks"
    incomplete = week_mean([("w1", 1), ("w2", 3)], ["w1", "w2", "w3"])
    assert 0 < incomplete["valid_draws"] < 4000
    assert incomplete["interval_95"] is None and incomplete["interval_status"] == "incomplete_bootstrap"


def test_wire_verified_midpoint_uses_positive_sized_quotes():
    opened = datetime(2026, 12, 4, tzinfo=UTC)
    token, condition = "19", "0x" + "b" * 64
    raw = {"asset_id": token, "market": condition, "timestamp": str(int(opened.timestamp() * 1000)),
           "bids": [{"price": ".47", "size": "4"}],
           "asks": [{"price": ".48", "size": "0"}, {"price": ".51", "size": "6"}]}
    encoded = json.dumps(raw).encode()
    receipt = {"raw_body": encoded, "first_received_at": opened}
    signal = sports_paper_pricing.book_evidence(raw, token_id=token, condition_id=condition, observed_at=opened)
    signal.update(book_response_index=-1, book_response_sha256=sha256(encoded).hexdigest())
    position = {"opened_at": opened, "token_id": token, "condition_id": condition, "price": Decimal(".51")}
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: receipt))
    assert strategy_weekly._entry_quote(conn, position, signal) == (.49, "wire_verified_best_ask")


def test_managed_week_includes_cumulative_intervals_and_keeps_layers_separate(monkeypatch):
    from contextlib import nullcontext

    start = datetime(2026, 11, 23, tzinfo=UTC)
    first = start - timedelta(weeks=1)
    until = start + timedelta(weeks=1)

    class Stub:
        def close(self):
            pass

        def transaction(self):
            return nullcontext()

        def execute(self, statement):
            assert "READ ONLY" in statement

    def read(conn, since, end):
        assert (since, end) == (first, until)
        for week, payout in ((first, 0), (start, 1)):
            yield {"layer": "small_cny", "queue": "example", "fixture": week, "kickoff": week,
                   "market": "total", "side": "over", "price_basis": "recorded_entry", "payout": payout,
                   "model": .65, "mid": .50, "rate": 0., "price": .50}

    monkeypatch.setattr(strategy_weekly.store_psycopg, "connect_managed", lambda root: Stub())
    monkeypatch.setattr(strategy_weekly.store_psycopg, "connect_sports_paper_peer", lambda **kw: Stub())
    monkeypatch.setattr(strategy_weekly, "repository_scan", lambda *_: [])
    monkeypatch.setattr(strategy_weekly, "small_cny", read)
    report = strategy_weekly.managed_week(None, start, until, cumulative_since=first)
    this_week = report["layers"]["small_cny"]["queues"]["example"]["realization"]["primary"]
    cumulative = report["cumulative"]["layers"]["small_cny"]["queues"]["example"]["realization"]["primary"]
    assert (this_week["bets"], this_week["realized_cents"], this_week["realized_ci95_cents"]) == (1, 50, None)
    assert (cumulative["bets"], cumulative["realized_cents"], cumulative["realized_ci95_cents"]) == (2, 0, [-50, 50])
    assert cumulative["valid_draws"] == 4000 and cumulative["selected_blocks"] == 2
    assert not report["cumulative"]["layers"]["repository_scan"]["queues"]
