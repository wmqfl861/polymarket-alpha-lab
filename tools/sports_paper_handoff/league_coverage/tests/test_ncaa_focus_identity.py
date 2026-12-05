"""Use the same official team identifiers at discovery and the later focus check."""
from datetime import datetime, timedelta
import pytest

import basketball_focus as focus
from polymarket_alpha_lab.papersim.sports_settlement import college_forward


# Factual fields derived from the two retained December 5 scoreboards.
GAMES = (
    ("cbb", "401911822", "2026-12-05T19:00Z", "UNCG Spartans", "Furman Paladins",
     ("2430", "UNC Greensboro", "Spartans", "UNCG"), ("231", "Furman", "Paladins", "FUR")),
    ("cbb", "401919811", "2026-12-05T19:00Z", "George Washington Revolutionaries", "LIU Sharks",
     ("45", "George Washington", "Revolutionaries", "GW"), ("112358", "Long Island University", "Sharks", "LIU")),
    ("cwbb", "401921498", "2026-12-05T22:00Z", "CSUN Matadors", "Bakersfield Roadrunners",
     ("2463", "Cal State Northridge", "Matadors", "CSUN"), ("2934", "Cal State Bakersfield", "Roadrunners", "CSUB")),
)


def read_fixture(monkeypatch, fixture, change=None):
    league, event, when, home, away, first, second = fixture
    tip = datetime.fromisoformat(when)
    observed = tip - timedelta(hours=5)
    status = {"type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}}
    sides = []
    for (team_id, school, mascot, abbreviation), side in zip((first, second), ("home", "away")):
        short = "Bakersfield" if school == "Cal State Bakersfield" else school
        sides.append({"id": team_id, "homeAway": side, "team": {"id": team_id, "abbreviation": abbreviation,
                      "location": school, "name": mascot, "displayName": school + " " + mascot, "shortDisplayName": short}})
    if change == "different_team_id":
        sides[0]["id"] = sides[0]["team"]["id"] = "99999"
    comp = {"id": event, "date": when, "status": status, "neutralSite": change == "changed_venue", "competitors": sides}
    item = {"id": event, "date": when, "status": status, "season": {"type": 2, "year": 2027}, "competitions": [comp]}
    sport = "mens-college-basketball" if league == "cbb" else "womens-college-basketball"
    events = [item]
    if change == "ambiguous":
        events.append(item | {"id": "999988", "competitions": [comp | {"id": "999988"}]})
    raw = {"leagues": [{"slug": sport}], "events": events}
    calls = []

    def fetch(url, deadline, clock):
        calls.append(url)
        return raw, observed

    monkeypatch.setattr(college_forward.basketball, "_get_safe", fetch)
    day = focus.college.season_day(tip)
    board = focus.college_source.board(league, day, lambda: observed, float("inf"))
    assert len(calls) == 1 and calls[0].endswith(f"/{sport}/scoreboard?dates={day:%Y%m%d}&groups=50&limit=200")
    games, _ = focus.college_source._event_day({(league, day): board}, league, day)
    row = {"info": {"league": league, "home": away if change == "swapped" else home,
                    "away": home if change == "swapped" else away}, "kickoff": tip,
           "official_id": event, "home_id": first[0], "away_id": second[0], "neutral": False, "home_probability": .63}
    if change == "wrong_tip":
        row["kickoff"] = tip - timedelta(hours=4)
    return focus._college_fixture(row, {(league, day): games})


@pytest.mark.parametrize("fixture", GAMES)
def test_official_school_abbreviation_and_mascot_reach_focus(monkeypatch, fixture):
    assert read_fixture(monkeypatch, fixture)


@pytest.mark.parametrize("change", ["wrong_tip", "swapped", "different_team_id", "ambiguous", "changed_venue"])
def test_college_name_match_preserves_time_direction_id_uniqueness_and_venue(monkeypatch, change):
    match = ("cwbb", "401914337", "2026-12-06T01:00Z", "Montana State Bobcats", "Northern Arizona Lumberjacks",
             ("147", "Montana State", "Bobcats", "MTST"), ("2464", "Northern Arizona", "Lumberjacks", "NAU"))
    assert not read_fixture(monkeypatch, match, change)
