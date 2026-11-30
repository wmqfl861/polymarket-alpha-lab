"""German BBL official pages require matching team orientation, clocks and scores."""

from copy import deepcopy
from datetime import UTC, datetime
from polymarket_alpha_lab.papersim.basketball_study import bbl as calendar
from polymarket_alpha_lab.papersim.sports_settlement import bbl as settlement


def _game(period):
    points = {"latestPeriod": period, "homeTeamFinalScore": 85, "guestTeamFinalScore": 84}
    for team in ("homeTeam", "guestTeam"):
        points.update({f"{team}Q{i}Score": 20 for i in range(1, 5)})
    points |= {"homeTeamOT1Score": 5, "guestTeamOT1Score": 4}
    return {"id": "2006849", "seasonId": 2026, "competition": "BBL", "isTBD": False, "isHidden": False,
            "scheduledTime": "2026-11-14T19:00:00Z", "status": "OFFICIAL", "gameProgress": "E", "result": points,
            "homeTeam": {"teamId": "554", "tlc": "HAM", "name": "Veolia Towers Hamburg", "isForeign": False},
            "guestTeam": {"teamId": "540", "tlc": "WUE", "name": "Fitness First Würzburg Baskets", "isForeign": False}}


def test_board_keeps_official_overtime_and_home_orientation(monkeypatch):
    at = datetime(2026, 11, 15, tzinfo=UTC)
    game = _game(5)
    malformed = _game(5)
    malformed.update(id="99999", scheduledTime="2026-11-14T19:00:00")
    data = {"preloadedWidgetData": {"acf/bbl-game-center-{}": {
        "past": [game, malformed], "present": [], "future": [],
    }}}
    monkeypatch.setattr(calendar, "_page", lambda *args: (data, at, "digest"))
    board = calendar.bbl_board(lambda: at, 1)
    saved, = board["fixtures"]
    assert board["rejected"] == 1
    assert saved["home_code"] == "Hamburg" and saved["away_code"] == "Wurzburg"
    assert saved["home_id"] == "554" and saved["away_id"] == "540"
    assert saved["overtime"] is True and (saved["home_score"], saved["away_score"]) == (85, 84)


def test_single_game_box_score_must_match_official_total(monkeypatch):
    at = datetime(2026, 11, 15, tzinfo=UTC)
    game = _game("OT1")
    stats = {"gameId": "2006849", "status": "OFFICIAL", "scheduledTime": "2026-11-14T19:00:00.000Z",
             "homeTeam": {"gameStat": {"points": 85, "seasonTeam": {"teamId": "554"}}},
             "guestTeam": {"gameStat": {"points": 84, "seasonTeam": {"teamId": "540"}}}}
    data = {"initialGameData": game, "initialGameStats": stats}
    monkeypatch.setattr(settlement, "_page", lambda *args: (data, at, "digest"))
    official, proof = settlement.bbl_summary("2006849", lambda: at, 1)
    assert official["state"] == "final" and official["overtime"]
    assert proof["source_url"].endswith("/spiele/2006849")
    assert settlement.bbl_summary("2006848", lambda: at, 1) == (None, None)

    blocked = deepcopy(stats)
    blocked["guestTeam"]["gameStat"]["points"] = 83
    data["initialGameStats"] = blocked
    assert settlement.bbl_summary("2006849", lambda: at, 1) == (None, None)
