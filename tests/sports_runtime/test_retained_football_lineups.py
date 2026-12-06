"""Independent pre-opening originals and a fresh forecast-window lineup."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store, store_psycopg
from polymarket_alpha_lab.papersim.football_evidence import clubs, collect, public_data as feed, retained_lineups as retained
from polymarket_alpha_lab.papersim.sports_focus_archive import Originals
from tests.test_papersim_report_store_native import _managed_test_postgres, repo  # noqa: F401

from .test_football_lineup_boundary import fixture


KICKOFF = datetime(2026, 11, 29, 21, 30, tzinfo=UTC)
OPENING = KICKOFF - timedelta(minutes=30)
BEFORE = OPENING - timedelta(seconds=49)
NOW = OPENING + timedelta(seconds=18)


def details(info, mode="standard", provider="optaSdapi"):
    squads = {}
    for index, side in enumerate(("home", "away"), start=1):
        players = [{"id": 100 * index + i, "positionId": 11 if i == 1 else 12} for i in range(1, 12)]
        squads[side + "Team"] = {"id": info["fotmob_" + side + "_id"], "formation": "4-4-2",
                                 "starters": players, "unavailable": [{"id": 100 * index + 12,
                                    "unavailability": {"type": "injury", "lastUpdated": feed.utc_iso(BEFORE)}}]}
    teams = [{"id": info["fotmob_home_id"]}, {"id": info["fotmob_away_id"]}]
    return {"ongoing": False, "general": {"matchId": info["fixture_id"], "leagueId": info["fotmob_league_id"],
                "matchTimeUTCDate": info["kickoff"], "homeTeam": teams[0], "awayTeam": teams[1],
                "started": False, "finished": False},
            "header": {"teams": teams, "status": {"started": False, "cancelled": False, "finished": False,
                                                   "utcTime": info["kickoff"]}},
            "content": {"lineup": {"matchId": info["fixture_id"], "lineupType": mode, "source": provider, **squads}}}


def review(monkeypatch, info, current, snapshots, *, at=NOW, now=NOW):
    general, status, _ = clubs._prematch_identity(current)
    match = current, general, status, at
    context = feed._lineup_evidence(current, info, at, clubs.details_url(info["fixture_id"]))
    proof = {}
    monkeypatch.setattr(retained, "_managed_baselines", lambda fx, opening: snapshots)
    _, state = retained.forward_review(info, match, context, OPENING, lambda: now, proof)
    return state, proof


def snapshot(info, payload, at):
    ctx = retained._official(payload, info, at)
    raw = json.dumps(payload).encode()
    return retained.ArchivedLineup(ctx, {"sha256": sha256(raw).hexdigest(),
            "receipt_sha256": sha256((at.isoformat() + " example").encode()).hexdigest(), "received_at": at.isoformat()})


@pytest.mark.parametrize("league, league_id", [("epl", "47"), ("por", "61"), ("bra", "268")])
def test_distinct_receptions_and_no_fixture_mutation(monkeypatch, league, league_id):
    info = fixture(1, KICKOFF) | {"league": league, "fotmob_league_id": league_id}
    payload = details(info)
    earlier = snapshot(info, payload, BEFORE)
    state, audit = review(monkeypatch, info, payload, [earlier])
    assert state == "verified" and audit["baseline_digest"] == earlier.context["sha256"]
    assert audit["retained_baseline_original"] == earlier.reference
    assert audit["current_digest"] != audit["baseline_digest"]
    assert feed.CONFIRMED_BASELINE not in info
    assert review(monkeypatch, info, payload, [earlier], at=BEFORE)[0] == "news_baseline_missing"
    stale = dict(earlier.context, kickoff=feed.utc_iso(KICKOFF - timedelta(days=1)))
    old_revision = info | {feed.CONFIRMED_BASELINE: stale, feed.INITIAL_CONFIRMED_LINEUP: stale}
    assert review(monkeypatch, old_revision, payload, [earlier])[0] == "verified"


def test_intervening_personnel_change_and_existing_hold_are_preserved(monkeypatch):
    info = fixture(1, KICKOFF)
    final = details(info)
    different = deepcopy(final)
    different["content"]["lineup"]["awayTeam"]["starters"][-1]["id"] = 295
    original, changed, latest = (snapshot(info, payload, BEFORE + timedelta(seconds=k))
                                 for k, payload in enumerate((final, different, final)))
    state, audit = review(monkeypatch, info, final, [original, changed, latest])
    assert (state, audit["retained_baseline_original"], audit["retained_first_confirmed_original"]) == (
        "news_changed", changed.reference, original.reference)
    state, audit = review(monkeypatch, dict(info, review_context=changed.context), final, [latest])
    assert state == "news_changed" and "retained_baseline_original" not in audit


@pytest.mark.parametrize("records,status", [([], "missing"), (None, "unavailable")])
def test_missing_or_unreadable_archive_retains_the_original_hold(monkeypatch, records, status):
    info = fixture(1, KICKOFF)
    state, audit = review(monkeypatch, info, details(info), records)
    assert state == "news_baseline_missing" and audit["retained_baseline_status"] == status
    assert audit["baseline_digest"] is None


@pytest.mark.parametrize("fresh", [True, False])
def test_forward_capture_records_receipt_only_with_an_independent_current_match(monkeypatch, fresh):
    info = fixture(1, KICKOFF)
    fx = {"info": info, "id": info["id"], "kickoff": KICKOFF, "revision": 1, "completed_versions": []}
    payload = details(info)
    earlier = snapshot(info, payload, BEFORE)
    options = tuple(feed.Selection(side, side, token, side, None) for side, token in (("Over", "41"), ("Under", "42")))
    raw = {"slug": "epl-example-total", "description": "regular time", "outcomes": ["Over", "Under"],
           "clobTokenIds": ["41", "42"]}
    market = feed.Market("epl-example", raw, "91", "0x" + "c" * 64, "total", 2.5, None, options)
    monkeypatch.setattr(collect, "_markets", lambda *_: ([market], True))
    monkeypatch.setattr(collect, "_market_data", lambda *_: (None, None))
    monkeypatch.setattr(collect, "_books", lambda *_: {})
    def read_archive(*_):
        assert fresh
        return [earlier]
    monkeypatch.setattr(retained, "_managed_baselines", read_archive)
    header = payload["header"]["status"]
    match = (payload, payload["general"], header, NOW) if fresh else None
    captures, _, _ = collect._capture(fx, NOW, {}, set(), get_match=lambda *_: match)
    assert len(captures) == 2
    for _, observation in captures:
        proof = observation["evidence"]["lineup_review"]
        assert observation["decision"] == "unavailable"
        assert "model_input_unavailable" in observation["reason_codes"]
        if fresh:
            assert proof["basis"] == "verified" and proof["retained_baseline_original"] == earlier.reference
        else:
            assert proof["basis"] == "news_baseline_missing" and "retained_baseline_original" not in proof


@pytest.mark.parametrize("issue", ["predicted", "previous", "absence_unknown", "duplicate", "starter_out",
                                   "stale", "at_end", "wrong_teams", "invalid_id", "future_absence"])
def test_unknown_or_stale_current_cannot_open_archive(monkeypatch, issue):
    info = fixture(1, KICKOFF)
    payload = details(info)
    lineup = payload["content"]["lineup"]
    home, away = lineup["homeTeam"], lineup["awayTeam"]
    if issue == "predicted":
        lineup["lineupType"] = "predicted"
    elif issue == "previous":
        lineup["source"] = "lastStartingLineups"
    elif issue == "absence_unknown":
        del away["unavailable"]
    elif issue == "duplicate":
        away["starters"][-1]["id"] = home["starters"][-1]["id"]
    elif issue == "starter_out":
        home["unavailable"][0]["id"] = home["starters"][0]["id"]
    elif issue == "wrong_teams":
        payload["header"]["teams"].reverse()
    elif issue == "invalid_id":
        away["starters"][-1]["id"] = 0
    elif issue == "future_absence":
        home["unavailable"][0]["unavailability"]["lastUpdated"] = feed.utc_iso(NOW + timedelta(seconds=1))
    now = NOW + feed.BOOK_AGE + timedelta(seconds=1) if issue == "stale" else NOW
    if issue == "at_end":
        now = KICKOFF - timedelta(minutes=20)
    state, audit = review(monkeypatch, info, payload, [], now=now)
    assert state == "news_baseline_missing" and "retained_baseline_status" not in audit


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="explicit native papersim proof is opt-in")
def test_registered_receipt_lookup_honors_exact_request_clock_and_conflicts(repo, monkeypatch):
    root = repo[0]
    info = fixture(1, KICKOFF)
    url = clubs.details_url(info["fixture_id"])
    payload = details(info)
    with _managed_test_postgres(root, monkeypatch) as (_, conn):
        store = euro_soccer_store.StudyStore(conn)

        def seal(when, body, route=url):
            monkeypatch.setattr(euro_soccer_store, "_utc_now", lambda: when)
            monkeypatch.setattr(euro_soccer_store, "_download", lambda request: json.dumps(body).encode())
            return store.fetch(route)

        seal(BEFORE - timedelta(minutes=1), details(info, "lastStarting11", "lastStartingLineups"))
        seal(BEFORE, payload, clubs.details_url("987"))
        valid = seal(BEFORE, payload)
        seal(OPENING, payload)
        with store_psycopg.d1_read_view(conn):
            reader = Originals(conn)
            assert retained.read_baselines(reader, info, BEFORE) == []
            assert retained.read_baselines(reader, info | {"fotmob_league_id": "61"}, NOW) == []
            rows = retained.read_baselines(reader, info, NOW)
            assert [row.reference["receipt_sha256"] for row in rows] == [valid.receipt_sha256]
            assert rows[0].reference["sha256"] == valid.sha256
        monkeypatch.setenv("PAL_PREDICTION_STUDY_ROOT", str(root))
        assert retained._managed_baselines(info, OPENING) == rows
        changed = deepcopy(payload)
        changed["content"]["lineup"]["awayTeam"]["starters"][-1]["id"] = 299
        seal(BEFORE, changed)
        with store_psycopg.d1_read_view(conn), pytest.raises(ValueError, match="conflicting_receipts"):
            retained.read_baselines(Originals(conn), info, OPENING)
        assert retained._managed_baselines(info, OPENING) is None
