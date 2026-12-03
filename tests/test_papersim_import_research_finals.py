from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.sports_paper_handoff.fixture_predictions import import_research_finals as finals


TIP = datetime(2026, 12, 2, 18, tzinfo=UTC)


def packet(payload, when):
    raw = json.dumps(payload).encode()
    return finals.Wire(raw, b"synthetic receipt", payload, when)


def inputs():
    teams = [{"homeAway": side, "id": key, "team": {"id": key}, "score": score}
             for side, key, score in (("away", "32", "1"), ("home", "31", "2"))]
    done = {"period": 2, "type": {"name": "STATUS_FULL_TIME", "completed": True, "state": "post",
                                  "detail": "FT", "shortDetail": "FT"}}
    comp = {"id": "92", "date": TIP.isoformat(), "timeValid": True, "status": deepcopy(done), "competitors": teams}
    league = {"id": "700", "slug": "eng.1", "isTournament": False}
    header = {"id": "92", "timeValid": True, "league": league, "competitions": [deepcopy(comp)]}
    pre_header = deepcopy(header)
    pre_header["competitions"][0]["status"] = {"type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}}
    pre = packet({"header": pre_header}, TIP - timedelta(hours=2))
    board = packet({"leagues": [league], "events": [{"id": "92", "date": TIP.isoformat(), "status": done,
                                                    "competitions": [comp]}]}, TIP + timedelta(hours=2))
    summary = packet({"header": header, "format": {"regulation": {"periods": 2, "clock": 2700, "slug": "half"}}},
                     TIP + timedelta(hours=2, minutes=1))
    checked = TIP - timedelta(hours=1, minutes=59)
    row = {"id": "f", "revision": 2, "kickoff": TIP, "info": {"home": "H", "away": "A", "league": "epl"}}
    model = {**row["info"], "kickoff_utc": TIP.isoformat(), "espn_event": "92", "espn_status": "STATUS_SCHEDULED",
             "espn_team_ids": {"home": "31", "away": "32"}, "espn_verified_utc": checked.isoformat()}
    sealed = {"fixture_id": "f", "revision": 2, "kickoff": TIP.isoformat(), "espn_sha256": pre.sha,
              "espn_at": checked.isoformat(), "source_report_sha256": "a" * 64, "model_file_sha256": "b" * 64}
    return row, model, sealed, pre, board, summary, "a" * 64, "b" * 64


def test_pregame_team_binding_and_both_regulation_results_agree_with_separate_clocks():
    row, model, sealed, pre, board, summary, r, m = inputs()
    result = finals.verify_final(row, model, sealed, pre, board, summary, r, m)
    assert (result["home_score"], result["away_score"]) == (2, 1)
    assert result["result_scope"] == "regulation_90_plus_stoppage" and result["official_event_id"] == "92"
    assert result["observed_at"] == finals.iso(summary.observed)
    assert result["scoreboard_sha256"] == board.sha and result["summary_sha256"] == summary.sha
    assert result["prematch_summary_received_at"] == finals.iso(pre.observed)
    assert result["prematch_summary_observed_at"] == finals.iso(sealed["espn_at"])


@pytest.mark.parametrize("fault", ["mismatch", "away", "unconfirmed", "extra_time", "abandoned", "late",
                                   "score_conflict", "wrong_frozen_hash", "duplicate", "league", "shootout"])
def test_nonregulation_or_mismatched_game_is_rejected(fault):
    row, model, sealed, pre, board, summary, r, m = inputs()
    ev = board.payload["events"][0]
    comp = summary.payload["header"]["competitions"][0]
    if fault == "mismatch":
        comp["id"] = "99"
    elif fault == "away":
        model["espn_team_ids"] = {"home": "32", "away": "31"}
    elif fault == "unconfirmed":
        comp["status"]["type"]["completed"] = False
    elif fault == "extra_time":
        ev["status"]["period"] = 4
    elif fault == "abandoned":
        comp["notes"] = [{"text": "Game abandoned"}]
    elif fault == "late":
        board.observed = TIP - timedelta(seconds=1)
    elif fault == "score_conflict":
        comp["competitors"][0]["score"] = "3"
    elif fault == "wrong_frozen_hash":
        sealed["espn_sha256"] = "1" * 64
    elif fault == "duplicate":
        board.payload["events"].append(deepcopy(ev))
    elif fault == "league":
        summary.payload["header"]["league"]["id"] = "740"
    else:
        comp["competitors"][0]["shootoutScore"] = "4"
    with pytest.raises(ValueError):
        finals.verify_final(row, model, sealed, pre, board, summary, r, m)


def test_wrong_receipt_url_or_raw_bytes_are_rejected(tmp_path):
    raw = b'{"test":1}'; (tmp_path / "summary-92.json").write_bytes(raw)
    evidence = {"received_at": TIP.isoformat(), "bytes": len(raw), "sha256": sha256(raw).hexdigest(),
                "url": "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary?event=92"}
    file = tmp_path / "summary-92.receipt.json"
    file.write_text(json.dumps(evidence))
    assert finals.load_wire(tmp_path, "summary-92", "eng.1", "summary", {"event": ["92"]}).body == raw
    with pytest.raises(ValueError):
        finals.load_wire(tmp_path, "summary-92", "esp.1", "summary", {"event": ["92"]})
    (tmp_path / "summary-92.json").write_bytes(b'{"test":2}')
    with pytest.raises(ValueError):
        finals.load_wire(tmp_path, "summary-92", "eng.1", "summary", {"event": ["92"]})


def test_private_postgres_duplicate_and_conflict_are_atomic_and_preserve_original_time(db):
    connect, _ = db
    raw = b"retained original"; digest = finals.digest(raw)
    with connect() as con:
        now = con.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
        first = {"fixture_id": "a", "revision": 1, "observed_at": finals.iso(now - timedelta(minutes=1)), "home_score": 2}
        with con.transaction():
            reported, = finals.retain_batch(con, [first], {digest: raw})
        with con.transaction():
            repeated, = finals.retain_batch(con, [first], {digest: raw})
        assert reported == repeated
        with pytest.raises(ValueError, match="conflicting immutable final result"), con.transaction():
            finals.retain_batch(con, [dict(first, fixture_id="b"), dict(first, home_score=3)], {digest: raw})
    with connect() as other:
        assert finals.saved_value(other, finals.PREFIX + "verified/a/1") == reported
        assert finals.saved_value(other, finals.PREFIX + "verified/b/1") is None
        assert finals.read_wire(finals.saved_value(other, finals.PREFIX + "wire/" + digest)) == raw
