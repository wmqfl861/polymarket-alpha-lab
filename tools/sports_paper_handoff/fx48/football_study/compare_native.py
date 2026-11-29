"""Run the two registered football-study paths against disposable private PostgreSQL databases."""

from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch
import ast
import io
import json
import sys

from argparse import ArgumentParser
from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx48.football_study.verify_source import verify

# This file is a standalone evidence command. Isolate the published legacy modules from ordinary imports.
parser = ArgumentParser(description=__doc__)
parser.add_argument("--pg-bin", required=True, type=Path)
args = parser.parse_args()
REPO = Path(__file__).resolve().parents[4]
BINS = args.pg_bin.resolve()
scratch = TemporaryDirectory(prefix="football-study-comparison-")
REFERENCE = restore_reference(Path(scratch.name) / "reference")
provenance = verify(REFERENCE)
sys.path.insert(0, str(REFERENCE))
from psycopg import sql
from psycopg.types.json import Jsonb
from tests.test_sports_paper_runtime_adoption import isolated_cluster, seed_definition
from tools.sports_paper_handoff.fx50 import adoption
from polymarket_alpha_lab.papersim.football_study import __main__ as new_cli, service, research, domestic

# The original orchestration needs only these two symbols from its mixed daily operation module.
daily_source = (REFERENCE / "football_daily.py").read_text()
tree = ast.parse(daily_source)
selected = [
    n
    for n in tree.body
    if getattr(n, "name", None) == "stage_windows"
    or isinstance(n, ast.Assign)
    and isinstance(n.targets[0], ast.Name)
    and n.targets[0].id == "SCAN_HOURS"
]
assert len(selected) == 2
original_daily = ModuleType("football_daily")
original_daily.timedelta = timedelta
exec(
    compile(ast.Module(body=selected, type_ignores=[]), "football_daily-selected", "exec"),
    original_daily.__dict__,
)
sys.modules["football_daily"] = original_daily
import football_learning as prior
import football_research as original_research
import football_domestic_study as original_domestic

NOW = datetime(2026, 11, 29, 11, 0, tzinfo=UTC)
DAY = NOW.date()
KICK = NOW + timedelta(days=1)
START = NOW - timedelta(minutes=20)
END = NOW - timedelta(minutes=10)
TABLES = ("football_learning_study", "football_domestic_study", "fixture", "source_cache", "job")


def digest(data):
    return sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()
    ).hexdigest()


def native_originals():
    assert research._ARCHIVE_HASHES == original_research._ARCHIVE_HASHES
    for path, h in research._ARCHIVE_HASHES.items():
        original = original_research._verified_file(path)
        assert original == research._verified_file(path) and sha256(original).hexdigest() == h
    actual = original_research._archive()
    model = actual.models["bra"]
    candidate_model = research._archive().models["bra"]
    assert model.version == candidate_model.version and model.spec == candidate_model.spec
    # The final result is never generated here. These are published freeze artifacts, adopted as fixture inputs.
    report = {
        "retained_summary_sha256": research._ARCHIVE_HASHES["metrics.json"],
        "baseline_version": original_research.BASELINE_VERSION,
    }
    domestic_report = {
        "study_protocol_sha256": original_domestic.PROTOCOL_SHA256,
        "report_version": original_domestic.REPORT_VERSION,
    }
    assert domestic_report == {
        "study_protocol_sha256": domestic.PROTOCOL_SHA256,
        "report_version": domestic.REPORT_VERSION,
    }
    g = actual.matches["bra"][-1]
    assert g.home != g.away
    this_season = research._season("bra", KICK.date())
    fixture = {
        "id": "synthetic-football-research-fixture",
        "league": "bra",
        "state": "scheduled",
        "home": g.home,
        "away": g.away,
        "kickoff": KICK.isoformat(),
    }
    match = ["34000000", KICK.isoformat(), "34000001", "34000002", g.home, g.away]
    calendar = {
        "calendar_at": NOW.isoformat(),
        "matches": [match],
        "results": [],
        "sha256": digest(match),
        "source": "retained-fixture",
    }
    registered_at = datetime(2026, 11, 24, 12, 0, tzinfo=UTC).isoformat()
    registry = {model.version: {"registered_at": registered_at, "spec": model.spec}}
    cache = {
        "research": {"version": 1, "seasons": {"bra:" + this_season: calendar}, "model_registry": registry},
        "unrelated-sentinel": {"preserved": True},
    }
    assert original_research._registered_model("bra", model.version, registry[model.version], NOW)
    return fixture, cache, report, domestic_report


def snapshot(conn):
    out = {}
    for name in TABLES:
        query = sql.SQL("SELECT to_jsonb(r) AS value FROM {} r ORDER BY to_jsonb(r)::text").format(
            sql.Identifier(name)
        )
        out[name] = [r["value"] for r in conn.execute(query)]
    return out


def run_target(connect, name, case, seeds):
    fixture, cache, report, domestic_report = seeds
    with connect() as root:
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with connect(name) as conn:
        conn.execute(seed_definition(adoption.load_catalog()[0][1]))
        conn.execute("SET search_path TO football_notify, pg_catalog")
        conn.execute(
            "INSERT INTO football_learning_study VALUES (%s,%s,%s,%s)", (DAY, START, END, Jsonb(report))
        )
        conn.execute(
            "INSERT INTO football_domestic_study VALUES (%s,%s,%s)", (DAY, END, Jsonb(domestic_report))
        )
        conn.execute("INSERT INTO source_cache VALUES (%s,%s)", ("research/1", Jsonb(cache)))
        conn.execute(
            "INSERT INTO fixture (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen) VALUES (%s,1,%s,%s,%s,false,false,%s,%s)",
            (fixture["id"], KICK, "scheduled", Jsonb(fixture), START, END),
        )

    @contextmanager
    def db(*, read_only=False):
        with connect(name) as conn:
            conn.execute("SET search_path TO football_notify, pg_catalog")
            if read_only:
                conn.execute("SET default_transaction_read_only=on")
            yield conn

    calls = {"optimizer": 0, "domestic_generation": 0, "network": 0}

    class OutsideProfile(Exception):
        pass

    def trap(which):
        def stop(*a, **kw):
            calls[which] += 1
            raise OutsideProfile(which)

        return stop

    def observed():
        with db(read_only=True) as c:
            return snapshot(c)

    lib, gen, flow = (
        (original_research, original_domestic, prior)
        if case == "published"
        else (research, domestic, service)
    )
    with ExitStack() as ctx:
        ctx.enter_context(patch.object(flow.store, "db_now", lambda c: NOW))
        ctx.enter_context(patch.object(lib, "_clock", lambda t: lambda: t))
        ctx.enter_context(patch.object(lib, "_calendar", trap("network")))
        ctx.enter_context(patch.object(lib, "optimize", trap("optimizer")))
        ctx.enter_context(patch.object(gen, "run_daily", trap("domestic_generation")))
        if case == "published":
            ctx.enter_context(patch.object(prior.store, "connect", db))
            ctx.enter_context(patch.object(sys, "argv", ["football_learning", "study"]))
        else:
            ctx.enter_context(patch.object(new_cli, "connect_sports_paper_peer", db))

        def invoke():
            buf = io.StringIO()
            with redirect_stdout(buf):
                if case == "published":
                    prior.main()
                else:
                    new_cli.main([])
            return buf.getvalue()

        pre = observed()
        if case == "candidate":
            buf = io.StringIO()
            with redirect_stdout(buf):
                new_cli.main(["--check-database"])
            assert json.loads(buf.getvalue())["read_only"]
            assert pre == observed()
        with db() as first:
            assert first.execute(
                "SELECT pg_try_advisory_lock(%s,12) AS owned", (flow.store.LOCK_NAMESPACE,)
            ).fetchone()["owned"]
            assert json.loads(invoke()) == {"state": "another_model_update_running"}
        assert observed() == pre
        outputs = []
        states = []
        for i in range(2):
            outputs.append(invoke())
            states.append(observed())
        assert outputs[0] == outputs[1]
        assert json.loads(outputs[0]) == {
            "state": "complete",
            "scope_fixtures": 1,
            "fixtures": 1,
            "study": "already_recorded",
            "domestic_study": "already_recorded",
        }
        assert states[0] == states[1]
        after = states[-1]
        assert (
            pre["football_learning_study"] == after["football_learning_study"]
            and pre["football_domestic_study"] == after["football_domestic_study"]
        )
        assert {x["stage"] for x in after["job"]} == {"t90", "t30"} and len(after["job"]) == 2
        assert after["fixture"][0]["watch"] and not pre["fixture"][0]["watch"]
        assert after["fixture"][0]["info"]["research"]["observed_at"]
        assert calls == {"optimizer": 0, "domestic_generation": 0, "network": 0}
        # Temporarily change only the disposable fixture and observe
        # which forbidden path would have been requested. No fitting or domestic report generation runs.
        probes = {}
        for variant in ("missing_registry", "missing_main_report", "missing_domestic_report"):
            with db() as c:
                if variant == "missing_registry":
                    c.execute(
                        "UPDATE source_cache SET payload = payload #- '{research,model_registry}' WHERE cache_key='research/1'"
                    )
                elif variant == "missing_main_report":
                    c.execute("DELETE FROM football_learning_study")
                else:
                    c.execute("DELETE FROM football_domestic_study")
            if variant == "missing_domestic_report":
                expected = "domestic_generation"
            else:
                expected = "optimizer"
            try:
                invoke()
            except OutsideProfile as exc:
                assert case == "published" and exc.args == (expected,)
            except SystemExit as exc:
                assert case == "candidate" and str(exc) == "football_study_failed_OutsideProfile"
            else:
                raise AssertionError("expected study regeneration boundary")
            probes[variant] = expected
            with db() as c:
                if variant == "missing_registry":
                    c.execute(
                        "UPDATE source_cache SET payload=%s WHERE cache_key='research/1'", (Jsonb(cache),)
                    )
                elif variant == "missing_main_report":
                    c.execute(
                        "INSERT INTO football_learning_study VALUES (%s,%s,%s,%s)",
                        (DAY, START, END, Jsonb(report)),
                    )
                else:
                    c.execute(
                        "INSERT INTO football_domestic_study VALUES (%s,%s,%s)",
                        (DAY, END, Jsonb(domestic_report)),
                    )
        assert calls == {"optimizer": 2, "domestic_generation": 1, "network": 0}
        return {
            "ordinary_json": json.loads(outputs[0]),
            "ordinary_stdout_sha256": sha256(outputs[0].encode()).hexdigest(),
            "states_after_each_run": [digest(a) for a in states],
            "rows_by_table": {n: len(v) for n, v in after.items()},
            "canonical_rows_sha256_by_table": {n: digest(v) for n, v in after.items()},
            "ordinary_optimization_calls": 0,
            "ordinary_domestic_generation_calls": 0,
            "external_network_calls": calls["network"],
            "guarded_missing_input_boundaries": probes,
            "advisory_lock_conflict_preserved": True,
        }


if __name__ == "__main__":
    began = datetime.now(UTC)
    seeds = native_originals()
    with isolated_cluster(BINS) as conn:
        with conn() as q:
            v = q.execute(
                "SELECT current_setting('server_version_num') AS version, current_setting('listen_addresses') AS listens"
            ).fetchone()
            assert v["listens"] == "" and int(v["version"]) // 10000 == 18
        sides = {
            case: run_target(conn, "football_study_trial_" + case, case, seeds)
            for case in ("published", "candidate")
        }
    assert sides["published"] == sides["candidate"]
    now = datetime.now(UTC)
    result = {
        "started_utc": began.isoformat(),
        "finished_utc": now.isoformat(),
        "exit_code": 0,
        "python": sys.version.split()[0],
        "postgres_version_num": v["version"],
        "scope": "ordinary already-recorded branch on local private databases",
        "full_native_runs_per_side": 2,
        "database_scopes": 2,
        "no_production_database_access": True,
        "registered_archival_source_sha256": research._ARCHIVE_HASHES,
        "domestic_protocol_sha256": domestic.PROTOCOL_SHA256,
        "study_date": DAY.isoformat(),
        "main_and_domestic_business_rows": "synthetic retained reports with published artifact digests, synthetic calendar for two real archived teams; the old and candidate use the same raw registered archive",
        "equality": sides["candidate"],
        "old_dispatch_selected_sibling": "football_daily.SCAN_HOURS and stage_windows extracted unchanged from the registered original; unrelated module-level imports are not executed",
        "read_only_preflight_verified": True,
        "real_optimizer_executions": 0,
        "private_server_stopped": True,
    }
    result["declarations_verified"] = provenance
    scratch.cleanup()
    print(json.dumps(result, indent=2, ensure_ascii=False))
