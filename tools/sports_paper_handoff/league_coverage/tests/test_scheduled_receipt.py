import pytest

from tools.sports_paper_handoff.league_coverage.receipt import BASKETBALL, FOOTBALL, validate_leagues


@pytest.fixture
def leagues():
    football = {"scheduled": 0, "fresh_team_models": 0, "archived_team_models": 0, "market_references": 0,
                "formal_scopes": 4, "focus_states": {}, "zero_stake_states": {}}
    basketball = {"scheduled": 0, "fresh": 0, "model_inputs": 0, "selected_for_cycle": 0,
                  "independently_matched": 0, "priced_market_fixtures": 0, "eligible_fixtures": 0,
                  "scope": "registered_forward_model"}
    return {"football": {code: dict(football) for code in FOOTBALL},
            "basketball": {code: dict(basketball) for code in BASKETBALL}}


def test_scheduled_receipt_preserves_idle_leagues_alongside_active_leagues(leagues):
    leagues["football"]["epl"].update(scheduled=3, archived_team_models=2, market_references=1,
                                      focus_states={"calendar_source_paused": 3},
                                      zero_stake_states={"calendar_source_paused": 3})
    leagues["basketball"]["nba"].update(scheduled=3, fresh=3, model_inputs=2, selected_for_cycle=2,
                                        independently_matched=2, priced_market_fixtures=1, eligible_fixtures=1)
    validate_leagues(leagues)


@pytest.mark.parametrize(("sport", "code", "changes", "reason"), [
    ("football", "epl", None, "scheduled_league_coverage_incomplete"),
    ("basketball", "cwbb", None, "scheduled_league_coverage_incomplete"),
    ("football", "bun", {"scheduled": 1, "fresh_team_models": 1, "market_references": 1}, "football_count_invalid"),
    ("football", "bun", {"formal_scopes": True}, "football_count_invalid"),
    ("football", "bun", {"zero_stake_states": {"calendar_source_paused": 1}}, "football_state_count_invalid"),
    ("basketball", "cbb", {"model_inputs": 1}, "basketball_count_invalid"),
    ("basketball", "cbb", {"eligible_fixtures": True}, "basketball_count_invalid"),
    ("basketball", "cbb", {"scope": "unknown"}, "basketball_scope_invalid"),
])
def test_scheduled_receipt_rejects_missing_or_incoherent_coverage(leagues, sport, code, changes, reason):
    if changes is None:
        del leagues[sport][code]
    else:
        leagues[sport][code].update(changes)
    with pytest.raises(ValueError, match=reason):
        validate_leagues(leagues)
