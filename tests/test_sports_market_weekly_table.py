import json

from tools.sports_market_windows import assess, weekly_table


def test_week_table_reports_source_windows_and_preserves_unknown_values():
    rows = {
        "nba": {"status": "PASSED", "scheduled": 10, "all_three_complete": 9},
        "por": {"status": "NO_GAMES", "scheduled": 0, "all_three_complete": 0},
        "bun": {"status": "INSUFFICIENT_EVIDENCE", "reason": "independent_schedule_unavailable"},
    }
    archive = {"leagues": {
        "nba": {"leagues": {"nba": {
            "books_received": {"lineup": 9, "forward": 10, "closing": 10},
            "same_batch_complete": {"lineup": 9, "forward": 10, "closing": 9},
        }}},
        "por": {"leagues": {"por": {
            "books_received": dict.fromkeys(("lineup", "forward", "closing"), 0),
            "same_batch_complete": dict.fromkeys(("lineup", "forward", "closing"), 0),
        }}},
        "bun": {"leagues": {"bun": {"scheduled": None}}},
    }}
    result = {
        "target_fraction": "9/10", "status": "INSUFFICIENT_EVIDENCE", "weeks": [
            {"week_start_utc": "2026-11-30", "sealed_at_utc": "2026-12-07T01:00:00+00:00",
             "status": "INSUFFICIENT_EVIDENCE", "leagues": rows},
            {"week_start_utc": "2026-12-07", "status": "INSUFFICIENT_EVIDENCE", "reason": "archive_missing"},
        ],
    }
    table = weekly_table.render(result, [archive, None])
    assert "| NBA | 10 | 9 / 9 | 10 / 10 | 10 / 9 | 9 | 达标 |" in table
    assert "| 葡超 | 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 当周无比赛 |" in table
    assert "| 德甲 | — | — | — | — | — | 证据不足" in table
    assert "independent_schedule_unavailable" in table and "archive_missing" in table
    assert table.count("| 联赛 |") == 1


def test_cli_uses_the_same_unmet_exit_for_json_and_markdown(tmp_path, capsys):
    paths = (str(tmp_path / "first.json"), str(tmp_path / "second.json"))
    args = ["--first-week", "2026-11-30", "--archives", *paths]
    assert assess.main(args) == 1
    original = json.loads(capsys.readouterr().out)
    assert original["status"] == "INSUFFICIENT_EVIDENCE"
    assert assess.main([*args, "--format", "markdown"]) == 1
    table = capsys.readouterr().out
    assert original["target_fraction"] in table
    for week in original["weeks"]:
        assert week["week_start_utc"] in table and week["reason"] in table
    assert "| 联赛 |" not in table
