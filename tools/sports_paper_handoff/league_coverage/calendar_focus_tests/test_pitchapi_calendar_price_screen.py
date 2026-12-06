from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import football_focus as focus
from tests.test_sports_football_pitchapi_focus import NOW, KICK, archive, fixture
from polymarket_alpha_lab.papersim.football_scan.pitchapi_focus import verified_calendars


@pytest.mark.parametrize("numeric_pass", [False, True])
def test_verified_source_reaches_actual_price_screen_and_held_lineup_never_reaches_a_candidate(monkeypatch, numeric_pass):
    row = fixture()
    row.update(missing_scans=0, entered=False)
    row["info"].update(fixture_id="111", fotmob_league_id="57", fotmob_home_id="42", fotmob_away_id="53")
    read, *_ = archive()
    proof = verified_calendars([row], NOW, read)[row["id"]]
    monkeypatch.setattr(focus, "_attach_pitchapi_calendars", lambda rows, _: [r.update(verified_pitchapi_calendar=proof) for r in rows])
    monkeypatch.setattr(focus, "CalendarAccess", lambda _: SimpleNamespace(status=lambda: {"status": "paused", "http_status": 401}))
    monkeypatch.setattr(focus.european, "read_references", lambda *_: {
        "archive_only": [], "by_fixture": {}, "leagues": focus.european._league_summary()})
    monkeypatch.setattr(focus, "_research_observations", lambda *_: None)
    monkeypatch.setattr(focus, "football_predictions", lambda *a, **kw: {
        "basis": "attached_team_model", "probabilities": {"home": .61}, "models": []})
    projection = ({"sha256": "e" * 64}, (), (1.3, 1.1))
    monkeypatch.setattr(focus.feed, "_paper_projections", lambda *_: [projection])
    option = SimpleNamespace(token_id="1", side="yes", outcome="home")
    other = SimpleNamespace(token_id="2", side="no", outcome="home_no")
    market = SimpleNamespace(id="55", condition_id="c", kind="match_winner", line=None, team_side=None,
                             options=[option, other], raw={})
    scope = focus._scope(focus.Fixture(row, (projection,), {}), market, focus._version(projection))
    monkeypatch.setattr(focus.admission, "active_scopes", lambda _: {scope})
    monkeypatch.setattr(focus.forward, "_markets", lambda *_: ([market], True))
    monkeypatch.setattr(focus.preference, "read_paired_books", lambda *a, **kw: {})
    monkeypatch.setattr(focus, "_paired_books", lambda *_: {
        "1": {"asks": [(0.42, 10)], "observed_at": NOW, "sha256": "c" * 64},
        "2": {"asks": [(0.59, 20)], "observed_at": NOW, "sha256": "d" * 64}})
    monkeypatch.setattr(focus, "_screen", lambda *_: ((True,), ()) if numeric_pass else (None, ("net_edge",)))
    monkeypatch.setattr(focus.feed, "_lineup_source_block", lambda _: "lineup_source_paused")
    monkeypatch.setattr(focus.players, "read_match", lambda *_: pytest.fail("paused provider contact"))
    monkeypatch.setattr(focus.feed, "_verify_live_contract", lambda *_: pytest.fail("price-only observation advanced"))
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [row]
    results = focus.scan(db, NOW, KICK)
    assert not results["candidates"]
    report = results["fixtures"][0]
    assert report["status"] == "price_only" and report["personnel_status"] == "lineup_source_paused"
    assert report["listing_screen_passes"] == (2 if numeric_pass else 0)
    assert [p["best_ask"] for p in report["price_observations"]] == [.42, .59]
    assert report["qualified_calendar"]["snapshot_sha256"] == proof["snapshot_sha256"]
