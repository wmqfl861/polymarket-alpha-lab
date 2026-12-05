from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import football_daily
import football_focus as focus
from tools.sports_paper_handoff.league_coverage.tests.test_football_coverage import NOW, TIP, fixture


@pytest.mark.parametrize("state,has_model,expected", [
    ("fresh", False, "verified_calendar_model_inputs_missing"),
    ("fresh", True, "scope_not_admitted"),
    ("historical", True, "calendar_source_paused"),
    ("unchecked", True, "calendar_source_paused"),
])
def test_existing_focus_inventory_uses_the_approved_calendar_only_for_qualified_fixtures(monkeypatch, state, has_model, expected):
    row = fixture("epl")
    observed = NOW-timedelta(minutes=3)
    row["approved_calendar"] = {"sha256": "d"*64}
    view = {"sha256": "d"*64, "sources": {"openligadb": {
        "state": state, "reasons": [] if state == "fresh" else ["expired_source_http_receipt"],
        "valid_until": (observed + focus.model.MODEL_AGE).isoformat(),
        "receipt": {"sha256": "a"*64, "http_received_at": observed.isoformat(), "batch_id": 3}}}}
    def match(payload, wanted, tick):
        assert payload == row["approved_calendar"] and wanted is row and tick == NOW
        return view
    monkeypatch.setattr(football_daily, "_approved_calendar_module", lambda: SimpleNamespace(bound_snapshot=match))
    monkeypatch.setattr(focus.european, "read_references", lambda *_: {
        "archive_only": [], "by_fixture": {}, "leagues": focus.european._league_summary()})
    monkeypatch.setattr(focus, "CalendarAccess", lambda _: SimpleNamespace(
        status=lambda: {"status": "paused", "http_status": 401}))
    monkeypatch.setattr(focus, "_research_observations", lambda *_: None)
    monkeypatch.setattr(focus, "football_predictions", lambda *a, **kw: {
        "probabilities": {}, "reason_code": "model_input_not_verified"})
    monkeypatch.setattr(focus.feed, "_paper_projections", lambda *_: (({"sha256": "c"*64},),) if has_model else ())
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [row]
    ready, reports, _ = focus._inventory(db, NOW, TIP, set())
    assert ready == []
    report, = reports
    assert report["calendar_source"]["http_status"] == 401
    assert report["approved_calendar_sources"]["openligadb"]["state"] == state and report["status"] == expected
    if state == "fresh":
        assert report["qualified_calendar"]["valid_until"] == focus.feed.utc_iso(observed + focus.model.MODEL_AGE)
    if not has_model:
        assert report["model_input_reason"] == "model_input_not_verified"


def test_focus_caps_openfootball_at_verified_branch_expiry(monkeypatch):
    row = fixture("epl")
    row["approved_calendar"] = {}
    expiry = NOW + timedelta(seconds=20)
    source = {"state": "fresh", "reasons": [], "valid_until": expiry.isoformat(),
              "receipt": {"http_received_at": NOW.isoformat(), "sha256": "a" * 64, "batch_id": 3}}
    view = {"sha256": "d" * 64, "sources": {"openfootball": source}}
    monkeypatch.setattr(football_daily, "_approved_calendar_module",
                        lambda: SimpleNamespace(bound_snapshot=lambda *_: view))
    assert focus._approved_calendar(row, NOW)[1]["valid_until"] == focus.feed.utc_iso(expiry)
    assert focus._approved_calendar(row, expiry + timedelta(microseconds=1))[1] is None
    source.pop("valid_until")
    assert focus._approved_calendar(row, NOW)[1] is None


def test_independent_calendar_and_missing_supplement_remain_visible_without_a_formal_candidate(monkeypatch):
    row = fixture("por")
    state = {"status": "active"}
    base = {"fixture_key": row["id"], "league": "por", "status": "research_only", "calendar_source": state,
            "reference_forecast": {"probabilities": {"home": .44}},
            "research_observation": {"amount_cny": 0, "status": "sealed_research_window"}, "formal_recommendation": False}
    standalone = {**base, "fixture_key": "calendar-only", "market_fixture_bound": False}
    monkeypatch.setattr(focus.european, "read_references", lambda *_: {
        "by_fixture": {row["id"]: base}, "archive_only": [standalone], "leagues": focus.european._league_summary()})
    monkeypatch.setattr(focus, "CalendarAccess", lambda *_: pytest.fail("independent fixture used the seven-league source"))
    monkeypatch.setattr(focus, "_research_observations", lambda *_: None)
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [row]
    ready, reports, counts = focus._inventory(db, NOW, TIP, set())
    assert ready == [] and len(reports) == counts["scheduled"] == 2
    assert reports[0]["approved_calendar"]["reason"] == "no_verified_calendar_source"
    assert reports[0]["approved_calendar"]["snapshot_state"] == "not_received"
    assert reports[1]["approved_calendar"]["reason"] == "market_fixture_unbound"
    assert all(report["calendar_source"] == state and report["formal_recommendation"] is False for report in reports)
    assert "approved_calendar" not in base and "approved_calendar" not in standalone


def test_changed_calendar_on_price_recheck_excludes_the_candidate(monkeypatch):
    row = fixture("epl")
    key = row["id"]
    entry = {"fixture_key": key, "market_id": "m", "token_id": "t", "direction": "Home", "model_version": "v",
             "league_code": "epl", "market_kind": "match_winner", "line": None, "team_side": None,
             "kickoff": TIP, "revision": row["revision"], "independent_identity": ("1","2","3","4"),
             "valid_until": TIP, "approved_calendar": {"snapshot_sha256": "a"*64}}
    monkeypatch.setattr(focus, "_read_current", lambda *_: {key: row})
    monkeypatch.setattr(focus.preference, "focus_rank", lambda *_: (1,))
    monkeypatch.setattr(focus.preference, "review_status", lambda *_: "current")
    monkeypatch.setattr(focus.admission, "scope_key", lambda *_: "registered")
    monkeypatch.setattr(focus.admission, "active_scopes", lambda *_: {"registered"})
    monkeypatch.setattr(focus.forward, "_foot_id", lambda *_: entry["independent_identity"])
    monkeypatch.setattr(focus, "_approved_calendar", lambda *_: ({}, None))
    reports = {key: {"status": "checking"}}
    assert not focus._still_current([entry], MagicMock(), lambda: NOW, reports)
    assert reports[key]["status"] == "calendar_changed_on_recheck"
