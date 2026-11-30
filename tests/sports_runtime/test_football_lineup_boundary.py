"""The original pre-opening comparison on the football evidence implementation."""

from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim.football_evidence import public_data as feed
from polymarket_alpha_lab.papersim.football_evidence.clubs import details_url


def fixture(seed, kickoff):
    return {
        "id": f"football-{seed}", "sport": "football", "watch": True, "state": "scheduled",
        "kickoff": feed.utc_iso(kickoff), "league": "epl", "league_name": "英超",
        "home": f"Home Team {seed}", "away": f"Away Team {seed}", "home_id": str(seed + 10),
        "away_id": str(seed + 30), "base_slug": f"epl-home-away-{seed}", "game_id": str(seed + 100),
        "fixture_id": str(seed + 200), "fotmob_league_id": "47",
        "fotmob_home_id": str(seed + 210), "fotmob_away_id": str(seed + 230),
    }


def lineup(info, observed, *, lineup_type="confirmed", home_starts=2):
    evidence = {
        "fixture_id": info["fixture_id"], "kickoff": info["kickoff"],
        "team_ids": [info["fotmob_home_id"], info["fotmob_away_id"]],
        "source": details_url(info["fixture_id"]),
        "observed_at": feed.utc_iso(observed), "lineup_type": lineup_type,
        "lineups": [
            {"starters": sorted(str(n) for n in range(home_starts, home_starts + 11)), "formation": "4-4-2", "absences": {}},
            {"starters": sorted(str(n) for n in range(24, 35)), "formation": "4-3-3", "absences": {}},
        ],
    }
    return evidence | {"sha256": feed.document_digest(evidence)}


def test_preopening_confirmation_reaches_regular_evidence():
    kickoff = datetime(2026, 11, 23, 18, tzinfo=UTC)
    opening = kickoff - timedelta(minutes=30)
    info = fixture(1, kickoff)
    frozen = lineup(info, opening - timedelta(minutes=15))
    older = lineup(info, kickoff - timedelta(hours=3), lineup_type="predicted", home_starts=1)
    saved = dict(info, review_context=older, **{feed.CONFIRMED_BASELINE: frozen})
    assert feed.confirmed_baseline(saved, frozen)
    present = lineup(info, opening)
    assert feed._news(saved, present, opening, lambda: opening)[1] == "verified"
    assert feed._news(saved, frozen, opening, lambda: opening)[1] == "lineups_unconfirmed"
    changed, reason = feed._news(saved | {feed.CONFIRMED_BASELINE: present}, present, opening, lambda: opening)
    assert reason == "news_changed" and "home_starters_changed" in changed.blockers
    real_change = lineup(info, opening, home_starts=3)
    assert feed._news(saved, real_change, opening, lambda: opening)[1] == "news_changed"
    unknown = lineup(info, opening, lineup_type="predicted")
    assert feed._news(saved, unknown, opening, lambda: opening)[1] == "lineups_unconfirmed"
