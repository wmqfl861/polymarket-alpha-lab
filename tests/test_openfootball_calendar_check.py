import json
from zoneinfo import ZoneInfo

import pytest

from tools.historical_replay.openfootball_calendar_check import (
    OPENLIGADB, calendar_rows, check_fixture, club_name, pinned_calendars, window_fixtures,
)


FIXTURE = {
    "registered_fixture": "gamma:epl:1", "league": "epl", "sport": "football",
    "home": "Chelsea FC", "away": "Liverpool FC", "kickoff_beijing": "2026-12-05T20:30:00+08:00",
}
WINDOW = {"as_of_beijing": "2026-12-05T14:13:00+08:00", "end_beijing": "2026-12-06T14:13:00+08:00"}
LONDON = ZoneInfo("Europe/London")


def match(day="2026-12-05", clock="12:30Z", status=None):
    return ("Chelsea", "Liverpool", day, clock, status)


@pytest.mark.parametrize(("clock", "expected"), [
    (None, "missing_time"), ("12:30", "unspecified_timezone"), ("13:30+01:00", "exact"),
    ("13:30+00:00", "different_time"), ("afternoon", "unrecognized_time"),
])
def test_strict_clock_needs_the_sources_own_offset(clock, expected):
    result = check_fixture(FIXTURE, [match(clock=clock)], LONDON)
    assert result["clock"] == expected
    if expected == "unspecified_timezone":
        assert result["league_local_assumption_delta_minutes"] == 0
        assert "source_minus_market_minutes" not in result


def test_missing_date_unverified_status_and_possible_schedule_change():
    assert check_fixture(FIXTURE, [match(day=None)], LONDON)["identity"] == "unmatched_pair"
    result = check_fixture(FIXTURE, [match(day="2026-12-06", clock=None)], LONDON)
    assert (result["identity"], result["date"], result["clock"]) == ("same_home_away", "different_day", "missing_time")
    assert result["source_status"] is None
    postponed = check_fixture(FIXTURE, [match(status="postponed")], LONDON)
    assert postponed["clock"] == "source_status_requires_review"


def test_reversed_ambiguous_and_distant_return_leg_do_not_certify_fixture():
    first, second, *rest = match()
    reversed_row = (second, first, *rest)
    assert check_fixture(FIXTURE, [reversed_row], LONDON)["identity"] == "reversed_pair"
    assert check_fixture(FIXTURE, [match(), match(day="2026-12-10")], LONDON)["identity"] == "ambiguous_pair"
    assert check_fixture(FIXTURE, [match(day="2027-03-05")], LONDON)["identity"] == "unmatched_pair"


def test_source_punctuation_and_registered_spanish_name():
    assert club_name("Brentford F.C.") == club_name("Brentford FC")
    assert club_name("Real Racing Club de Santander") == club_name("Real Racing Club")
    assert club_name("Racing Club de Lens") != club_name("Real Racing Club")
    assert club_name("Dortmund") != club_name("Borussia Dortmund")
    assert club_name("BV Borussia 09 Dortmund") != club_name("Borussia Dortmund")
    assert club_name("SBV Excelsior") != club_name("Excelsior Rotterdam")


def test_enrollment_half_open_distinct_and_exactly_24h():
    first = {**FIXTURE, "kickoff_beijing": WINDOW["as_of_beijing"]}
    end = {**FIXTURE, "kickoff_beijing": WINDOW["end_beijing"]}
    assert window_fixtures({**WINDOW, "fixtures": [end, first]})[2] == [first]
    with pytest.raises(ValueError, match="distinct"):
        window_fixtures({**WINDOW, "fixtures": [first, first]})
    with pytest.raises(ValueError, match="24-hour"):
        window_fixtures({**WINDOW, "end_beijing": "2026-12-06T06:14:00Z", "fixtures": [first]})
    with pytest.raises(ValueError, match="UTC offset"):
        window_fixtures({**WINDOW, "as_of_beijing": "2026-12-05T14:13:00", "fixtures": []})


def test_openligadb_utc_is_independent_and_local_field_cannot_replace_it():
    row = {
        "team1": {"teamName": "Chelsea"}, "team2": {"teamName": "Liverpool"}, "matchIsFinished": False,
        "matchDateTimeUTC": "2026-12-05T12:30:00Z", "matchDateTime": "2026-12-05T17:30:00",
    }
    results = calendar_rows(json.dumps([row]), openligadb=True)
    assert check_fixture(FIXTURE, results, LONDON)["clock"] == "exact"
    row["matchIsFinished"] = True
    results = calendar_rows(json.dumps([row]), openligadb=True)
    assert check_fixture(FIXTURE, results, LONDON)["clock"] == "source_status_requires_review"
    row["matchDateTimeUTC"] = None
    results = calendar_rows(json.dumps([row]), openligadb=True)
    assert check_fixture(FIXTURE, results, LONDON)["clock"] != "exact"


TWENTE_MATCH = {
    "leagueShortcut": "ERE", "leagueId": 6027, "leagueSeason": 2026, "matchID": 88950,
    "team1": {"teamId": 8981, "teamName": "Go Ahead Eagles", "shortName": "GA Eagles"},
    "team2": {"teamId": 8990, "teamName": "FC Twente Enschede", "shortName": "Twente"},
    "matchIsFinished": False, "matchDateTimeUTC": "2026-12-06T13:30:00Z",
}
TWENTE_MARKET = {"league": "ere", "home": "Go Ahead Eagles", "away": "FC Twente",
                 "kickoff_beijing": "2026-12-06T21:30:00+08:00"}
AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def test_openligadb_registered_twente_team_matches_in_either_home_away_position():
    calendar = calendar_rows(json.dumps([TWENTE_MATCH]), openligadb=True)
    result = check_fixture(TWENTE_MARKET, calendar, AMSTERDAM)
    assert (result["identity"], result["date"], result["clock"]) == ("same_home_away", "same_day", "exact")
    assert check_fixture(TWENTE_MARKET, calendar * 2, AMSTERDAM)["identity"] == "ambiguous_pair"
    switched = {**TWENTE_MATCH, "team1": TWENTE_MATCH["team2"], "team2": TWENTE_MATCH["team1"]}
    calendar = calendar_rows(json.dumps([switched]), openligadb=True)
    assert check_fixture(TWENTE_MARKET, calendar, AMSTERDAM)["identity"] == "reversed_pair"
    home_market = {**TWENTE_MARKET, "home": "FC Twente", "away": "Go Ahead Eagles"}
    assert check_fixture(home_market, calendar, AMSTERDAM)["clock"] == "exact"


@pytest.mark.parametrize(("competition", "club"), [
    ({"leagueShortcut": "OTHER"}, {}), ({"leagueId": 6028}, {}), ({"leagueSeason": 2025}, {}),
    ({}, {"teamId": 8991}), ({}, {"teamId": "8990"}), ({}, {"shortName": "Enschede"}),
    ({}, {"teamName": "Jong FC Twente Enschede"}), ({}, {"teamName": "FC Twente Enschede Women"}),
])
def test_openligadb_twente_alias_requires_registered_competition_id_and_names(competition, club):
    row = {**TWENTE_MATCH, **competition, "team2": {**TWENTE_MATCH["team2"], **club}}
    calendar = calendar_rows(json.dumps([row]), openligadb=True)
    assert check_fixture(TWENTE_MARKET, calendar, AMSTERDAM)["identity"] == "unmatched_pair"


def test_a_future_publication_cannot_enter_the_window():
    dataset, version, digest = OPENLIGADB

    class FutureCatalog:
        def request(self, operation, *, as_of):
            assert operation == "list" and as_of == WINDOW["as_of_beijing"]
            return {"entries": [{"dataset_id": dataset, "version": version, "manifest_sha256": digest,
                                 "published_at": "2026-12-06T12:00:00Z"}]}

    with pytest.raises(ValueError, match="not available"):
        pinned_calendars(FutureCatalog(), WINDOW["as_of_beijing"])
