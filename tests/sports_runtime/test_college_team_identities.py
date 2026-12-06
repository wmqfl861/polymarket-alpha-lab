import json
import re
from datetime import UTC, datetime, timedelta
from importlib.resources import files

from polymarket_alpha_lab.papersim.basketball_scan import college_prediction_gaps, college_result_archive, prediction_report
from polymarket_alpha_lab.papersim.sports_settlement import college, college_forward


def test_registered_college_team_identities_have_two_independent_pregame_opponents():
    records = json.loads(files(college_forward.__package__).joinpath("college_team_identities.json").read_text())
    for source in ("gamma", "espn"):
        assert len({(r["league"], r[source + "_id"]) for r in records}) == len(records)
    for record in records:
        assert record["league"] in {"cbb", "cwbb"}
        proofs = record["fixtures"]
        assert len(proofs) >= 2
        for source in ("gamma", "espn"):
            assert len({row[source + "_event"] for row in proofs}) == len(proofs)
            assert len({row[source + "_opponent"] for row in proofs}) == len(proofs)
            assert all(row[source + "_opponent"] != record[source + "_id"] for row in proofs)
            for row in proofs:
                assert datetime.fromisoformat(row["received_through"]) < datetime.fromisoformat(row["kickoff"])
                assert re.fullmatch(r"[0-9a-f]{64}", row[source + "_receipt"])
                assert re.fullmatch(r"[0-9a-f]{64}", row[source + "_body"])


def test_penn_state_womens_identity_requires_both_provider_ids_names_opponent_and_evidence_clock():
    known = datetime.fromisoformat("2026-12-02T22:57:12.930978+00:00")
    tip = datetime(2026, 12, 6, 18, tzinfo=UTC)
    info = {"league": "cwbb", "home": "Michigan State Spartans", "away": "Penn State Nittany Lions", "away_id": "180873"}
    official = {"id": "310", "provider": "espn:womens-college-basketball", "kickoff": tip.isoformat(),
                "state": "scheduled", "neutral": False, "home_id": "127", "home_names": ["Michigan State Spartans"],
                "away_id": "213", "away_names": ["PSU", "Penn State Lady Lions"]}

    def match(fixture=info, game=official, observed=known, kickoff=tip, as_of=None):
        return college_forward._matching_fixture(fixture, {"310": (game, {"observed_at": observed})}, kickoff, as_of=as_of)

    expected = official | {"team_identity_observed_at": "2026-12-02T22:57:12.930978Z"}
    assert match() == expected
    assert official["away_names"] == ["PSU", "Penn State Lady Lions"]
    assert match(observed=known - timedelta(microseconds=1)) is None
    assert match(observed=known - timedelta(days=1), as_of=known) == expected
    assert match(observed=known - timedelta(days=1), as_of=known - timedelta(microseconds=1)) is None
    assert match(observed=known + timedelta(seconds=1), as_of=known) is None
    assert match(observed=None) is None
    assert match(kickoff=known, game=official | {"kickoff": known.isoformat()}) is None
    assert match(game=official | {"provider": "espn:mens-college-basketball"}) is None
    assert match(game=official | {"away_id": "214"}) is None
    assert match(game=official | {"away_names": ["Penn State"]}) is None
    assert match(fixture=info | {"league": "cbb"}) is None
    assert match(fixture=info | {"away_id": "180874"}) is None
    assert match(fixture=info | {"away": "Ohio State Nittany Lions"}) is None
    assert match(fixture=info | {"home": "Michigan Wolverines"}) is None
    assert match(fixture=info | {"home_alias": "Penn State Nittany Lions"}) is None
    assert match(kickoff=tip + timedelta(seconds=1)) is None
    assert match(game=college_forward._reverse(official)) is None
    assert match(game=college_forward._reverse(official | {"neutral": True}))["away_id"] == "213"
    copy = {"310": (official, {"observed_at": known}), "311": (official | {"id": "311"}, {"observed_at": known})}
    assert college_forward._matching_fixture(info, copy, tip) is None


def test_archived_schedule_and_newer_team_evidence_produce_a_forecast_only_after_both_arrive():
    known = datetime.fromisoformat("2026-12-03T00:57:11.967359+00:00")
    tip = datetime(2026, 12, 3, 22, tzinfo=UTC)
    as_of, early = known + timedelta(seconds=1), known - timedelta(hours=1)
    day = college.season_day(tip)
    through = college.season_day(as_of) - timedelta(days=2)
    info = {"id": "fixture", "league": "cbb", "home": "Grand Canyon Antelopes", "home_id": "182159",
            "away": "Santa Clara Broncos", "state": "scheduled", "sport": "basketball", "kickoff": tip.isoformat()}
    fixture = {"id": info["id"], "revision": 1, "kickoff": tip, "info": info}
    game = {"id": "42", "provider": "espn:mens-college-basketball", "kickoff": tip.isoformat(), "state": "scheduled",
            "neutral": False, "home_id": "2253", "home_names": ["Grand Canyon Lopes"],
            "away_id": "2541", "away_names": ["Santa Clara Broncos"]}
    slate = {"42": (game, {"url": "scoreboard", "observed_at": early})}
    key = ("cbb", day)
    ratings = {"cbb": ({"2253": (125, 7), "2541": (100, 8)}, early)}

    def diagnose(at):
        return college_prediction_gaps._diagnose(fixture, at, {key: slate}, {key: {"source": "scoreboard"}}, ratings, through)

    assert diagnose(early)["reason"] == "scheduled_team_time_identity_unverified"
    forecast = diagnose(as_of)
    assert datetime.fromisoformat(forecast["observed_at"]) == known
    assert datetime.fromisoformat(forecast["evidence"]["team_identity_observed_at"]) == known
    prediction = prediction_report.basketball_predictions(info, as_of=as_of, college_forecast=forecast)
    assert prediction["probabilities"]["home"] == college.probability(ratings["cbb"][0], "2253", "2541", False)
    assert college_result_archive._score_fixture(info, slate, tip, {"scheduled"}, as_of=early) is None
    assert college_result_archive._score_fixture(info, slate, tip, {"scheduled"}, as_of=as_of)["id"] == "42"
