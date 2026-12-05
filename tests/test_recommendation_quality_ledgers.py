from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from tools.analysis import recommendation_quality_ledgers as ledgers


END = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)


def cash_row(result, payout, **changes):
    return dict(sport="football", league="epl", kind="total", fixture_key="fixture", market_id="701", token_id="21",
                model_probability=0.6, opened_at=END - timedelta(days=2), kickoff=END - timedelta(days=1),
                result=result, resolved_at=END - timedelta(hours=2), stake_fen=1000, fee_fen=35,
                payout_fen=payout) | changes


def test_cash_uses_booked_fen_only_and_hides_settlements_at_or_after_the_cutoff():
    entries = [cash_row("win", 1850), cash_row("loss", 0), cash_row("refund", 1000), cash_row("split", 925),
               cash_row("win", 1950, resolved_at=END)]
    db = SimpleNamespace(execute=lambda _, params: entries)
    rows = ledgers.cny_positions(db, END-timedelta(days=7), END)
    assert [r["net_fen"] for r in rows] == [850, -1000, 0, -75, None]
    assert rows[-1]["payout_fen"] is None and rows[-1]["settled_at"] is None
    totals = ledgers.summarize(rows, "cny")
    assert (totals["wins"], totals["losses"], totals["refunds"], totals["splits"], totals["pending"]) == (1, 1, 1, 1, 1)
    assert (totals["coverage"], totals["hit_rate"]) == (2/5, 0.5)
    assert (totals["stake_fen"], totals["settled_payout_fen"], totals["fee_fen"], totals["settled_net_fen"]) == (5000, 3775, 175, -225)


def spread_fill(opened, price=.61):
    return {"fixture_id": "basketball:euroleague:70", "market_id": "20", "condition_id": "condition", "token_id": "1",
            "side": "home", "sport": "basketball", "quantity_shares": 1, "amount_cny": 0,
            "kickoff": (END - timedelta(hours=5)).isoformat(), "entry_as_of": opened.isoformat(),
            "entry_price": price, "fee_per_share": 0.01}


def spread_documents(monkeypatch, first, later, settlement):
    def review(fill):
        return {"one_share_scenarios": 1, "markets": [{"sides": [{"hypothetical_fill": fill}]}]}

    def documents(_, prefix, end, *, suffix=""):
        assert end == END
        if "outcomes/" in prefix:
            yield prefix + "first/20/home", settlement, "outcome-sha", END - timedelta(hours=1)
        else:
            assert suffix == "/review"
            yield "later/review", review(later), "later", datetime.fromisoformat(later["entry_as_of"])
            yield "first/review", review(first), "first", datetime.fromisoformat(first["entry_as_of"])
    monkeypatch.setattr(ledgers, "documents", documents)


def test_spread_keeps_first_execution_cost_across_reviews_and_uses_half_payout(monkeypatch):
    first, later = spread_fill(END-timedelta(days=2)), spread_fill(END-timedelta(days=1), price=.81)
    settlement = {"status": "settled", "outcome": "split", "fill": first, "market_id": "20", "side": "home",
                  "as_of": (END-timedelta(hours=2)).isoformat(), "gamma_receipt_sha256": "gamma",
                  "official_receipt_sha256": "official", "payout_per_share": .5, "net_pnl_per_share": -.12}
    spread_documents(monkeypatch, first, later, settlement)
    rows, sightings = ledgers.spread_positions(None, END-timedelta(weeks=1), END)
    assert sightings == 2 and len(rows) == 1
    assert (rows[0]["price"], rows[0]["settlement"], rows[0]["net_per_share"]) == (.61, "split", -.12)
    totals = ledgers.summarize(rows, "one_share_research")
    assert totals["amount_cny"] == 0 and totals["splits"] == 1 and totals["hit_rate"] is None
    assert totals["settled_return_sum_per_one_share_entries"] == -.12
    # A price update during the window does not create a new position first opened before it.
    rows, sightings = ledgers.spread_positions(None, END-timedelta(hours=30), END)
    assert rows == [] and sightings == 1
    settlement["fill"] = later
    with pytest.raises(ValueError, match="settlement or fee mismatch"):
        ledgers.spread_positions(None, END-timedelta(weeks=1), END)


def test_study_document_digest_precedes_decoding():
    key = "spread-research/v1/fixture/review"
    content = ledgers.archive.document_bytes(key, {"one_share_scenarios": 0})
    source = ledgers.archive._document_source(key)
    digest = sha256(content).hexdigest()
    def execute(_, params):
        assert params[-2:] == ("%/review", END)
        return [(source, content, digest, END-timedelta(days=1))]
    db = SimpleNamespace(execute=execute)
    assert list(ledgers.documents(db, "spread-research/v1/", END, suffix="/review"))[0][:3] == (key, {"one_share_scenarios": 0}, digest)
    digest = "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        list(ledgers.documents(db, "spread-research/v1/", END, suffix="/review"))
