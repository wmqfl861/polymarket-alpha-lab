"""Time-valid custody, identity, missing evidence and denominators for OPT-14."""

from dataclasses import replace
from datetime import timedelta

import pytest

from tools.analysis import scottish_news_facts as report


CLUB = "hearts-fc"
KICK = report.utc("2026-12-14T16:00:00Z")
ARTICLE = KICK - timedelta(days=2)
FIXTURE = report.schedules.Fixture("scop", "2026/2027", "regular", "12", "9860", "8284",
                                   "Heart of Midlothian", "Dundee FC", KICK, "scheduled", None,
                                   ARTICLE - timedelta(days=1), "a" * 64)
FACT = {"club_id": CLUB, "player": "Alex Example", "status": "absent", "fixture_id": "12"}


def evidence(at, *, names=None, starters=None, bench=None, missing=None, fixture="12"):
    return report.Sheet(fixture, CLUB, at, "a" * 64, "b" * 64,
                        names if names is not None else {"alex example": {"17"}},
                        starters, bench, missing)


def verdict(rows, *, status="absent", extracted=ARTICLE + timedelta(hours=1), cutoff=KICK):
    return report.standings({**FACT, "status": status}, ARTICLE, extracted, FIXTURE, rows, cutoff)


def test_novelty_binds_same_fixture_and_club_at_article_receipt():
    early = evidence(ARTICLE - timedelta(hours=1), missing=set())
    late = evidence(ARTICLE + timedelta(minutes=1), missing={"17"})
    roster = evidence(KICK - timedelta(minutes=2), starters={"20"}, bench={"21"}, missing={"17"})
    row = verdict([early, late, roster])
    assert row["accuracy"] == "correct" and row["novelty"] == "new"
    assert row["availability"] == early.citation() and row["lineup"]["received_utc"] == roster.received.isoformat()
    assert row["lead_hours"] == 48 and row["player_id"] == "17" and row["prospective"]
    assert verdict([replace(early, missing={"17"}), late, roster])["novelty"] == "known"
    assert verdict([replace(early, fixture="11"), late, roster])["novelty"] == "unknown"
    assert verdict([replace(early, club="dundee-fc"), late, roster])["novelty"] == "unknown"
    assert verdict([replace(early, missing=None), roster])["novelty"] == "unknown"
    assert verdict([replace(early, names={}), roster])["novelty"] == "unknown"


@pytest.mark.parametrize(("status", "starters", "bench", "accuracy", "reason"), [
    ("absent", {"17"}, None, "incorrect", "roster_comparison"),
    ("returning", {"17"}, None, "correct", "roster_comparison"),
    ("returning", {"21"}, {"17"}, "correct", "roster_comparison"),
    ("absent", {"21"}, {"17"}, "incorrect", "roster_comparison"),
    ("returning", {"21"}, {"22"}, "incorrect", "roster_comparison"),
    ("absent", {"21"}, None, "unknown", "unlisted_on_starters_only"),
    ("doubtful", {"21"}, {"17"}, "unknown", "doubtful_not_binary"),
])
def test_confirmed_and_partial_rosters(status, starters, bench, accuracy, reason):
    row = verdict([evidence(KICK - timedelta(minutes=3), starters=starters, bench=bench)], status=status)
    assert (row["accuracy"], row["accuracy_reason"]) == (accuracy, reason)
    assert row["in_bench"] is None if bench is None else row["in_bench"] == ("17" in bench)


def test_ambiguous_late_or_unconfirmed_evidence_stays_unknown():
    early = evidence(ARTICLE - timedelta(minutes=2), missing={"18"}, names={"alex example": {"17","18"}})
    roster = evidence(KICK - timedelta(minutes=3), starters={"17"}, bench={"20"})
    assert verdict([early,roster])["accuracy_reason"] == "ambiguous_player"
    assert verdict([early,roster])["novelty"] == "unknown"
    assert verdict([early,replace(roster,received=KICK)])["accuracy_reason"] == "no_confirmed_prematch_lineup"
    assert verdict([roster], cutoff=KICK-timedelta(hours=1))["accuracy_reason"] == "kickoff_pending"
    late = verdict([roster], extracted=KICK)
    assert late["accuracy"] == "unknown" and not late["prospective"] and late["lead_hours"] == 48
    assert report.standings(FACT, ARTICLE, ARTICLE, None, [roster], KICK)["lead_hours"] is None


def test_metrics_use_judgeable_facts_and_registered_article_clock():
    sheet = evidence(ARTICLE, missing=set(), starters={"17"}, bench={"20"})
    rows = [dict(verdict([sheet], status=status), status=status, fixture_id="12") for status in ("absent","returning","doubtful")]
    result = report.metrics(rows)
    assert result["facts"] == 3 and result["judged"] == 2 and result["correct"] == result["unknown"] == 1
    assert result["accuracy"] == 0.5 and result["new_and_correct"] == 1 and result["doubtful"] == 1
    assert result["lead_time_facts"] == 3 and result["lead_time_fixtures"] == 1
    assert result["median_hours_article_to_kickoff"] == 48
    assert report.metrics([])["accuracy"] is None


def test_report_uses_first_sealed_extraction_and_preserves_missing_feed_days(monkeypatch):
    token = "a" * 64
    article = "club/hearts-fc/" + token
    day = ARTICLE.date().isoformat()
    fact = dict(FACT, article_id=article)
    meta = {"club_id": CLUB, "article_id": article, "received_utc": ARTICLE.isoformat(),
            "raw_sha256": "b" * 64, "receipt_sha256": "c" * 64}
    recorded = dict(meta, extracted_at_utc=(ARTICLE+timedelta(hours=1)).isoformat(), facts=[fact, fact])
    feed = {"source": CLUB, "status": "archived", "raw_sha256": meta["raw_sha256"],
            "receipt_sha256": meta["receipt_sha256"]}
    records = {
        report.PREFIX+"feeds/": [(report.PREFIX+"feeds/"+CLUB+"/"+day, feed, "d"*64, ARTICLE)],
        report.ROOT+"articles/": [(report.ROOT+"articles/"+token, recorded, "e"*64, KICK+timedelta(seconds=1))],
        report.ROOT+"success/": [(report.ROOT+"success/"+day, {"articles": [recorded]}, "f"*64, ARTICLE+timedelta(hours=2))],
    }
    class Store:
        def article_inventory(self, _, *, diagnostics=False):
            return [{"id": article, "version_received_utc": meta["received_utc"], "raw_sha256": meta["raw_sha256"],
                     "published_utc": (ARTICLE-timedelta(hours=3)).isoformat(), "updated_utc": None,
                     "body_keyword_hits": 2, "hits_in_excerpt": 1, "hits_outside_excerpt": 1,
                     "receipt_sha256": meta["receipt_sha256"], "quote": "article prose must stay private"}]

        def scottish_fixtures(self, _):
            return [FIXTURE]

    monkeypatch.setattr(report, "documents", lambda _, prefix, cutoff: records.get(prefix, []))
    monkeypatch.setattr(report, "match_originals", lambda *_: [(b"test", ARTICLE, "3"*64, "4"*64)])
    monkeypatch.setattr(report, "team_sheet", lambda f, club, *_: replace(
        evidence(ARTICLE, starters={"23"}, bench={"24"}, missing=set()), club=club))
    result = report.compile_report(None, Store(), KICK+timedelta(hours=1))
    assert result["four_complete_weeks"]["new_and_correct"] == result["four_complete_weeks"]["facts"] == 1
    assert result["pilot"]["facts"] == 0 and result["extracted_article_versions"] == 1
    assert result["articles_pending_or_unread"] == []
    assert {"club_id": "dundee-fc", "date": day} in result["missing_completed_feed_days"]
    assert "article prose" not in str(result)
    detailed = report.compile_report(None, Store(), KICK+timedelta(hours=1), measurement_details=True)
    assert detailed["four_complete_weeks"] == result["four_complete_weeks"]
    assert detailed["facts_by_article"][0]["publication_to_kickoff_hours"] == (KICK-ARTICLE).total_seconds()/3600 + 3
    measurement = detailed["measurement_details"]
    assert measurement["article_versions"][0]["publication_to_receipt_hours"] == 3
    assert [r for r in measurement["utc_days"] if r["day"] == day][0]["extraction_success_sealed"]
    assert "article prose" not in str(detailed)
    records[report.ROOT+"success/"] = []
    delayed = report.compile_report(None, Store(), KICK+timedelta(hours=1))
    assert delayed["four_complete_weeks"]["unknown"] == 1 and delayed["four_complete_weeks"]["judged"] == 0
