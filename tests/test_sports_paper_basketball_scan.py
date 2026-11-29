"""Exercise the basketball scanner through default collection, including its isolated PostgreSQL fixture."""

from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim.basketball_scan import league_feed
from tests.test_sports_paper_runtime_adoption import native


def test_duplicate_game_listings_keep_the_home_side_and_both_event_references():
    observed = datetime(2026, 11, 29, 12, tzinfo=UTC)
    event = {
        "id": "102",
        "gameId": "510",
        "slug": "nba-atl-cha-2026-11-29",
        "startTime": (observed + timedelta(hours=2)).isoformat(),
        "sport": {"sport": "nba"},
        "teams": [
            {"id": "11", "name": "Atlanta Hawks", "ordering": "away"},
            {"id": "12", "name": "Charlotte Hornets", "ordering": "home"},
        ],
    }
    more = dict(event, id="103", parentEventId="102", slug=event["slug"] + "-more-markets")
    inputs = {"102": event, "103": more}
    tags = {event_id: set() for event_id in inputs}
    fixtures, rejected = league_feed._identities(inputs, tags, {}, observed, observed + timedelta(days=1))
    assert rejected == 0
    assert len(fixtures) == 1
    assert fixtures[0]["home"] == "Charlotte Hornets" and fixtures[0]["away"] == "Atlanta Hawks"
    assert [entry["id"] for entry in fixtures[0]["events"]] == ["102", "103"]
    inputs["103"] = dict(more, gameId="511")
    assert league_feed._identities(inputs, tags, {}, observed, observed + timedelta(days=1)) == ([], 2)


def test_registered_basketball_scan_keeps_fixture_queue_and_cache_parity(native, tmp_path, monkeypatch):
    from tools.sports_paper_handoff.fx48.basketball_scan.compare_native import (
        test_ordinary_basketball_scan_parity,
    )

    test_ordinary_basketball_scan_parity(native, tmp_path, monkeypatch)
