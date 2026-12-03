import io
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim.basketball_scan import focus_input_reader as reader
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.sports_settlement import college
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 3, 15, tzinfo=UTC)
TIP = NOW + timedelta(hours=2)


@pytest.mark.parametrize("packet", [
    {"as_of": "2026-12-03T15:00", "fixtures": []},
    {"as_of": NOW.isoformat(), "fixtures": [["private-invalid-input", True, TIP.isoformat()]]},
    {"as_of": NOW.isoformat(), "fixtures": [["private-invalid-input", 1, "2026-12-03T14:30"]]},
    {"as_of": NOW.isoformat(), "fixtures": [], "extra": "private-invalid-input"},
])
def test_bad_request_returns_only_a_fixed_public_error(monkeypatch, capsys, packet):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(packet)))
    monkeypatch.setattr(reader, "connect_sports_paper_peer", lambda **_: pytest.fail("invalid request opened database"))
    assert reader.main() == 1
    assert capsys.readouterr() == ('{"state":"error","reason":"college_focus_inputs_unavailable"}\n', "")


def test_empty_batch_and_database_failure_have_distinct_exit_and_payload(monkeypatch, capsys):
    def fail_connect(*, read_only):
        assert read_only
        raise RuntimeError("private-connection-detail")

    monkeypatch.setattr(reader, "connect_sports_paper_peer", fail_connect)
    for fixtures, exit_code, result in (
        ([], 0, {"state": "complete", "forecasts": {}}),
        ([["school-game", 1, TIP.isoformat()]], 1, {"state": "error", "reason": "college_focus_inputs_unavailable"}),
    ):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"as_of": NOW.isoformat(), "fixtures": fixtures})))
        assert reader.main() == exit_code
        captured = capsys.readouterr()
        assert json.loads(captured.out) == result and not captured.err


def test_current_revision_sides_cutoff_leagues_and_unlimited_fixture_read(db, monkeypatch):
    connect, _ = db
    before = NOW - timedelta(hours=1)
    requests = []
    wanted = set()
    eligible = [(f"{league}-{index}", league) for league in ("cbb", "cwbb") for index in range(45)]
    controls = [(key, "cbb") for key in ("different-revision", "different-kickoff", "updated-later", "cancelled", "football")]
    controls.append(("nba", "nba"))
    with connect() as conn, conn.transaction():
        for key, league in eligible + controls:
            state = "cancelled" if key == "cancelled" else "scheduled"
            sport = "football" if key == "football" else "basketball"
            seen = NOW + timedelta(seconds=1) if key == "updated-later" else before
            info = {"id": key, "kickoff": TIP.isoformat(), "sport": sport, "state": state, "league": league}
            conn.execute(
                """INSERT INTO football_notify.fixture (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                   VALUES(%s,2,%s,%s,%s,false,false,%s,%s)""", (key, TIP, state, jsonb(info), before, seen),
            )
            url = ("https://site.api.espn.com/apis/site/v2/sports/basketball/"
                   + ("womens" if league == "cwbb" else "mens") + "-college-basketball/scoreboard?dates=20261203&groups=50&limit=200")
            conn.execute(
                """INSERT INTO football_notify.college_basketball_forecast
                   (fixture_key,revision,kickoff,league,model_version,observed_at,official_id,home_id,away_id,neutral,
                    ratings_through,home_probability,source_url)
                   VALUES(%s,2,%s,%s,%s,%s,'123','543','987',false,%s,0.625,%s)""",
                (key, TIP, league, college.VERSION, before, NOW.date() - timedelta(days=2), url),
            )
            revision = 1 if key == "different-revision" else 2
            requested_kick = TIP + timedelta(seconds=1) if key == "different-kickoff" else TIP
            requests.append([key, revision, requested_kick.isoformat()])
        wanted = {key for key, _ in eligible}
    original = reader.college_focus_inputs

    def verify_transaction(conn, fixtures, as_of):
        assert conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
        assert conn.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read"
        assert len(fixtures) == len(wanted) and {r["id"] for r in fixtures} == wanted
        return original(conn, fixtures, as_of)

    monkeypatch.setattr(reader, "college_focus_inputs", verify_transaction)
    requests.append(requests[0])
    instant, requested = reader.parse_request({"as_of": NOW.isoformat(), "fixtures": requests})
    with connect() as conn:
        actual = reader.read(conn, instant, requested)
    assert set(actual) == wanted
    for key, model in actual.items():
        assert model.keys() == {
            "official_id", "home_id", "away_id", "neutral", "home_probability", "model_version",
            "model_observed_at", "source_url", "ratings_through", "kickoff", "revision",
        }
        assert model["home_probability"] == 0.625 and model["revision"] == 2
        assert model["ratings_through"] == "2026-12-01" and model["model_observed_at"] == reader.utc_iso(before)
        assert model["kickoff"] == reader.utc_iso(TIP) and model["neutral"] is False
        assert ("womens" if key.startswith("cwbb-") else "mens") + "-college-basketball/" in model["source_url"]
