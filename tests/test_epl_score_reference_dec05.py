import json
from datetime import timedelta

from tools.historical_replay import epl_score_reference_dec05 as reference


def test_conflicting_regulation_scores_are_kept_and_a_future_score_cannot_enter():
    past, recent = ("south", "north"), ("east", "west")
    older = reference.LAST_TRAINING
    fixtures = {i: {"kickoff": when, "scores": set(), "issues": set(), "evidence": set()}
                for i, when in ((10, older), (20, older + timedelta(microseconds=1)))}
    pairs = {past: 10, recent: 20}
    day = older.date().isoformat()
    for clubs in pairs:
        for number, result in enumerate(((0, 0), (0, 1))):
            reference.add_dated_score(fixtures, pairs, clubs, day, result, str(number))
    assert fixtures[10]["scores"] == {(0, 0), (0, 1)}
    assert fixtures[20]["scores"] == set()
    reference.add_dated_score(fixtures, pairs, past, "2026-12-01", (4, 1), "other")
    assert fixtures[10]["issues"] == {"dated_score_does_not_match_fixture"}
    assert fixtures[10]["evidence"] == {"0", "1"}


def test_registered_fixture_file_and_result_admission_decisions_agree():
    result = json.loads((reference.DIRECTORY / "epl-score-reference-results.json").read_bytes())
    assert reference.sha256(reference.FIXTURES.read_bytes()).hexdigest() == result["input_fixture_list_sha256"]
    assert result["as_of_utc"] == reference.CUTOFF.isoformat()
    used = result["current_season_training"]
    assert len({row["id"] for row in used}) == len(used) == result["training_by_season"]["2627"]
    assert all(reference.instant(row["kickoff"]) <= reference.LAST_TRAINING and row["members"] for row in used)
    by_id = {g["id"]: g for g in result["unresolved_eligible_history"]}
    for game in result["fixtures"]:
        pair = set(reference.pair(game["home"], game["away"]))
        missing = sorted(i for i, u in by_id.items() if pair.intersection((u["home"], u["away"])))
        if reference.instant(game["kickoff"]) < reference.CUTOFF + timedelta(hours=1):
            assert game["status"] == "outside_registered_lead" and "team" not in game
        elif missing:
            assert game["status"] == "team_history_unverified" and sorted(game["missing_ids"]) == missing
            assert "team" not in game
        else:
            assert game["status"] == "score_only_research"
            for probabilities in game["team"].values():
                assert all(0 <= v <= 1 for v in probabilities) and abs(sum(probabilities) - 1) < 1e-12
