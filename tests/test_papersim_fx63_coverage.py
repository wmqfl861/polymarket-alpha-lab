from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import sports_focus_archive as archive
from polymarket_alpha_lab.papersim import sports_focus_coverage as focus


TIP = datetime(2026, 12, 4, 18, tzinfo=UTC)
CUT = TIP - timedelta(minutes=30)
LEGS = ("home", "away", "draw", "ou2.5")


def contract(kind="match_winner", **kw):
    return {
        "kind": kind,
        "tokens": ["1", "2"],
        "condition": "market",
        "directions": ["home", "away"],
        "terms_valid": True,
    } | kw


def raw(token, at, *, bid="0.4", ask="0.5"):
    return {
        "asset_id": token,
        "market": "market",
        "hash": "book-" + token,
        "timestamp": str(int(at.timestamp() * 1000)),
        "bids": [{"price": bid, "size": "10"}],
        "asks": [{"price": ask, "size": "2"}],
    }


@pytest.mark.parametrize(
    "league",
    ["por", "scop", "bel1", "nor", "tur", "epl", "lal", "sea", "bun", "fl1", "elc", "ere", "nba", "bkbbl"],
)
def test_registered_table_and_research_scope(league):
    policy, _ = focus.registration()
    assert len(set(policy["focus_leagues"])) == 14
    assert league in policy["focus_leagues"]


def test_focus_markets_follow_admission_and_explicit_overtime():
    soccer = [contract(directions=[s, s + "_no"]) for s in ("home", "draw", "away")]
    total = contract("total", line=2.5, directions=["over", "under"])
    other = contract("team_total", line=1.5, team_side="away")
    assert focus.required_contracts("por", soccer + [total, other]) == (set(), soccer + [total])
    assert focus.required_contracts("epl", soccer + [total, other]) == (set(), soccer + [total, other])
    assert focus.required_contracts("epl", soccer + [total, total])[0] == {"invalid"}
    assert focus.required_contracts("epl", soccer)[0] == {"missing_edge"}
    winning = contract()
    disputed = contract("total", line=202.5, overtime_included="unverified")
    verified = contract("spread", line=-2.5, overtime_included="verified")
    assert focus.required_contracts("nba", [winning, disputed, verified]) == (set(), [winning, verified])


def test_batch_received_in_window_may_contain_earlier_quotes_up_to_five_minutes():
    books = [raw(t, CUT - timedelta(minutes=5)) for t in ("1", "2")]
    assert focus.assess_window(TIP, "forward", CUT, [contract()], books)["complete"]
    assert not focus.assess_window(TIP, "forward", CUT - timedelta(microseconds=1), [contract()], books)[
        "complete"
    ]
    broken = [raw("1", CUT), raw("2", CUT, bid="0.6")]
    broken[0]["asks"] = []
    assert set(focus.assess_window(TIP, "forward", CUT, [contract()], broken)["gaps"]) == {
        "missing_edge",
        "invalid",
    }


def test_old_quote_requires_an_earlier_identical_fresh_original_and_no_newer_version():
    old = CUT - timedelta(minutes=7)
    rows = [raw("1", old), raw("2", CUT)]
    old_row = rows[0]
    history = {
        "receipt": "a" * 64,
        "quote_at": old.isoformat(),
        "received_at": (old + timedelta(seconds=20)).isoformat(),
        "signature": focus.quote_signature(old_row),
        "condition": "market",
        "token": "1",
    }
    missing = focus.assess_window(TIP, "forward", CUT, [contract()], rows)
    assert missing["gaps"] == ["stale"]
    assert missing["old_quotes"][0]["classification"] == "unproved"
    proven = focus.assess_window(TIP, "forward", CUT, [contract()], rows, [history])
    assert proven["complete"] and proven["old_quotes"][0]["supporting_receipts"] == ["a" * 64]
    contrary = history | {
        "receipt": "b" * 64,
        "quote_at": (old + timedelta(minutes=1)).isoformat(),
        "received_at": (old + timedelta(minutes=2)).isoformat(),
        "signature": "newer",
    }
    obsolete = focus.assess_window(TIP, "forward", CUT, [contract()], rows, [history, contrary])
    assert obsolete["gaps"] == ["stale"]
    assert obsolete["old_quotes"][0]["classification"] == "older_than_known_update"


def test_focus_window_uses_resting_levels_behind_empty_prices():
    rows = [raw("1", CUT), raw("2", CUT)]
    rows[0]["bids"].append({"price": ".70", "size": "0"})
    rows[0]["asks"].append({"price": ".30", "size": "0"})
    assert focus.assess_window(TIP, "forward", CUT, [contract()], rows)["complete"]
    rows[0]["bids"][0]["price"] = ".60"
    assert focus.assess_window(TIP, "forward", CUT, [contract()], rows)["gaps"] == ["invalid"]


def test_forward_listing_does_not_require_a_book_or_a_window_record():
    observations = [
        (leg, str(n), CUT - timedelta(hours=1), CUT + timedelta(seconds=4), "f" * 64) for n, leg in enumerate(LEGS)
    ]
    assert archive.listing("por", CUT, {}, (observations, {"f" * 64}))["status"] == "listed"
    assert archive.listing("por", CUT, {}, ([], set()))["status"] == "unknown"
    late = observations[:-1] + [("ou2.5", "9", CUT + timedelta(seconds=1), CUT + timedelta(seconds=4), "f" * 64)]
    assert archive.listing("por", CUT, {}, (late, {"f" * 64}))["status"] == "unlisted"
    assert archive.listing("por", CUT, {}, (observations[:-1], {"f" * 64}))["status"] == "unknown"


@pytest.mark.parametrize(
    "delta,mode,expected",
    [
        (-1, "standard", "confirmed"),
        (0, "standard", "unknown"),
        (1, "predicted", "unpublished"),
        (-1, "predicted", "unknown"),
    ],
)
def test_lineup_must_be_confirmed_strictly_before_cutoff_and_absence_needs_an_original(delta, mode, expected):
    game = {"league": "epl", "fixture_id": "5", "home_id": "1", "away_id": "2", "kickoff": TIP.isoformat()}
    at = CUT + timedelta(seconds=delta)
    url = archive.sources.match_url("5")
    request = archive.operating._request(url, None)
    ref = {"sha256": "a" * 64, "receipt_sha256": "b" * 64, "received_at": at.isoformat()}

    def team(start, team_id):
        return {"id": team_id, "starters": [{"id": str(n)} for n in range(start, start + 11)]}

    body = {
        "general": {"matchId": "5", "matchTimeUTCDate": TIP.isoformat(), "started": False, "finished": False},
        "header": {"status": {"started": False}, "teams": [{"id": "1"}, {"id": "2"}]},
        "content": {
            "lineup": {"lineupType": mode, "matchId": "5", "homeTeam": team(1, "1"), "awayTeam": team(12, "2")}
        },
    }
    originals = SimpleNamespace(by_request=lambda *args: [(ref, {"request": request})], body=lambda _: body)
    assert archive.lineup_status(game, originals)["status"] == expected
    body["header"]["teams"].reverse()
    assert archive.lineup_status(game, originals)["status"] == "unknown"


def test_decisions_use_complete_fixtures_and_report_unknowns_separately():
    slots = {s: {"complete": True, "book_receipt": "f" * 64, "gaps": []} for s in ("forward", "closing")}
    listed = {"status": "listed"}
    soccer = focus.summarize_fixture("epl", listed, {"status": "unpublished"}, slots)
    basketball = focus.summarize_fixture("nba", listed, {"status": "not_applicable"}, slots)
    pending = focus.summarize_fixture("epl", listed, {"status": "unknown"}, slots)
    assert soccer["complete"] and basketball["applicable"] == ["forward", "closing"] and not pending["complete"]
    no_listing = soccer | {"listing": {"status": "unlisted"}}
    query_failure = soccer | {"listing": {"status": "unknown"}}
    league = focus.summarize_league([soccer] * 3 + [pending, no_listing])
    assert (league["scheduled"], league["listed"], league["complete_games"], league["status"]) == (
        5,
        4,
        3,
        "passed",
    )
    assert focus.summarize_league([soccer, pending])["status"] == "below_target"
    assert focus.summarize_league([soccer, query_failure])["status"] == "insufficient_evidence"
    empty = {"new": focus.summarize_league([])}
    parts = {league: empty for league in focus.registration()[0]["focus_leagues"]}
    parts["epl"] = {"new": focus.summarize_league([soccer] * 9 + [pending])}
    assert archive.week_result(parts, date(2026, 11, 30))["status"] == "passed"
    parts["epl"] = {"new": focus.summarize_league([soccer] * 8 + [pending] * 2)}
    assert archive.week_result(parts, date(2026, 11, 30))["status"] == "below_target"


def test_natural_weekly_archive_waits_for_both_closed_originals_and_preserves_all_legacy_leagues(monkeypatch):
    first = date(2026, 11, 30)
    leagues = focus.registration()[0]["focus_leagues"]
    documents = {}

    class Store:
        def keys(self, prefix):
            return {k for k in documents if k.startswith(prefix)}

        def latest(self, key):
            return documents.get(key)

        def records(self, prefix, *, with_sha256):
            return [(k, documents[k], "d" * 64) for k in sorted(self.keys(prefix))]

        def save(self, key, value):
            return documents.setdefault(key, value)

    store = Store()
    assert archive.seal_next(store, TIP) is None and not documents
    monkeypatch.setattr(archive, "league_part", lambda *args: {"new": focus.summarize_league([])})
    for delta in (0, 1):
        week = first + timedelta(weeks=delta)
        now = datetime.combine(week + timedelta(days=7), datetime.min.time(), tzinfo=UTC)
        stamp = week.isoformat()
        for l in leagues:
            documents[archive.LEAGUE_WEEK_PREFIX + stamp + "/" + l] = {"old": True}
        old = {
            "week_start_utc": stamp,
            "leagues": {l: {"leagues": {l: {"scheduled": 0, "all_three_complete": 0}}} for l in [*leagues, "cbb"]},
        }
        documents[archive.WEEKLY_PREFIX + stamp] = old
        for _ in leagues:
            assert archive.seal_next(store, now) is None
        assert archive.seal_next(store, now) == stamp
        result = documents[archive.WEEK_PREFIX + stamp]
        assert documents[archive.WEEKLY_PREFIX + stamp] is old and "cbb" in result["legacy_all_leagues"]
        assert ("two_complete_weeks" in result) is bool(delta)
    assert result["two_complete_weeks"]["status"] == "insufficient_evidence"
    assert result["two_complete_weeks"]["first_week_sha256"] == "d" * 64
    # Supply the same legacy fields as a real league part for rendering.
    for part in result["leagues"].values():
        part["old"] = {"all_three_complete": 0}
    rendered = archive.render(result)
    assert "连续两个完整周的判定为 insufficient_evidence" in rendered
    assert "2026-11-30 为 no_listed_games" in rendered and "2026-12-07 为 no_listed_games" in rendered
    assert "已证盘口未变" in rendered
