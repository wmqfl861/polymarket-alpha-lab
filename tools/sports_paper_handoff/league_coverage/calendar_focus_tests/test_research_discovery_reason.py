"""Exercise the watch explanation for retained and newly discovered research fixtures."""
from datetime import UTC, datetime, timedelta

import pytest

import football_feed as feed
from polymarket_alpha_lab.papersim.football_scan import public_data


def test_field_discovery_agrees_with_project_model_register_and_watch_scope():
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    leagues = ("por", "scop", "bel1", "nor", "tur", "bra", "uru1", "uzb1", "col2", "aseanc", "bel2", "epl")
    events = {str(i): {"id": str(i), "gameId": str(i), "slug": code + "-home-away-2026-12-06",
                       "startTime": (now + timedelta(hours=2)).isoformat(), "title": "Home vs. Away"}
              for i, code in enumerate(leagues, 1)}
    args = (events, events.keys(), now, now + timedelta(days=1), {})
    field, errors = feed._event_fixtures(*args)
    assert errors == 0 and len(field) == len(leagues)
    assert field == public_data._event_fixtures(*args)[0]


@pytest.mark.parametrize("league", ["por", "uzb1", "bel2"])
def test_research_discovery_reason_in_ordinary_review(league):
    tip = datetime(2026, 12, 6, 14, tzinfo=UTC)
    info = {"home": "Home", "away": "Away", "league": league, "reason": "联赛未纳入模型，仅观察"}
    review = feed._watch(info, tip, "unsupported_league")
    assert review["status"] == "watch"
    if league == "bel2":
        assert review["reason_code"] == "unsupported_league"
        assert "未纳入可用模型" in review["text"]
    else:
        assert review["reason_code"] == "formal_model_unavailable" and review["coverage_gap"]
        assert "本次正式复核缺可用球队模型" in review["text"]
        assert "联赛已登记研究模型" in feed._watch(info, tip, "no_current_review")["text"]
        info["reason"] = "当场赛历已暂停"
        assert "当场赛历已暂停" in feed._watch(info, tip, "no_current_review")["text"]
