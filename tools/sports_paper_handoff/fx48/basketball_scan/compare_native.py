"""Compare both registered basketball scans on a private native cluster with deterministic fixtures."""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from polymarket_alpha_lab.papersim.basketball_scan import __main__ as ordinary
from polymarket_alpha_lab.papersim.basketball_scan import forward, league_feed, service
from tests.test_sports_paper_runtime_adoption import native, seed_definition
from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx50 import adoption

NOW = datetime(2026, 11, 29, 16, 0, tzinfo=UTC)
TABLES = (
    "fixture",
    "fixture_alias",
    "job",
    "source_cache",
    "sports_portfolio_position",
    "sports_portfolio_account",
)


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(data.encode()).hexdigest()


def sample(key, tip=4, sport="basketball"):
    return {
        "id": key,
        "league": "nba",
        "kickoff": (NOW + timedelta(hours=tip)).isoformat(),
        "sport": sport,
        "home": "Away Home",
        "away": "Visiting Club",
        "state": "scheduled",
        "watch": True,
    }


def baseline(master, name):
    with master() as root:
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with master(name) as db:
        db.execute(seed_definition(adoption.load_catalog()[0][1]))
        db.execute("SET search_path=football_notify,pg_catalog")
        db.execute(
            "INSERT INTO source_cache VALUES (%s,%s)", ("basketball/1", Jsonb({"history": {"kept": True}}))
        )
        for i, sport in enumerate(("basketball", "football"), 1):
            info = sample("prior-" + sport, tip=7 + i, sport=sport)
            params = (
                info["id"],
                info["kickoff"],
                "scheduled",
                Jsonb(info),
                NOW - timedelta(hours=2),
                NOW - timedelta(hours=1),
            )
            db.execute(
                "INSERT INTO fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen) VALUES (%s,1,%s,%s,%s,false,false,%s,%s)",
                params,
            )


@contextmanager
def transaction(master, name, *, readonly=False):
    with master(name) as db:
        db.execute("SET search_path=football_notify,pg_catalog")
        if readonly:
            db.execute("SET default_transaction_read_only=on")
        yield db


def snapshot(master, name):
    with transaction(master, name, readonly=True) as db:
        return {
            table: [
                row["record"]
                for row in db.execute(
                    sql.SQL("SELECT to_jsonb(x) AS record FROM {} x ORDER BY to_jsonb(x)::text").format(
                        sql.Identifier(table)
                    )
                )
            ]
            for table in TABLES
        }


def run(master, name, entry, feed, promotion, original):
    baseline(master, name)
    step = [0]
    captured = []

    def discovery(now, hours, source_cache, managed_scopes):
        assert (
            now == NOW
            and hours == entry.daily.SCAN_HOURS
            and "history" in source_cache
            and not managed_scopes
        )
        if step[0] == 3:
            raise ValueError("simulated_discovery_failure")
        if step[0] == 4:
            return [sample("bad-sport", sport="football")], {"partial": False, "sources": {}}
        rows = [sample("scheduled-1")]
        if step[0] == 2:
            rows.append({"id": "invalid", "kickoff": NOW.isoformat(), "sport": "basketball"})
        return rows, {
            "partial": step[0] == 2,
            "sources": {"fixture": {"complete": step[0] != 2}},
            "source_cache": {"traversed": True},
            "nba_ratings_modeled": 0,
        }

    def visit():
        with transaction(master, name) as connection:
            return entry.scan(connection)

    with ExitStack() as patches:
        patches.enter_context(patch.object(entry.store, "db_now", lambda conn: NOW))
        patches.enter_context(patch.object(feed, "discover", discovery))
        patches.enter_context(patch.object(promotion, "active_scopes", lambda connection, now: frozenset()))
        patches.enter_context(
            patch.object(entry, "college_scan", lambda c: {"state": "awaiting_registration"})
        )
        if not original:
            with transaction(master, name, readonly=True) as c:
                assert ordinary.preflight(c)["read_only"]
        for i in (0, 1, 2):
            step[0] = i
            report = visit()
            state = snapshot(master, name)
            last_db_digest = digest(state)
            acquisition = "partial" if i == 2 else "complete"
            # The reference recorded market discovery alone. These fixtures require one NBA model and supply none.
            expected_stages = {
                "acquisition_state": acquisition, "state": "partial" if i == 2 else "blocked",
                "model_state": "blocked", "model_partial": True,
                "model_coverage": {"required": 1, "modeled": 0, "missing": 1, "status": "blocked"},
                "missing_model_reasons": {"unknown": 1},
            }
            saved_scan = next(row["payload"] for row in state["source_cache"] if row["cache_key"] == "basketball/scan")
            for summary in (report, saved_scan):
                assert summary["fixtures"] == 1 and summary["modeled"] == 0
                if original:
                    assert summary["state"] == acquisition and summary["model_partial"] is False
                    summary.update(expected_stages)
                else:
                    assert {key: summary[key] for key in expected_stages} == expected_stages
            by_id = {row["id"]: row for row in state["fixture"]}
            assert by_id["prior-basketball"]["missing_scans"] == min(i + 1, 2)
            assert by_id["prior-football"]["missing_scans"] == 0
            assert len(state["fixture_alias"]) == 1 and state["job"]
            assert not state["sports_portfolio_position"] and not state["sports_portfolio_account"]
            captured.append(
                {
                    "branch": report["state"],
                    "report": report,
                    "rows": {table: len(rows) for table, rows in state.items()},
                    "db_sha256": digest(state),
                }
            )
        with transaction(master, name) as locker:
            locker.execute("SELECT pg_advisory_lock(%s,%s)", (entry.store.LOCK_NAMESPACE, entry.PUBLIC_LOCK))
            lock = visit()
            assert (
                lock == {"state": "public_update_running"}
                and digest(snapshot(master, name)) == last_db_digest
            )
        step[0] = 3
        with pytest.raises(ValueError, match="simulated_discovery_failure"):
            visit()
        failed = snapshot(master, name)
        saved = next(r for r in failed["source_cache"] if r["cache_key"] == "basketball/scan")["payload"]
        assert saved["state"] == "failed" and saved["error"] == "ValueError"
        step[0] = 4
        with pytest.raises(ValueError, match="basketball_fixture_namespace_mismatch"):
            visit()
        assert failed == snapshot(master, name)
    return {"captures": captured, "locked": lock, "failure": saved, "after_failure_sha256": digest(failed)}


def catalog_comparison(original, candidate):
    from collections import defaultdict

    event = {
        "id": "99001",
        "gameId": "57007",
        "slug": "nba-atl-cha-2026-11-29",
        "startTime": (NOW + timedelta(hours=2)).isoformat(),
        "ended": False,
        "teams": [
            {"id": "11", "name": "Atlanta Hawks", "ordering": "away"},
            {"id": "12", "name": "Charlotte Hornets", "ordering": "home"},
        ],
        "sport": {"sport": "nba", "name": "NBA"},
        "tags": [],
    }
    child = {**event, "id": "99002", "parentEventId": "99001", "slug": event["slug"] + "-more-markets"}
    registry = {"nba": {"sport": "nba", "primaryTagId": "745", "tags": []}}

    def execution(feed):
        sets = []
        for case, rows in [
            ("root_and_child", [event, child]),
            ("conflicting_game", [event, child | {"gameId": "57009"}]),
            (
                "wrong_team_order",
                [event | {"teams": list(reversed([dict(x, ordering="home") for x in event["teams"]]))}],
            ),
        ]:
            found, rejected = feed._identities(
                {r["id"]: r for r in rows}, defaultdict(set), registry, NOW, NOW + timedelta(hours=72)
            )
            if case == "root_and_child":
                assert (
                    len(found) == 1
                    and len(found[0]["events"]) == 2
                    and rejected == 0
                    and found[0]["home"] == "Charlotte Hornets"
                )
            else:
                assert not found and rejected > 0
            sets.append({"case": case, "retained": len(found), "rejected": rejected, "sha256": digest(found)})
        with ExitStack() as scope:
            scope.enter_context(
                patch.object(
                    feed,
                    "_collect_events",
                    return_value=(
                        {event["id"]: event},
                        defaultdict(set),
                        registry,
                        {"gamma": {"partial": False}},
                    ),
                )
            )
            scope.enter_context(patch.object(feed, "_cache_boards", return_value=[]))
            scope.enter_context(patch.object(feed.common, "_clock", return_value=lambda: NOW))
            fixtures, stats = feed.discover(NOW, source_cache={})
            assert (
                len(fixtures) == 1
                and stats["fixtures"] == 1
                and not stats["matched"]
                and not stats["modeled"]
            )
            return {
                "normalized_catalog": sets,
                "same_public_rows_without_official_schedule": digest([fixtures, stats]),
            }

    old, new = execution(original), execution(candidate)
    assert old == new
    return new


def test_ordinary_basketball_scan_parity(native, tmp_path, monkeypatch):
    reference = restore_reference(tmp_path / "public")
    monkeypatch.syspath_prepend(str(reference))
    import basketball_feed
    import basketball_forward
    import sports_runtime

    master, _ = native
    old = run(master, "registered_basketball_scan", sports_runtime, basketball_feed, basketball_forward, True)
    new = run(master, "project_basketball_scan", service, league_feed, forward, False)
    assert old == new
    catalog = catalog_comparison(basketball_feed, league_feed)
    result = {
        "catalog": catalog,
        "equality": new,
        "scope": "synthetic provider boundary, native business queues and unchanged portfolio",
        "fixture_source": "synthetic observation with fixed aware clock",
        "external_network_calls": 0,
        "separate_databases": 2,
        "receipt_observed_utc": datetime.now(UTC).isoformat(),
    }
    if output := os.environ.get("BASKETBALL_SCAN_RECEIPT"):
        Path(output).write_text(json.dumps(result, sort_keys=True, indent=2, default=str) + "\n")
