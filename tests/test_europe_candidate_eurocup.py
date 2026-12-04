from datetime import UTC, datetime, timedelta
import json

import pytest

from polymarket_alpha_lab.papersim.basketball_scan import models as scan
from polymarket_alpha_lab.papersim.basketball_study.models import eurocl_fixture
from tools.historical_replay import europe_candidate_eurocup as cup


def game(year, number, kickoff, *, home="A", away="B", points=(84, 76)):
    return {
        "identifier": f"U{year}_{number}",
        "season": {"year": year, "code": f"U{year}", "competitionCode": "U"},
        "utcDate": kickoff, "played": True, "gameStatus": "Confirmed",
        "local": {"club": {"code": home, "name": home}, "score": points[0]},
        "road": {"club": {"code": away, "name": away}, "score": points[1]},
        "isNeutralVenue": False,
    }


def bodies(**members):
    out = {}
    for season in cup.SEASONS:
        rows = members.get(f"U{season}", [])
        out[f"U{season}.json"] = json.dumps({"data": rows, "total": len(rows)}).encode()
    out["U2025.json"] = b"forbidden member must never be opened"
    return out


def test_enumerates_current_official_targets_independently_of_model_coverage():
    prior = game(2024, 1, "2024-10-01T18:00:00Z")
    first = game(2026, 1, "2026-09-29T18:00:00Z", points=(30, 200))
    last = game(2026, 2, "2026-11-18T19:30:00Z")
    low = game(2026, 3, "2026-10-01T18:00:00Z", points=(29, 52))
    high = game(2026, 4, "2026-10-02T18:00:00Z", points=(95, 201))
    tied = game(2026, 5, "2026-10-03T18:00:00Z", points=(70, 70))
    cancelled = game(2026, 6, "2026-10-04T18:00:00Z") | {"gameStatus": "Cancelled"}
    scheduled = game(2026, 7, "2026-10-05T18:00:00Z") | {"played": False}
    late = game(2026, 8, "2026-11-19T00:00:00Z")
    same_team = game(2026, 9, "2026-10-06T18:00:00Z", home="A", away="A")
    source = bodies(U2024=[prior], U2026=[last, first, low, high, tied, cancelled, scheduled, late, same_team, last])

    targets, old, candidate, audit = cup.build_inputs(source)

    assert [row["id"] for row in targets] == ["U2026_1", "U2026_2"]
    assert old is candidate
    assert [row["id"] for row in old] == ["U2024_1", "U2026_1", "U2026_3", "U2026_4", "U2026_2"]
    assert audit["members"]["U2026.json"]["identical_duplicates"] == 1
    assert audit["members"]["U2026.json"]["targets_outside_score_window"] == 2
    assert audit["targets"] == 2
    assert "U2025.json" not in audit["members"]


def test_rejects_conflicting_duplicates_and_cross_member_identity():
    raw = game(2026, 120, "2026-11-17T19:30:00Z")
    conflict = raw | {"local": raw["local"] | {"score": 105}}
    with pytest.raises(ValueError, match="Conflicting EuroCup records for U2026_120"):
        cup.build_inputs(bodies(U2026=[raw, conflict]))
    with pytest.raises(ValueError, match="source identity mismatch"):
        cup.build_inputs(bodies(U2024=[raw]))
    with pytest.raises(ValueError, match="source identity mismatch"):
        cup.build_inputs(bodies(U2026=[raw | {"season": raw["season"] | {"competitionCode": "E"}}]))


def test_two_clocks_on_the_frozen_formula_keep_probability_and_respect_the_14_day_cap(monkeypatch):
    spec = {
        "winner_candidate": {"step": 20, "home_adv": 65, "carry": 0.65, "margin_bonus": False, "scale": 1.0},
        "total_candidate": {"window": 20, "intercept": 0.0, "coefficients": [0, 0, 0, 2, 0, 0]},
        "margin_candidate": {"window": 20, "intercept": 0.0, "coefficients": [0, 0, 3, 0, 0]},
    }
    monkeypatch.setattr(scan, "euro_parameters", lambda: ({"EuroCup": spec}, {}, {"EuroCup": (1, 1, 1, 1)}))
    fixture = eurocl_fixture(game(2026, 120, "2026-11-17T01:30:00Z"))
    # The venue's local date is one day earlier than the UTC game date.
    fixture["kickoff"] = "2026-11-16T20:30:00-05:00"
    history = []
    for team, days in (("A", ("10-20", "10-22", "11-01")), ("B", ("11-05", "11-07", "11-09"))):
        for day in days:
            history.append(eurocl_fixture(game(2026, len(history) + 1, f"2026-{day}T16:00:00Z",
                                                home=team, away="C")))
    seen = []

    def forecast(official, known, input_day):
        seen.append((known, input_day))
        info = {"league": "bkeurocup", "id": official["id"], "kickoff": official["kickoff"]}
        model = scan._euro_forecast(info, official, known, input_day)
        if model is None:
            return None
        return {"home_win": model["moneyline"][-1], "total": model["expected_total"], "margin": model["expected_margin"]}

    prior_day = datetime(2026, 11, 16, tzinfo=UTC)
    fixture_day = prior_day + timedelta(days=1)
    old, candidate = cup.compare_rest(forecast, fixture, iter(history), prior_day)
    assert seen[0][0] is seen[1][0]
    assert [item[1] for item in seen] == [prior_day, fixture_day]
    assert candidate["home_win"] == old["home_win"]
    assert (old["total"], candidate["total"]) == (174, 176)
    assert (old["margin"], candidate["margin"]) == (21, 18)
    assert cup.compare_rest(forecast, fixture, history, fixture_day) == (candidate, candidate)
    assert cup.compare_rest(forecast, fixture, history[:2], prior_day) == (None, None)


def test_admits_a_result_at_the_exact_cutoff():
    fixture = eurocl_fixture(game(2026, 120, "2026-11-17T19:30:00Z"))
    known = eurocl_fixture(game(2026, 1, "2026-11-15T18:00:00Z"))
    cutoff = datetime(2026, 11, 16, tzinfo=UTC)
    assert cup.compare_rest(lambda target, rows, day: rows, fixture, [known], cutoff) == ((known,), (known,))


def test_official_availability_takes_precedence_and_invalid_clocks_identify_the_source():
    raw = game(2026, 1, "2026-11-15T18:00:00Z")
    fixture = eurocl_fixture(game(2026, 120, "2026-11-17T19:30:00Z"))
    prior_day = datetime(2026, 11, 16, tzinfo=UTC)
    late = raw | {"available_at": "2026-11-16T04:00:00+03:00"}
    _, old, candidate, _ = cup.build_inputs(bodies(U2026=[late]))
    assert old is candidate
    assert old[0]["available_at"] == "2026-11-16T01:00:00Z"
    with pytest.raises(ValueError, match="ineligible at the prediction cutoff"):
        cup.compare_rest(lambda *args: pytest.fail("forecast saw an unavailable final"), fixture, old, prior_day)
    for invalid in ("2026-11-15T17:59:59Z", "2026-11-15T21:00:00", "broken"):
        with pytest.raises(ValueError, match=r"Invalid explicit EuroCup result availability for U2026_1 in U2026\.json"):
            cup.build_inputs(bodies(U2026=[raw | {"available_at": invalid}]))


@pytest.mark.parametrize("changes", [
    {"kickoff": "2026-11-15T18:00:00.000001Z"},
    {"available_at": "2026-11-16T00:00:00.000001Z"},
    {"id": "U2026_120"},
    {"state": "scheduled"},
])
def test_rejects_a_leak_before_either_model_can_use_the_later_clock(changes):
    fixture = eurocl_fixture(game(2026, 120, "2026-11-17T19:30:00Z"))
    known = eurocl_fixture(game(2026, 1, "2026-11-15T18:00:00Z")) | changes
    cutoff = datetime(2026, 11, 16, tzinfo=UTC)
    with pytest.raises(ValueError, match="ineligible at the prediction cutoff"):
        cup.compare_rest(lambda *args: pytest.fail("forecast saw an ineligible final"), fixture, [known], cutoff)
