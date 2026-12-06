"""Original basketball front-window and native-promotion cases on an isolated research schema."""

from datetime import timedelta
from decimal import Decimal

from polymarket_alpha_lab.papersim import evaluation, store_psycopg
from polymarket_alpha_lab.papersim.basketball_scan.forward import active_scopes
from polymarket_alpha_lab.papersim.football_admission import policy as admission
from polymarket_alpha_lab.papersim.sports_settlement import database as store, forward, public_data as feed
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb as Jsonb



def _fixture(connection, key, league, kickoff, seen, *, model=None):
    info = {"id": key, "league": league, "sport": "basketball", "kickoff": feed.utc_iso(kickoff),
            "home": "Home Team", "away": "Away Team"}
    if model:
        info["model"] = model
    connection.execute("""
        INSERT INTO football_notify.fixture
            (id, revision, kickoff, fixture_state, info, watch, highlight, first_seen, last_seen)
        VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)
    """, (key, kickoff, Jsonb(info), seen, seen))
    return info


def _review(info, at, observed=None):
    version = forward.LEAGUE_SCOPES[info["league"]][0]
    common = {"league": info["league"], "fixture_key": info["id"], "kickoff": info["kickoff"],
              "market_kind": "total", "line": 159.5, "market_id": "100", "condition_id": "cond-100",
              "contract_digest": "digest-100", "settlement_scope": forward.basketball.EXPLICIT_OT,
              "independent_fixture": {"id": "987"}, "market_probability": 0.50, "model_probability": 0.55,
              "model_version": version, "book_observed_at": feed.utc_iso(observed or at),
              "book_received_at": feed.utc_iso(at), "direct_contract_verified": True, "fee_rate": 0.05,
              "near_two_cent_depth": 950.0, "entry_price": 0.51, "reasons": ["research_only", "exec_edge_unmet"]}
    return {"status": "watch", "reason_code": "research_only", "observations": [
        common | {"outcome": "Over", "token_id": "200"}, common | {"outcome": "Under", "token_id": "201"},
        common | {"market_id": "101", "market_kind": "spread", "outcome": "Left", "token_id": "222"},
    ]}


def test_prospective_exact_market_rows_are_append_only_and_resolved(research_connect, monkeypatch):
    with research_connect() as connection:
        registered = forward._register(connection)
        kickoff = registered + timedelta(minutes=33)
        _fixture(connection, "current-cup", "bkeurocup", kickoff, registered)
        _fixture(connection, "pre-registration", "bkbbl", registered + timedelta(minutes=29), registered)
        _fixture(connection, "excluded-league", "euroleague", kickoff, registered)
        time = {"now": registered + timedelta(minutes=4)}
        monkeypatch.setattr(store, "db_now", lambda connection: time["now"])

        def inspect(info, at, phase):
            assert info["id"] == "current-cup"
            assert info["_forward_market_ids"] == (["100"] if phase == "closing" else [])
            return _review(info, at)

        monkeypatch.setattr(forward.basketball, "review", inspect)
        now = forward.tick(connection)
        assert now["captured_this_run"] == {"forward": 1}
        assert now["leagues"]["bkeurocup"]["paired_quotes"] == 2
        assert forward.tick(connection)["captured_this_run"] == {}
        shot = connection.execute("SELECT * FROM football_notify.basketball_forward_snapshot").fetchone()
        assert shot["complete"]
        assert [x["token_id"] for x in shot["observations"]] == ["200", "201"]
        assert shot["observations"][0]["reasons"] == ["exec_edge_unmet", "research_only"]
        assert shot["observations"][0]["fee_rate"] == 0.05

        time["now"] = kickoff - timedelta(minutes=2)
        connection.execute("UPDATE football_notify.fixture SET last_seen = %s", (time["now"],))
        assert forward.tick(connection)["captured_this_run"] == {"closing": 1}

        queried = []

        def resolve(info, signal, now):
            token = signal["token_id"]
            queried.append(token)
            payout = int(token == "200")
            return {"result": "win" if payout else "loss", "resolved_at": kickoff + timedelta(hours=1),
                    "evidence": {"market_id": "100", "selected_token": token, "selected_payout": payout,
                                 "condition_id": "cond-100", "contract_digest": "digest-100", "final_total": 165,
                                 "token_order": ["200", "201"], "outcome_order": ["Over", "Under"],
                                 "gamma_terminal_prices": [1, 0]}}

        time["now"] = kickoff + timedelta(hours=3)
        monkeypatch.setattr(forward.basketball, "result", resolve)
        now = forward.tick(connection)
        assert now["results_this_run"] == {"win": 1, "loss": 1}
        assert queried == ["200"]
        assert now["leagues"]["bkeurocup"]["terminal_results"] == 2
        assert forward.tick(connection)["results_this_run"] == {}
        later = connection.execute("""
            SELECT observations FROM football_notify.basketball_forward_snapshot WHERE sample_id = %s
        """, (shot["sample_id"],)).fetchone()
        assert later["observations"] == shot["observations"]
        assert connection.execute("""
            SELECT to_regclass('football_notify.sports_portfolio_position') AS ledger
        """).fetchone()["ledger"] is None


def test_expired_window_is_not_backfilled_and_stale_book_is_a_gap(research_connect, monkeypatch):
    with research_connect() as connection:
        registered = forward._register(connection)
        kickoff = registered + timedelta(days=2, minutes=30)
        _fixture(connection, "stale", "nba", kickoff, kickoff - timedelta(minutes=30))
        time = {"now": kickoff - timedelta(minutes=29)}
        monkeypatch.setattr(store, "db_now", lambda connection: time["now"])
        monkeypatch.setattr(forward.basketball, "review", lambda info, at, phase: _review(
            info, at, observed=at - timedelta(minutes=8)))
        assert forward.tick(connection)["captured_this_run"] == {"forward": 1}
        shot = connection.execute("""
            SELECT * FROM football_notify.basketball_forward_snapshot WHERE fixture_key = 'stale'
        """).fetchone()
        assert not shot["complete"]
        assert "book_clock_unverified" in shot["observations"][0]["reasons"]
        assert forward.status(connection)["leagues"]["nba"]["paired_quotes"] == 0
        time["now"] = kickoff - timedelta(minutes=19)
        assert forward.tick(connection)["captured_this_run"] == {}


def test_settlement_tick_isolates_fixture_review_failed_writes_results_and_other_stages(research_connect, monkeypatch):
    from polymarket_alpha_lab.papersim.sports_settlement import service

    with research_connect() as connection:
        registered = forward._register(connection)
        kickoff = registered + timedelta(minutes=33)
        for key in ("a-review", "b-write", "c-healthy"):
            _fixture(connection, key, "bkeurocup", kickoff, registered)
        monkeypatch.setattr(store, "db_now", lambda _: registered + timedelta(minutes=4))
        record = forward._record

        def capture(row, at, phase):
            if row["id"] == "a-review":
                raise AttributeError("synthetic capture failure")
            return _review(row, at)

        def write(conn, row, *rest):
            if row["id"] == "b-write":
                conn.execute("SELECT 1 / 0")
            return record(conn, row, *rest)

        def failed_settlement(conn, **_):
            with conn.transaction():
                conn.execute("SELECT 1 / 0")

        queried = []
        monkeypatch.setattr(forward.basketball, "review", capture)
        monkeypatch.setattr(forward, "_record", write)
        monkeypatch.setattr(forward, "_due_results", lambda conn, at: queried.append(at) or [])
        monkeypatch.setattr(service, "settle", failed_settlement)
        monkeypatch.setattr(service, "college_scan", lambda conn, window_only: conn.execute("SELECT 1 AS checked").fetchone())
        report = service.settle_and_collect(connection, restart_key="synthetic")
        observed = report["basketball_observations"]
        assert report["settlement"]["reason_code"] == "settlement_failed"
        assert observed["captured_this_run"] == {"forward": 2}
        assert [(err["fixture"], err["reason_code"]) for err in observed["errors"]] == [
            ("a-review", "review_failed"), ("b-write", "capture_write_failed"),
        ]
        assert len(queried) == 1
        assert report["college_price_window"] == {"checked": 1}
        rows = connection.execute("SELECT fixture_key, complete, reason_code FROM football_notify.basketball_forward_snapshot ORDER BY fixture_key").fetchall()
        assert [(r["fixture_key"], r["complete"], r["reason_code"]) for r in rows] == [
            ("a-review", False, "review_failed"), ("c-healthy", True, "research_only"),
        ]


def _managed_snapshot(connection, registered, league, market, *, phase="forward", **changes):
    started = registered + timedelta(minutes=10)
    kickoff = started + timedelta(minutes=29 if phase == "forward" else 2)
    key = f"{league}-{market}"
    model_digest = "e" * 64
    version = forward.LEAGUE_SCOPES[league][0]
    info = _fixture(connection, key, league, kickoff, registered, model={"model_version": version, "sha256": model_digest})
    normalized = _review(info, started)["observations"][0]
    observation = normalized | {"market_id": market, "model_digest": model_digest, "contract_digest": "f" * 64,
                                "condition_id": "0x" + format(int(market), "064x")} | changes
    row = {"id": key, "revision": 1, "phase": phase, "info": info, "kickoff": kickoff}
    assert forward._record(connection, row, {"observations": [observation]}, started, started)
    return (observation["condition_id"], observation["market_id"], kickoff)


def test_euro_totals_status_distinguishes_discovery_window_and_contract_from_nba(research_connect, tmp_path, monkeypatch):
    marker = tmp_path / ".local" / "postgres" / "instance.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}")
    monkeypatch.setenv("PAPERSIM_MANAGED_REPO_ROOT", str(tmp_path))
    with research_connect() as connection:
        report = forward.status(connection)
        assert report["state"] == "unregistered"
        assert report["managed_promotion"]["reason_code"] == "managed_forward_study_unregistered"
        registered = forward._register(connection)
        monkeypatch.setattr(store, "db_now", lambda _: registered + timedelta(hours=1))
        _managed_snapshot(connection, registered, "nba", "501")
        report = forward.status(connection)
        assert report["leagues"]["nba"]["forward_windows"] == 1
        assert report["managed_promotion"]["leagues"] == ["bkbbl", "bkeurocup"]
        assert report["managed_promotion"]["reason_code"] == "managed_euro_totals_no_market_fixtures"
        _fixture(connection, "upcoming-bbl", "bkbbl", registered + timedelta(hours=3), registered)
        report = forward.status(connection)
        assert report["leagues"]["bkbbl"]["discovered_fixtures"] == 1
        assert report["managed_promotion"]["reason_code"] == "managed_euro_totals_no_forward_windows"
        _managed_snapshot(connection, registered, "bkeurocup", "502", settlement_scope="overtime_unverified")
        report = forward.status(connection)
        assert report["leagues"]["bkeurocup"]["forward_windows"] == 1
        assert report["managed_promotion"]["reason_code"] == "managed_euro_totals_forward_binding_unverified"
        assert report["managed_promotion"]["active_scopes"] == []


def test_native_gate_receipt_and_pause_are_required_for_exact_scope(research_connect, tmp_path, monkeypatch):
    from psycopg.rows import tuple_row

    monkeypatch.setenv("PAPERSIM_MANAGED_REPO_ROOT", str(tmp_path))
    with research_connect() as connection:
        registered = forward._register(connection)
        now = registered + timedelta(hours=1)
        exact = _managed_snapshot(connection, registered, "bkbbl", "600")
        cup = _managed_snapshot(connection, registered, "bkeurocup", "601", line=161.5)
        _managed_snapshot(connection, registered, "bkbbl", "602", model_version="another-version")
        _managed_snapshot(connection, registered, "bkeurocup", "603", direct_contract_verified=False)
        _managed_snapshot(connection, registered, "bkeurocup", "604", phase="closing")
        _managed_snapshot(connection, registered, "bkeurocup", "605", settlement_scope="overtime_unverified")
        _managed_snapshot(connection, registered, "bkbbl", "606", line=160)
        _managed_snapshot(connection, registered, "bkbbl", "607", model_digest="0" * 64)
        bbl_scope = ("bkbbl", "total", Decimal("159.5"), None, forward.models.EURO_VERSION)
        cup_scope = ("bkeurocup", "total", Decimal("161.5"), None, forward.models.EURO_VERSION)
        assert forward._managed_contracts(connection, now) == (
            {exact: bbl_scope[:4], cup: cup_scope[:4]},
            {bbl_scope: {"registered": registered}, cup_scope: {"registered": registered}},
        )
        assert not active_scopes(connection, now=now)
        assert forward.status(connection)["managed_promotion"]["reason_code"] == "managed_papersim_database_unavailable"

        marker = tmp_path / ".local" / "postgres" / "instance.json"
        marker.parent.mkdir(parents=True)
        marker.write_text("{}")

        def native_connection(root):
            assert root == tmp_path
            session = research_connect()
            session.row_factory = tuple_row
            session.autocommit = False
            return session

        monkeypatch.setattr(store_psycopg, "connect_managed", native_connection)
        with research_connect() as native:
            native.execute("""
                CREATE SCHEMA IF NOT EXISTS papersim;
                CREATE TABLE IF NOT EXISTS papersim.scan_runs (
                    scan_id bigint PRIMARY KEY, gate_version text, is_legacy boolean, params jsonb
                );
                CREATE TABLE IF NOT EXISTS papersim.candidates (
                    scan_id bigint, candidate_id bigint PRIMARY KEY, event_start_at timestamptz,
                    model_version text, market_id text, condition_id text, evaluated_at timestamptz,
                    conclusion text, is_legacy boolean
                )
            """)
        assert forward._managed_promotion(connection, now) == ({}, "exact_managed_paper_queue_unverified")

        passing = {"status": evaluation.VERDICT_PASS, "paused": False, "managed_report_covers_scope": True,
                   "managed_report_sha256": "a" * 64, "queue": {"model_key": "bbl-model", "market_type": "total",
                                                                "gate_version": "gates"}}
        decisions = {bbl_scope: passing, cup_scope: passing | {"managed_report_covers_scope": False}}

        def read_project(native, actual_bindings, study, cutoff):
            assert native.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
            assert actual_bindings == {exact: bbl_scope[:4], cup: cup_scope[:4]}
            assert study[bbl_scope]["registered"] == registered and cutoff == now
            return decisions

        monkeypatch.setattr(admission, "_read_managed_promotion", read_project)
        latches = {}
        monkeypatch.setattr(store_psycopg, "latched_pauses", lambda native: latches)
        assert active_scopes(connection, now=now) == frozenset({bbl_scope})
        latches["CROSS_LEAGUE|bbl-model|total|gates|official-basketball"] = (False, True)
        assert not active_scopes(connection, now=now)
        latches.clear()
        decisions[bbl_scope] = passing | {"status": evaluation.VERDICT_NOT_ASSESSABLE}
        assert not active_scopes(connection, now=now)
