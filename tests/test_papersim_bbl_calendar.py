from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import bbl_calendar as bbl
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture


MONDAY = date(2026, 11, 23)
READ_AT = datetime(2026, 11, 23, tzinfo=UTC)
TEAMS = [str(i) for i in range(1, 19)]


def _fixture(team, away, number, *, finished):
    day = 15 - number if finished else 5 + number
    return {"id": str(int(team) * 100 + int(away)), "seasonId": 2026, "competition": "BBL", "stage": "MAIN_ROUND",
            "status": "OFFICIAL" if finished else "PRE", "isHidden": 0, "isTBD": False,
            "homeTeam": {"teamId": team, "name": "Club " + team, "isForeign": False},
            "guestTeam": {"teamId": away, "name": "Club " + away, "isForeign": False},
            "scheduledTime": f"2026-{'11' if finished else '12'}-{day:02d}T18:00:00Z"}


class OfficialPages:
    def __init__(self, *, fixture=False):
        self.index = {"teamNavigatorData": [
            {"id": club, "seasonIds": [2026], "nameFull": "Club " + club, "nameShort": "Team " + club, "tlc": "C" + club}
            for club in TEAMS], "preloadedWidgetData": {
                "acf/bbl-main-round-game-schedule-1": {
                    "activeSeasonId": 2026, "seasonIds": [2026], "matchDays": list(range(1, 35))}}}
        self.clubs = {}
        for i, team in enumerate(TEAMS):
            club = {"seasonTeam": {"teamId": team, "seasonId": 2026}}
            for group, finished in (("games", True), ("scheduledGames", False)):
                offset = 1 if finished else 4
                games = [_fixture(team, TEAMS[(i+offset+j) % len(TEAMS)], j, finished=finished) for j in range(3)]
                club[group] = {"currentPage": 1, "totalPages": 5, "pageSize": 3, "items": games}
            self.clubs[team] = club
        self.times = {(h, a): "20261205T190000" for h in TEAMS for a in TEAMS if h != a}
        if fixture:
            for club in ("1", "2"):
                game = _fixture("1", "2", 0, finished=False)
                game.update(id="91001", scheduledTime="2026-11-26T19:00:00Z")
                self.clubs[club]["scheduledGames"]["items"][0] = game
            self.times["1", "2"] = "20261126T200000"
        self.requests = []

    def subscription(self):
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "X-WR-TIMEZONE:Europe/Berlin",
                 "X-WR-CALNAME:easyCredit BBL - Spielplan"]
        for (home, away), tip in self.times.items():
            lines.extend(["BEGIN:VEVENT", f"UID:test-{home}-{away}", "DTSTART:" + tip,
                          f"SUMMARY:easyCredit BBL Spiel Club {home} vs Club {away}", "END:VEVENT"])
        return ("\r\n".join([*lines, "END:VCALENDAR"]) + "\r\n").encode()

    def fetch(self, url, *, max_age):
        assert max_age == timedelta(minutes=30)
        assert capture._request(url, None)["response_media_type"] == "text/html"
        self.requests.append(url)
        if url == bbl.SUBSCRIPTION:
            raw = self.subscription()
        else:
            props = self.index if url == bbl.ROUND_INDEX else self.clubs[url.removeprefix(bbl.CLUB)]
            packet = json.dumps({"props": {"pageProps": props}})
            raw = ('<script id="__NEXT_DATA__" type="application/json">' + packet + '</script>').encode()
        return SimpleNamespace(raw=raw, sha256=sha256(raw).hexdigest(), received_at=READ_AT,
                               receipt_sha256=sha256((url + READ_AT.isoformat()).encode()).hexdigest())

    def read(self):
        return calendars.for_week(self, MONDAY, None, None, leagues={"bkbbl"})


def test_genuinely_empty_week_has_full_field_both_time_boundaries_and_source_receipts():
    site = OfficialPages()
    # One pending season pairing is consistent with the retained official subscription.
    site.times.pop(("18", "17"))
    games, evidence, gaps = site.read()
    assert games == [] and not gaps
    assert len(site.requests) == len(set(site.requests)) == len(evidence["bkbbl"]) == 20
    assert all({"sha256", "received_at", "receipt_sha256"} == r.keys() for r in evidence["bkbbl"])
    site.times.pop(("17", "18"))
    assert site.read()[2].keys() == {"bkbbl"}


def test_real_two_team_ids_tip_and_team_names_reach_operating_identity_matcher():
    site = OfficialPages(fixture=True)
    rows, sources, gaps = site.read()
    assert not gaps and len(sources["bkbbl"]) == 20
    row, = rows
    assert (row["fixture_id"], row["home_id"], row["away_id"], row["kickoff"], row["provider"]) == (
        "91001", "1", "2", "2026-11-26T19:00:00+00:00", "easycredit-bbl")
    info = {"id": "operating", "league": "bkbbl", "home": "Team 1", "away": "Club 2", "kickoff": row["kickoff"]}
    matcher = SimpleNamespace(_side_matches=lambda item, side, name: item[side] == name)
    bound, = calendars.bind_inventory([info], rows, None, matcher)
    assert bound["basketball_official"] == {"id": "91001", "home_id": "1", "away_id": "2", "provider": "easycredit-bbl"}


@pytest.mark.parametrize("cause", ["missing_member", "missing_club_page", "not_confirmed", "past_boundary",
                                   "future_boundary", "wrong_one_team", "subscription_mismatch", "subscription_missing"])
def test_incomplete_uncertain_or_disagreeing_sources_are_a_gap(cause):
    site = OfficialPages(fixture=True)
    if cause == "missing_member":
        site.index["teamNavigatorData"].pop()
    elif cause == "missing_club_page":
        del site.clubs["18"]
    elif cause == "not_confirmed":
        site.clubs["1"]["scheduledGames"]["items"][0]["isTBD"] = True
    elif cause == "past_boundary":
        for game in site.clubs["17"]["games"]["items"]:
            game["scheduledTime"] = "2026-11-23T01:00:00Z"
    elif cause == "future_boundary":
        for game in site.clubs["17"]["scheduledGames"]["items"]:
            game["scheduledTime"] = "2026-11-28T01:00:00Z"
    elif cause == "wrong_one_team":
        site.clubs["2"]["scheduledGames"]["items"][0]["scheduledTime"] = "2026-11-26T19:05:00Z"
    elif cause == "subscription_mismatch":
        site.times["1", "2"] = "20261126T190000"
    else:
        site.times.pop(("1", "2"))
    games, evidence, gaps = site.read()
    assert not games and not evidence and set(gaps) == {"bkbbl"}


def test_request_registration_is_limited_to_these_league_public_paths():
    for url in (bbl.ROUND_INDEX, bbl.CLUB + "413", bbl.SUBSCRIPTION):
        assert capture._request(url, None)["method"] == "GET"
        with pytest.raises(ValueError):
            capture._request(url, [])
        with pytest.raises(ValueError):
            capture._request(url + "?other=1", None)
    for suffix in ("013", "0", "413/../profile", "1234567890", "413/"):
        with pytest.raises(ValueError):
            capture._request(bbl.CLUB + suffix, None)
