"""Exercise the old and standalone evidence commands against two private copies of the adopted schema."""

from contextlib import contextmanager, redirect_stdout
from datetime import UTC, datetime, timedelta
import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from psycopg.types.json import Jsonb
import pytest

from tests.test_sports_paper_runtime_adoption import native
from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from polymarket_alpha_lab.papersim.football_evidence import __main__ as candidate
from polymarket_alpha_lab.papersim.football_evidence import collect, service
from polymarket_alpha_lab.papersim import soccer_model


NOW = datetime(2026, 11, 29, 10, tzinfo=UTC)
CLOSING = NOW + timedelta(minutes=2)
FINISHED = NOW - timedelta(hours=2)
FORECAST = NOW + timedelta(minutes=25)
SLUG = "epl-fixture-confirmed"
TOKEN = "3247"
CONDITION = "0x" + "1" * 64
TRACKED = (
    "football_forward_contract",
    "football_forward_observation",
    "football_forward_close",
    "football_forward_result",
    "football_forward_work",
    "source_cache",
)


def create_inputs(connect):
    with connect() as conn:
        conn.execute("CREATE ROLE evidence_worker")
        conn.execute("CREATE DATABASE evidence_seed TEMPLATE fx50_template")
    with connect("evidence_seed") as conn:
        conn.execute("SET search_path = football_notify, pg_catalog")
        conn.execute("GRANT USAGE ON SCHEMA football_notify TO evidence_worker")
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA football_notify TO evidence_worker")
        # The existing candidate recheck obtains a FOR SHARE lock on this row.
        conn.execute("GRANT UPDATE(id) ON fixture TO evidence_worker")
        conn.execute(
            "GRANT INSERT,UPDATE ON football_forward_close,football_forward_result,football_forward_contract,"
            "football_forward_observation,football_forward_work,source_cache TO evidence_worker"
        )
        conn.execute(
            "INSERT INTO fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen) "
            "VALUES('forecast',1,%s,'scheduled',%s,false,false,%s,%s)",
            (NOW + timedelta(minutes=25), Jsonb({"league": "epl"}), NOW, NOW),
        )
        match = {
            "id": "forecast-model",
            "kickoff": FORECAST.isoformat(),
            "league": "epl",
            "base_slug": SLUG,
            "fixture_id": "409",
            "fotmob_league_id": "47",
            "fotmob_home_id": "1",
            "fotmob_away_id": "2",
            "home": "Home",
            "away": "Away",
            "root_event_id": "204",
        }
        match["model"] = {
            "observed_at": NOW.isoformat(),
            "fixture_id": "409",
            "kickoff": FORECAST.isoformat(),
            "team_ids": ["1", "2"],
            "sha256": "a" * 64,
            "variant_names": list(soccer_model.SWEEP_NAMES),
            "lambdas": [[1.4, 1.1] for _ in soccer_model.SWEEP_NAMES],
            "over_2_5_hits": 3,
        }
        conn.execute(
            "INSERT INTO fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen) "
            "VALUES('forecast-model',1,%s,'scheduled',%s,false,false,%s,%s)",
            (FORECAST, Jsonb(match), NOW, NOW),
        )
        for key, match_id, kickoff in (("close", "407", CLOSING), ("settle", "408", FINISHED)):
            conn.execute(
                """INSERT INTO football_forward_contract
                (fixture_key,fixture_revision,market_id,outcome,kickoff,league,fixture_id,team_ids,provider_league_id,
                market_kind,side,condition_id,token_id,rule,source_url,evidence) VALUES
                (%s,1,'202','Yes',%s,'epl',%s,ARRAY['1','2'],'47','match_winner','home',%s,%s,
                 'regulation_90_plus_stoppage','fixture:match',%s)""",
                (key, kickoff, match_id, CONDITION, TOKEN, Jsonb({"direct_contract_verified": True})),
            )
        for key, kickoff in (
            ("close", CLOSING),
            ("settle", FINISHED),
            ("pending", CLOSING),
            ("binding", FORECAST),
        ):
            issued = min(kickoff, NOW) - timedelta(minutes=40)
            direction = (
                {"fixture": match, "side": "under", "line": 2.5, "condition_id": CONDITION, "token_id": "922"}
                if key == "binding"
                else {"fixture": {}}
            )
            market_id, outcome = ("203", "Under") if key == "binding" else ("202", "Yes")
            conn.execute(
                """INSERT INTO football_forward_recommendation
                (fixture_key,fixture_revision,market_id,outcome,model_version,stage,kickoff,issued_at,book_observed_at,
                 valid_until,entry_price,model_probability,net_edge,worst_edge,adjusted_edge,evidence)
                VALUES (%s,1,%s,%s,'published','preview',%s,%s,%s,%s,.42,.57,.1,.1,.1,%s)""",
                (key, market_id, outcome, kickoff, issued, issued, kickoff, Jsonb(direction)),
            )
    with connect() as conn:
        conn.execute("CREATE DATABASE evidence_original TEMPLATE evidence_seed")
        conn.execute("CREATE DATABASE evidence_candidate TEMPLATE evidence_seed")


def published_detail(match_id, **_kwargs):
    kickoff = {"407": CLOSING, "408": FINISHED, "409": FORECAST}[match_id]
    finished = kickoff == FINISHED
    return {
        "general": {
            "matchId": match_id,
            "leagueId": 47,
            "homeTeam": {"id": 1},
            "awayTeam": {"id": 2},
            "matchTimeUTCDate": kickoff.isoformat(),
        },
        "header": {
            "status": {
                "utcTime": kickoff.isoformat(),
                "started": finished,
                "finished": finished,
                "cancelled": False,
                "reason": {"shortKey": "fulltime_short", "short": "FT"},
                "scoreStr": "2 - 1",
            }
        },
        "ongoing": False,
    }


def published_book(feed, url, _budget, clock, opener=None):
    raw = {
        "id": "203",
        "slug": SLUG + "-total-2pt5",
        "conditionId": CONDITION,
        "description": feed._REGULATION,
        "question": "Total 2.5 goals?",
        "groupItemTitle": "O/U 2.5",
        "sportsMarketType": "totals",
        "line": 2.5,
        "gameStartTime": FORECAST.isoformat(),
        "outcomes": ["Over", "Under"],
        "clobTokenIds": ["921", "922"],
        "outcomePrices": ["0.50", "0.50"],
        "feesEnabled": True,
        "feeSchedule": {"takerOnly": True, "exponent": 1, "rate": 0.05},
        "liquidityNum": 50_000,
        "active": True,
        "closed": False,
        "acceptingOrders": True,
        "enableOrderBook": True,
    }
    if url == feed.pm.GAMMA_BASE_URL + "/events/204":
        return {
            "id": "204",
            "slug": SLUG,
            "title": "Home vs. Away",
            "active": True,
            "closed": False,
            "startTime": FORECAST.isoformat(),
            "markets": [raw],
        }, clock()
    if url == feed.pm.GAMMA_BASE_URL + "/markets/203":
        return raw, clock()
    if url == feed.pm.GAMMA_BASE_URL + "/events/slug/" + SLUG + "-more-markets":
        return {}, clock()
    assert url == feed.pm.CLOB_BASE_URL + "/books"
    assert set(opener.tokens) in ({TOKEN}, {"921", "922"})
    return (
        [
            {
                "market": CONDITION,
                "asset_id": token,
                "timestamp": str(int(NOW.timestamp()) * 1000),
                "asks": [{"price": "0.44", "size": "700"}],
                "bids": [{"price": "0.42", "size": "100"}],
            }
            for token in opener.tokens
        ],
        clock(),
    )


def snapshot(conn):
    return {
        table: [
            row["item"]
            for row in conn.execute(
                "SELECT to_jsonb(t) AS item FROM " + table + " t ORDER BY to_jsonb(t)::text"
            ).fetchall()
        ]
        for table in TRACKED
    }


def run_member(connect, name, cli, forward, bindings, *, original):
    @contextmanager
    def open_business(*, read_only=False):
        with connect(name) as conn:
            conn.execute("SET ROLE evidence_worker")
            conn.execute("SET search_path = football_notify, pg_catalog")
            if read_only:
                conn.execute("SET default_transaction_read_only=on")
            yield conn

    outcomes = []
    states = []
    argv = ["football_learning", "evidence"] if original else ["football_evidence"]
    with (
        patch.object(bindings, "connect", open_business),
        patch.object(forward.store, "db_now", lambda _: NOW),
        patch.object(forward.feed, "_clock", lambda moment: lambda: moment),
        patch.object(forward.feed.fotmob, "fetch_match_details", published_detail),
        patch.object(
            forward.feed, "_public", lambda *args, **kwargs: published_book(forward.feed, *args, **kwargs)
        ),
    ):
        for _ in range(2):
            out = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(out):
                cli.main()
            outcomes.append(out.getvalue())
            with open_business(read_only=True) as conn:
                states.append(snapshot(conn))
                assert conn.execute(
                    "SELECT has_table_privilege(current_user, "
                    "'football_notify.sports_portfolio_position','INSERT') AS allowed"
                ).fetchone() == {"allowed": False}
        with connect(name) as blocker:
            blocker.execute(
                "SELECT pg_advisory_lock(%s,%s)", (forward.store.LOCK_NAMESPACE, forward.COLLECT_LOCK)
            )
            out = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(out):
                cli.main()
            assert json.loads(out.getvalue()) == {"state": "already_running"}
        if not original:
            with open_business(read_only=True) as conn:
                assert candidate.preflight(conn) == {"state": "ready", "task": "evidence"}
            with connect(name) as admin:
                admin.execute(
                    "ALTER INDEX football_notify.football_forward_contract_kickoff RENAME TO missing_for_test"
                )
            with (
                patch.object(sys, "argv", argv),
                pytest.raises(SystemExit, match="football_evidence_failed_StoreError"),
            ):
                cli.main()
    return outcomes, states


def test_reference_and_project_entry(native, tmp_path, monkeypatch):
    reference = restore_reference(tmp_path / "reference")
    monkeypatch.syspath_prepend(str(reference))
    import football_forward
    import football_learning
    import football_store

    connect, _dump = native
    create_inputs(connect)
    old = run_member(
        connect, "evidence_original", football_learning, football_forward, football_store, original=True
    )
    new = run_member(connect, "evidence_candidate", candidate, collect, service, original=False)
    assert old == new
    messages, rows = new
    first, second = map(json.loads, messages)
    assert first == {
        "state": "collected",
        "closing_fixtures": 1,
        "closing_quotes": 1,
        "forecast_fixtures": 2,
        "observations": 2,
        "recommendation_contracts": 1,
        "settling_fixtures": 1,
        "results": 1,
    }
    assert second == dict.fromkeys(first, 0) | {"state": "collected"}
    assert rows[0]["football_forward_result"][0]["won"] is True
    assert rows[0]["football_forward_close"][0]["price"] == 0.43
    (binding,) = (c for c in rows[0]["football_forward_contract"] if c["fixture_key"] == "binding")
    assert binding["outcome"] == "Under" and binding["token_id"] == "922"
    observed = rows[0]["football_forward_observation"]
    assert {o["outcome"] for o in observed} == {"Over", "Under"}
    assert all(len(o["evidence"]["variants"]) == len(soccer_model.SWEEP_NAMES) for o in observed)
    assert all(
        o["decision"] == "rejected" and o["evidence"]["lineup_review"]["basis"] == "news_baseline_missing"
        for o in observed
    )
    assert {r["reason"] for r in rows[0]["football_forward_work"]} == {
        "captured",
        "source_pending",
        "model_or_fixture_unavailable",
    }
    assert all(rows[0][table] == rows[1][table] for table in TRACKED if table != "source_cache")
    if output := os.environ.get("FOOTBALL_EVIDENCE_TRIAL"):
        Path(output).write_text(
            json.dumps(
                {
                    "observed_utc": datetime.now(UTC).isoformat(),
                    "native_postgresql_private_databases": 2,
                    "normal_runs_per_database": 2,
                    "complete_persisted_rows_and_stdout_matched": True,
                    "original_and_candidate_lock_contended": "already_running",
                    "missing_index_cli_failure": "football_evidence_failed_StoreError",
                    "isolated_role_can_insert_cny_positions": False,
                    "first": first,
                    "second": second,
                    "bound_preexisting_direction": binding["outcome"],
                    "forecast_rejected_with_missing_news": len(observed),
                    "model_variants_per_forecast": len(soccer_model.SWEEP_NAMES),
                    "closing_midpoint": rows[0]["football_forward_close"][0]["price"],
                    "regulation_result_won": rows[0]["football_forward_result"][0]["won"],
                    "work_reasons": sorted({r["reason"] for r in rows[0]["football_forward_work"]}),
                    "rows_after_first": {k: len(v) for k, v in rows[0].items()},
                    "data": "synthetic public market and match responses on the project native schema",
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
