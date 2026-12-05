from datetime import timedelta
from unittest.mock import MagicMock

import pytest

import football_focus as focus
from tests import test_sports_research_fill as originals


NOW, TIP = originals.NOW, originals.TIP


@pytest.fixture(autouse=True)
def research_archive(monkeypatch):
    monkeypatch.setattr(focus.european, "read_references", lambda *_: {
        "by_fixture": {}, "archive_only": [], "leagues": focus.european._league_summary()})


def fixture(league):
    base = originals.scenario("epl")[0]["info"]
    info = {**base, "id": f"game-{league}", "league": league}
    return {"id": info["id"], "info": info, "revision": 3, "kickoff": TIP, "last_seen": NOW,
            "fixture_state": "scheduled", "missing_scans": 0, "registered_source_id": info["id"], "entered": False}


def assessment(row):
    m = {"model_version": "soccer-r23", "observed_at": (NOW - timedelta(days=2)).isoformat(),
         "sha256": "f" * 64, "basis": "archived_team_model"}
    doc = {"fixture_id": row["id"], "revision": row["revision"], "league": row["info"]["league"],
           "sport": "football", "home": row["info"]["home"], "away": row["info"]["away"], "kickoff": TIP.isoformat(),
           "forecast": {"basis": "archived_team_model", "probabilities": {"home": .65}, "models": [m]}}
    return {**doc, "recorded_at": (NOW - timedelta(seconds=2)).isoformat(), "sha256": focus.fixture_predictions._digest(doc)}


def test_pause_and_missing_research_are_visible_for_all_registered_leagues(monkeypatch):
    pause = {"status": "paused", "category": "http_refused", "http_status": 401, "since_utc": NOW.isoformat(),
             "pause_sha256": "a" * 64}
    epl, bra, unknown, extra = [fixture(league) for league in ("epl", "bra", "xx", "xy")]
    extra["info"]["research"] = {"unregistered_input": True}
    epl["published"] = assessment(epl)
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [epl, bra, unknown, extra]
    monkeypatch.setattr(focus.CalendarAccess, "status", lambda _: pause)
    monkeypatch.setattr(focus, "CalendarEvents", lambda db: None)
    monkeypatch.setattr(focus.players, "read_match", lambda *_: pytest.fail("source call during pause"))
    monkeypatch.setattr(focus.forward, "_markets", lambda *_: pytest.fail("ineligible fixture requested markets"))
    scopes = {("epl", "total", 2.5, None, "soccer-r23")}
    monkeypatch.setattr(focus.admission, "active_scopes", lambda _: scopes)
    report = focus.scan(db, NOW, TIP)
    coverage = report["book_diagnostics"]["league_coverage"]
    assert set(coverage) == set(focus.feed.MODELED_LEAGUES) | set(focus.research.COMPETITIONS) | set(focus.european.LEAGUES)
    assert report["scheduled_fixtures"] == 4 and not report["candidates"]
    assert next(r for r in report["fixtures"] if r["league"] == "xy")["status"] == "research_league_not_registered"
    assert all(r["league"] != "xx" for r in report["fixtures"])
    assert coverage["epl"]["formal_scopes"] == 1
    assert coverage["epl"]["calendar_source"] == pause
    assert coverage["epl"]["archived_team_models"] == 1 and coverage["epl"]["fresh_team_models"] == 0
    assert coverage["bra"]["zero_stake_states"] == {"research_forecast_missing": 1}
    assert coverage["bra"]["scheduled"] == 1 and coverage["uru1"]["scheduled"] == 0
    assert report["book_diagnostics"]["coverage_issues"] == {"calendar_source_paused": 1, "model_unavailable": 1}
    epl_report = next(r for r in report["fixtures"] if r["league"] == "epl")
    assert epl_report["reference_forecast"]["probabilities"] == {"home": .65}
    assert epl_report["reference_forecast"]["report_only"] is True


def test_european_archive_is_report_only_and_market_aliases_count_once(monkeypatch):
    row, alias = fixture("por"), fixture("por")
    alias["id"] = "other-por-market"
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [row, alias]
    seen = []
    def archived(rows, clock, end):
        seen.append((len(rows), clock, end))
        base = dict(league="por", status="independent_fixture_ambiguous",
                    reference_forecast={"probabilities": {}, "report_only": True},
                    research_observation={"status": "independent_fixture_ambiguous", "amount_cny": 0})
        old = dict(league="nor", fixture_key="archive-only", status="research_only",
                   reference_forecast={"basis": "archived_european_research_baseline", "probabilities": {"home": .39},
                                       "report_only": True}, research_observation={"status": "sealed_research_window"})
        return {"by_fixture": {r["id"]: dict(base, fixture_key=r["id"], count_as_distinct_fixture=i==0)
                               for i, r in enumerate(rows)}, "archive_only": [old],
                "leagues": focus.european._league_summary()}
    monkeypatch.setattr(focus.european, "read_references", archived)
    monkeypatch.setattr(focus.admission, "active_scopes", lambda _: frozenset())
    report = focus.scan(db, NOW, TIP)
    assert seen == [(2, NOW, TIP)] and len(report["fixtures"]) == 3
    assert report["scheduled_fixtures"] == 2 and report["fixtures_without_a_model"] == 1
    assert report["fixtures_checked"] == 0 and not report["candidates"]
    coverage = report["book_diagnostics"]["league_coverage"]
    assert coverage["por"]["scheduled"] == coverage["nor"]["scheduled"] == 1
    assert coverage["nor"]["archived_team_models"] == 1 and coverage["nor"]["formal_scopes"] == 0


@pytest.mark.parametrize("invalid", ["sha", "fixture", "future"])
def test_forecast_reference_rejects_wrong_fixture_time_and_content(invalid):
    row = fixture("epl")
    doc = assessment(row)
    if invalid == "sha":
        doc["forecast"]["probabilities"]["home"] = .9
    elif invalid == "fixture":
        row["revision"] += 1
    else:
        doc["recorded_at"] = (NOW + timedelta(seconds=1)).isoformat()
    assert focus._reference({**row, "published": doc}, NOW)["basis"] == "unavailable"


@pytest.mark.parametrize("eligible", [True, False])
def test_registered_score_model_without_a_formal_scope_goes_to_research_only(monkeypatch, eligible):
    row = fixture("bra")
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [row]
    model = MagicMock()
    model.projection = ({"sha256": "c" * 64}, (), (2,1))
    model.model_version = "registered-score-model"
    monkeypatch.setattr(focus.feed, "_paper_projections", lambda *_: (model,))
    monkeypatch.setattr(focus, "football_predictions", lambda *_a, **_k: {
        "basis": "registered_research_forecast", "probabilities": {"home": .64},
        "models": [{"model_version": model.model_version, "observed_at": NOW.isoformat(), "sha256": "c" * 64}]})
    def observe(rows, reports, at):
        assert rows == [row] and at == NOW
        reports[row["id"]]["research_observation"].update(
            status="eligible_zero_stake_observation" if eligible else "zero_stake_gates_failed")
    monkeypatch.setattr(focus, "_research_observations", observe)
    ready, reports, _ = focus._inventory(db, NOW, TIP, frozenset())
    assert ready == [] and reports[0]["status"] == "scope_not_admitted"
    assert reports[0]["reference_forecast"]["report_only"] is False
    assert reports[0]["research_observation"]["status"] == ("eligible_zero_stake_observation" if eligible else "zero_stake_gates_failed")


@pytest.mark.parametrize("state", ["eligible", "threshold", "empty", "damaged", "unavailable"])
def test_real_one_share_rule_replays_retained_winner_bytes_without_booking(monkeypatch, state):
    from polymarket_alpha_lab.papersim import store_psycopg, operating_sports_capture
    from tools.analysis import sports_research_positions as positions
    f, event, books, _ = originals.scenario("epl")
    row = {"id": f["fixture_key"], "info": f["info"], "revision": f["revision"], "kickoff": TIP, "last_seen": NOW,
           "fixture_state": "scheduled", "missing_scans": 0, "registered_source_id": f["fixture_key"]}
    if state == "threshold":
        books[-2:] = [originals.book("302", .11, .89), originals.book("301", .11, .89)]
    ev, bk = originals.event_envelope(event), originals.batch_envelope(books)
    ev["payload"] = ev.pop("event")
    if state == "damaged":
        bk["raw"] = b"{}"
    ref = {"fixture_key": row["id"], "revision": row["revision"], "event_receipt": ev["receipt_sha256"],
           "book_receipt": bk["receipt_sha256"], "market_id": "321"}
    db = MagicMock()
    def connect(_root):
        assert str(_root) == "/registered/research-root"
        if state == "unavailable":
            raise RuntimeError("offline")
        return db
    monkeypatch.setenv("PAL_PREDICTION_STUDY_ROOT", "/registered/research-root")
    monkeypatch.setattr(store_psycopg, "connect_managed", connect)
    monkeypatch.setattr(operating_sports_capture, "MarketStore", lambda _db: object())
    monkeypatch.setattr(positions, "recent_windows", lambda *_: [] if state == "empty" else [ref])
    monkeypatch.setattr(positions, "read_response", lambda _, digest: {ev["receipt_sha256"]: ev, bk["receipt_sha256"]: bk}[digest])
    monkeypatch.setattr(positions, "book_position", lambda *_a, **_k: pytest.fail("research preview wrote a position"))
    reports = {row["id"]: {"research_observation": {"status": "awaiting_registered_winner_books", "amount_cny": 0}}}
    focus._research_observations([row], reports, NOW)
    observation = reports[row["id"]]["research_observation"]
    expected = {"eligible": "eligible_zero_stake_observation", "threshold": "zero_stake_gates_failed",
                "damaged": "zero_stake_evidence_incomplete", "empty": "registered_winner_book_missing",
                "unavailable": "zero_stake_store_unavailable"}
    assert observation["status"] == expected[state]
    if state in {"threshold", "eligible"}:
        item, = observation["contracts"]
        assert item["book_receipt"] == bk["receipt_sha256"]
        assert {side["token_id"] for side in item["sides"]} == {"301", "302"}
        assert any(not side["reasons"] for side in item["sides"]) == (state == "eligible")
        assert bool(item["valid_until"]) == (state == "eligible")
    if state != "unavailable":
        db.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
