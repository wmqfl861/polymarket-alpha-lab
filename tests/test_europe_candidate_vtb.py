import json

import pytest

from tools.historical_replay import europe_candidate_vtb as vtb


def _info(identity, **values):
    return {"GameID": identity, "GameStatus": 1, "LeagueNameEn": "VTB United League",
            "GameDate": "02.11.2024", "HasTime": False, "TeamAid": 13, "TeamBid": 29,
            "ScoreA": 77, "ScoreB": 75, "Periods": 4, **values}


def _current(identity, *, home=80, away=70, **values):
    return {"matchId": identity, "matchStatus": "COMPLETE", "competition": "vtb", "season": 2027,
            "isTimeSet": True, "matchTimeUTC": "2026-10-03T17:00:00Z", "hostingTeamId": 13,
            "competitors": [{"teamId": 13, "isHomeCompetitor": True, "scoreString": home},
                            {"teamId": 29, "isHomeCompetitor": False, "scoreString": away}],
            "extraPeriodsUsed": False, **values}


def _bodies(*api, info=()):
    originals = dict.fromkeys(vtb.INFO_MEMBERS, b"[]")
    originals["VTB-info-2025.json"] = json.dumps(info).encode()
    originals[vtb.CURRENT_MEMBER] = json.dumps({"data": api, "meta": {"count": len(api)}}).encode()
    # An accidental attempt to use either retained cache or the held-out source will fail JSON parsing.
    originals.update({"europe_finals": b"not an original", "VTB-api-2026.json": b"protected"})
    return originals


def test_registered_scope_uses_source_competition_for_both_eras_and_keeps_cold_start_targets():
    old = [_info(1), _info(2, ScoreA=20, ScoreB=0), _info(3, LeagueNameEn="VTB Cup"),
           _info(4, TeamBid=13), _info(5, ScoreA=75), _info(6, ScoreA="77")]
    missing_scope = _current(12)
    del missing_scope["competition"]
    bodies = _bodies(_current(10, home=30, away=200), _current(11, competition="vtb-supercup", league="vtb"),
                     missing_scope, _current(13, home=201), _current(14, away=29),
                     _current(15, matchStatus="SCHEDULED"), _current(16, matchTimeUTC="2026-11-19T00:00:00Z"),
                     _current(17, extraPeriodsUsed=True), info=old)
    targets, old_history, candidate_history, audit = vtb.build_inputs(bodies)
    assert [row["id"] for row in targets] == ["10", "17"]
    assert targets[0]["home_score"] == 30 and targets[0]["away_score"] == 200
    assert targets[1]["overtime"] is True
    assert {row["id"] for row in old_history} == {"1", "2", "4", "5", "6", "10", "11", "12", "13", "14", "17"}
    assert {row["id"] for row in candidate_history} == {"1", "10", "17"}
    assert candidate_history[0]["available_at"] == "2024-11-04T00:00:00Z"
    assert targets[0]["source_member"] == vtb.CURRENT_MEMBER
    assert targets[0]["competition"] == "vtb"
    assert audit["targets"] == 2
    assert {item["id"]: item["reason"] for item in audit["candidate_removals"]} == {
        "2": "score_outside_30_200", "4": "same_team", "5": "tied_score", "6": "non_integer_score",
        "11": "other_competition/vtb-supercup", "12": "unknown_competition",
        "13": "score_outside_30_200", "14": "score_outside_30_200",
    }
    assert audit["sources"][vtb.CURRENT_MEMBER]["old_exclusions"] == {"not_final": 1, "kickoff_at_or_after_freeze": 1}
    assert audit["sources"]["VTB-info-2025.json"]["old_exclusions"] == {"other_competition/VTB Cup": 1}
    assert json.loads(json.dumps(audit)) == audit


def test_matching_duplicate_counts_once_even_when_source_reverses_team_order():
    raw = _current(11)
    duplicate = dict(raw, attendance=850, competitors=list(reversed(raw["competitors"])))
    targets, old, candidate, audit = vtb.build_inputs(_bodies(raw, duplicate))
    assert len(targets) == len(old) == len(candidate) == 1
    assert audit["sources"][vtb.CURRENT_MEMBER]["duplicate_rows"] == 1


@pytest.mark.parametrize("conflict", [_current(11, competition="vtb-supercup"), _current(11, away=71)])
def test_conflicting_scope_or_score_fails_before_accepting_a_duplicate_id(conflict):
    with pytest.raises(ValueError, match="Conflicting VTB match ID 11"):
        vtb.build_inputs(_bodies(_current(11), conflict))


def test_truncated_misdated_and_missing_season_members_are_rejected():
    truncated = _bodies()
    truncated[vtb.CURRENT_MEMBER] = b'{"data":[],"meta":{"count":1}}'
    with pytest.raises(ValueError, match="Incomplete VTB season"):
        vtb.build_inputs(truncated)
    with pytest.raises(ValueError, match="season differs"):
        vtb.build_inputs(_bodies(_current(11, season=2026)))
    missing = _bodies()
    del missing["VTB-info-2019.json"]
    with pytest.raises(ValueError, match="Missing registered VTB member"):
        vtb.build_inputs(missing)


def test_explicit_result_availability_survives_normalization_and_cannot_precede_kickoff():
    game = _current(11, available_at="2026-10-05T02:00:00+03:00")
    targets, old, new, _ = vtb.build_inputs(_bodies(game))
    assert targets[0]["available_at"] == old[0]["available_at"] == new[0]["available_at"] == "2026-10-04T23:00:00Z"
    with pytest.raises(ValueError, match="Invalid explicit VTB result availability"):
        vtb.build_inputs(_bodies(dict(game, available_at="2026-10-02T00:00:00Z")))
    with pytest.raises(ValueError, match="Conflicting VTB match ID 10"):
        vtb.build_inputs(_bodies(info=[_info(10, ScoreA=80), _info(10, ScoreA=80.0)]))
