from collections import Counter
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import football_focus as focus
from polymarket_alpha_lab.papersim import approved_domestic_model
from tools.sports_paper_handoff.league_coverage.tests.test_football_coverage import NOW, TIP, fixture


def test_focus_binds_the_independent_schedule_and_verified_model_to_the_same_fixture(monkeypatch):
    row = fixture("bun")
    for field in ("fixture_id", "fotmob_league_id", "fotmob_home_id", "fotmob_away_id"):
        row["info"].pop(field, None)
    calendar = {"source": "openligadb", "snapshot_sha256": "a" * 64}
    model = {"fotmob_match_id": "111", "fotmob_league_id": "54", "fotmob_home_id": "42", "fotmob_away_id": "53",
             "lineage": {"calendar_sha256": "a" * 64, "model_receipt_sha256": "b" * 64}}
    monkeypatch.setattr(approved_domestic_model, "read_projection", lambda *_: (model, "verified projection"))
    enriched, _, projection = focus._verified_projection(None, row, NOW, calendar)
    assert projection == "verified projection"
    assert focus.forward._foot_id(enriched["info"]) == ("111", "54", "42", "53")
    assert not row["info"].get("fixture_id")
    assert focus._verified_projection(None, row, NOW, dict(calendar, snapshot_sha256="d" * 64)) is None
    row["info"]["fotmob_home_id"] = "53"
    assert focus._verified_projection(None, row, NOW, calendar) is None


def test_held_lineup_source_is_never_requested_after_real_price_screen_path(monkeypatch):
    row = fixture("bun")
    projection = ({"sha256": "a" * 64}, (), (1.3, 1.1))
    report = {"fixture_key": row["id"], "league": "bun", "calendar_source": {"status": "paused"},
              "research_observation": {"status": "verified_model_for_price_screen"}}
    game = focus.Fixture(row, (projection,), report)
    option = SimpleNamespace(token_id="t")
    market = SimpleNamespace(id="m", condition_id="c", kind="match_winner", line=None, team_side=None,
                             options=[option], raw={})
    monkeypatch.setattr(focus.admission, "active_scopes", lambda _: {focus._scope(game, market, focus._version(projection))})
    monkeypatch.setattr(focus, "_inventory", lambda *_: ([game], [report], Counter(scheduled=1, fresh_model=1)))
    monkeypatch.setattr(focus.forward, "_markets", lambda *_: ([market], True))
    monkeypatch.setattr(focus.preference, "read_paired_books", lambda *a, **kw: {})
    monkeypatch.setattr(focus, "_paired_books", lambda *_: {"t": {}})
    monkeypatch.setattr(focus, "_screen", lambda *_: (("price pass",), ()))
    monkeypatch.setattr(focus, "CalendarAccess", lambda _: SimpleNamespace(status=lambda: {"status": "paused"}))
    monkeypatch.setattr(focus.players, "read_match", lambda *_: pytest.fail("held source was contacted"))
    monkeypatch.setattr(focus.feed, "_verify_live_contract", lambda *_: pytest.fail("blocked candidate advanced"))
    result = focus.scan(MagicMock(), NOW, TIP)
    assert result["candidates"] == []
    assert report["listing_screen_passes"] == 1
    assert report["status"] == "lineup_source_paused"
    assert report["research_observation"]["status"] == "price_screen_passed_lineup_source_paused"
