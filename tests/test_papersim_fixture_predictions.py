from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim import fixture_predictions as coverage
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 2, 10, tzinfo=UTC)


def fixture(key="g1", *, minutes=45, watch=True):
    tip = NOW + timedelta(minutes=minutes)
    return {"id": key, "revision": 1, "kickoff": tip, "first_seen": NOW - timedelta(hours=8),
            "last_seen": NOW - timedelta(minutes=1), "fixture_state": "scheduled", "watch": watch,
            "info": {"id": key, "sport": "football", "league": "epl", "root_event_id": "91", "state": "scheduled", "home": "H",
                     "away": "A", "kickoff": tip.isoformat()}, "saved": None}


def market(row):
    midpoints = {"home": 0.45, "draw": 0.25, "away": 0.3}
    legs = [{"market_id": str(i), "condition_id": "0x" + str(i) * 64, "first_outcome": side,
             "sha256": "d" * 64, "event_id": "91", "quoted_at": NOW.isoformat(), "bid": p, "ask": p}
            for i, (side, p) in enumerate(midpoints.items(), 1)]
    return {"basis": "market_reference", "models": [], "reason": "gamma_full_game_bid_ask_midpoints", "fixture_id": row["id"],
            "revision": row["revision"], "kickoff": row["kickoff"].isoformat(),
            "raw_midpoints": midpoints, "quoted_at": NOW.isoformat(), "event_id": "91", "sha256": "d" * 64,
            "scope": "regulation_and_stoppage_time", "normalization_sum": 1., "quotes": legs,
            "observed_at": NOW.isoformat(), "valid_until": (NOW + timedelta(minutes=5)).isoformat(),
            "probabilities": {"home": 0.45, "draw": 0.25, "away": 0.3}}


def test_recommendation_uses_the_official_assessment_and_cannot_be_inferred_from_a_forecast():
    row = fixture()
    forecast = {"probabilities": {"home": 0.8}, "basis": "team_model"}
    assert coverage._decision(row, forecast, None, None, NOW)["reason"] == "independent_fixture_missing"
    checked = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
               "coverage": "evaluated", "reviewed": NOW}
    assert coverage._decision(row, forecast, checked, None, NOW)["reason"] == "thresholds_unmet"
    issued = {"direction": "home", "model_version": "v", "issued_at": NOW,
              "valid_until": NOW + timedelta(minutes=2)}
    assert coverage._decision(row, forecast, checked, issued, NOW)["status"] == "recommended"
    assert coverage._decision(row, forecast, checked, issued, row["kickoff"])["status"] == "previously_recommended"
    assert coverage._decision(dict(row, fixture_state="cancelled"), forecast, checked, issued, NOW)["status"] == "previously_recommended"


def test_postgame_and_missing_sources_remain_distinguishable_from_a_prediction():
    row = fixture(minutes=-15)
    assert coverage._forecast(row, NOW, {}, {})["probabilities"] == {}
    source_time = (row["kickoff"] - timedelta(minutes=75)).isoformat()
    replay = {"basis": "sealed_pregame_research", "probabilities": {"home": 0.4}, "fixture_id": row["id"],
              "revision": 1, "kickoff": row["kickoff"].isoformat(), "reconstructed_after_kickoff": True,
              "source_report_sha256": "2" * 64, "model_file_sha256": "3" * 64,
              "observed_at": source_time, "recorded_at": NOW.isoformat(),
              "models": [{"observed_at": source_time, "sha256": "4" * 64}]}
    assert coverage._forecast(dict(row, replay=replay), NOW, {}, {}) == replay
    for invalid in (dict(replay, fixture_id="other"), dict(replay, observed_at=NOW.isoformat()),
                    dict(replay, recorded_at=(NOW + timedelta(seconds=1)).isoformat())):
        assert not coverage._forecast(dict(row, replay=invalid), NOW, {}, {})["probabilities"]
    future = fixture()
    future["market_reference"] = market(future)
    future["market_wire_sha256"] = "d" * 64
    assert coverage._forecast(future, NOW, {}, {})["basis"] == "market_reference"
    assert not coverage._forecast(future, NOW + timedelta(minutes=5), {}, {})["probabilities"]
    assert not coverage._market(dict(future, revision=2), NOW)


def test_every_fixture_has_a_decision_and_missing_or_expired_results_are_repaired_in_postgres(db):
    connect, _ = db
    rows = [fixture(), fixture("g2", watch=False)]
    with connect() as conn:
        for row in rows:
            conn.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,%(revision)s,%(kickoff)s,%(fixture_state)s,%(info)s,%(watch)s,false,
                        %(first_seen)s,%(last_seen)s)""", dict(row, info=jsonb(row["info"])))
        pending = coverage.report(conn, NOW)
        assert pending["stats"]["fixtures"] == pending["stats"]["with_decision"] == 2
        assert pending["stats"]["pending_persistence"] == 2
        assert coverage.reconcile(conn, NOW)["changed"] == 2
        assert coverage.reconcile(conn, NOW)["changed"] == 0
        conn.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)",
                     (coverage.PREFIX + "market-wire/" + "d" * 64, jsonb({"sha256": "d" * 64})))
        name = coverage.PREFIX + "market/g1/1"
        conn.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)", (name, jsonb(market(rows[0]))))
        assert coverage.reconcile(conn, NOW)["changed"] == 1
        repaired = coverage.report(conn, NOW)["fixtures"][0]
        assert repaired["forecast"]["probabilities"] == market(rows[0])["probabilities"]
        assert repaired["decision"]["status"] == "not_recommended"
        later = NOW + timedelta(minutes=6)
        assert coverage.reconcile(conn, later)["changed"] == 1
        expired = coverage.report(conn, later)["fixtures"][0]
        assert expired["last_available_forecast"]["basis"] == "market_reference"
        assert not expired["forecast"]["probabilities"]
        assert coverage.reconcile(conn, later)["changed"] == 0
        conn.execute("UPDATE football_notify.fixture SET revision=2 WHERE id='g1'")
        assert coverage.reconcile(conn, later)["changed"] == 1
        revised = coverage.report(conn, later)["fixtures"][0]
        assert revised["revision"] == 2 and "last_available_forecast" not in revised
        assert conn.execute("SELECT count(*) AS n FROM football_notify.sports_portfolio_position").fetchone()["n"] == 0


def test_prediction_query_and_csv_show_finals_without_changing_the_pregame_record(db, monkeypatch):
    import csv
    from io import StringIO
    from polymarket_alpha_lab.papersim import fixture_results
    from tools.sports_paper_handoff.fixture_predictions.export_csv import export

    connect, _ = db
    games = [fixture("finished", minutes=-150), fixture("unverified", minutes=-120),
             dict(fixture("postponed", minutes=-60), fixture_state="postponed"), fixture("future")]
    final = {"state": "final", "home_score": 0, "away_score": 2, "basis": "espn_research_final",
             "observed_at": NOW.isoformat(), "recorded_at": NOW.isoformat()}
    calls = []

    def lookup(connection, rows, as_of):
        calls.append((as_of, [r["id"] for r in rows]))
        return {("finished", 1): final}

    monkeypatch.setattr(fixture_results, "retained_results", lookup)
    with connect() as conn:
        for row in games:
            conn.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,%(revision)s,%(kickoff)s,%(fixture_state)s,%(info)s,%(watch)s,false,
                        %(first_seen)s,%(last_seen)s)""", dict(row, info=jsonb(row["info"])))
        coverage.reconcile(conn, NOW)
        assert calls == []
        report = coverage.report(conn, NOW, hours=1, past_hours=3)
        assert calls == [(NOW, ["finished", "unverified"])]
        assert report["stats"]["final_result_states"] == {"final": 1, "no_verified_final": 1, "postponed": 1, "not_started": 1}
        entry = next(row for row in report["fixtures"] if row["fixture_id"] == "finished")
        frozen = conn.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s",
                              (coverage.PREFIX + "current/finished/1",)).fetchone()["payload"]
        assert entry["final_result"] == final and entry["persisted"]
        assert "final_result" not in frozen and frozen["sha256"] == entry["sha256"]
        assert frozen["forecast"] == entry["forecast"] and frozen["decision"] == entry["decision"]
        stream = StringIO()
        export(report, stream)
        csv_rows = {r["比赛编号"]: r for r in csv.DictReader(StringIO(stream.getvalue()))}
        assert csv_rows["finished"]["主队终场得分"] == "0" and csv_rows["finished"]["客队终场得分"] == "2"
        assert csv_rows["finished"]["赛果补记时间（北京）"] == "2026-12-02 18:00:00"
        assert csv_rows["unverified"]["完赛状态"] == "尚无可核终场比分" and csv_rows["unverified"]["主队终场得分"] == ""
