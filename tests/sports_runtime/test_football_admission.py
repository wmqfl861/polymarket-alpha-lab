"""Original exact-scope admission regressions on the project policy and a private PostgreSQL template."""

from datetime import UTC, datetime, timedelta
from dataclasses import replace
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import uuid4

import pytest

from polymarket_alpha_lab.papersim import cli, evaluation, report, store_psycopg
from polymarket_alpha_lab.papersim.football_admission import calendar as model, policy as admission
from polymarket_alpha_lab.papersim.football_evidence import collect as forward, public_data as feed
from polymarket_alpha_lab.papersim.football_scan.database import save_source_cache
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb as Jsonb


START = datetime(2026, 11, 22, 12, tzinfo=UTC)
MODEL = admission.MODEL_VERSION_SOCCER
SEASON = 2026
PROJECT = Path(__file__).resolve().parents[2]


@pytest.fixture
def connection(connect, tmp_path, monkeypatch):
    monkeypatch.setenv("PAPERSIM_MANAGED_REPO_ROOT", str(tmp_path))
    with connect() as conn:
        yield conn


def _calendar(connection, league, *, missing_member=False):
    comp = model.COMPETITIONS[league]
    n_matches = comp.matches_per_season // comp.rounds
    fixtures = {}
    for number, days in ((16, 3), (17, 10)):
        for index in range(n_matches):
            if missing_member and number == 17 and index == 0:
                continue
            kickoff = START + timedelta(days=days, minutes=index)
            fixtures[str(number * 100 + index + 1)] = {
                "kickoff": feed.utc_iso(kickoff), "round": number, "state": "scheduled",
                "home_id": str(2 * index + 1), "away_id": str(2 * index + 2),
            }
    cache = {"version": 1, "seasons": {f"{league}:{SEASON}": {
        "calendar": fixtures, "calendar_at": feed.utc_iso(START), "calendar_sha256": "a" * 64,
        "source": model._calendar_url(comp, SEASON),
    }}}
    save_source_cache(connection, cache)
    return cache["seasons"][f"{league}:{SEASON}"], fixtures


def _observation(connection, league, cache, fixture_id, item, *, remove_side=None,
                 shift_revision=False, change_clock=False, corrupt_result=False, stale_book=False,
                 board=(0.49, 0.25, 0.26), version=MODEL):
    kickoff = feed.stamp(item["kickoff"])
    team_ids = [item["home_id"], item["away_id"]]
    ready_at = kickoff - timedelta(minutes=26)
    model_at = ready_at - timedelta(minutes=2)
    key = f"{league}-{fixture_id}"
    ids = {"fixture_id": fixture_id, "fotmob_home_id": team_ids[0], "fotmob_away_id": team_ids[1]}
    connection.execute(
        """INSERT INTO football_notify.fixture
           (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
           VALUES (%s,%s,%s,'started',%s,false,false,%s,%s)""",
        (key, 2 if shift_revision else 1, kickoff + timedelta(minutes=int(change_clock)),
         Jsonb(ids), START, kickoff),
    )
    for index, side in enumerate(admission.OUTCOME_ORDER):
        if side == remove_side:
            continue
        market_id = f"{fixture_id}0{index}"
        token_id = f"{market_id}5"
        condition_id = "0x" + format(int(market_id), "064x")
        p = [0.50, 0.25, 0.25][index]
        price = board[index]
        market_url = forward._market_url(market_id)
        fixture_url = model.details_url(fixture_id)
        contract = {
            "fixture_key": key, "fixture_revision": 1, "market_id": market_id, "outcome": "Yes",
            "league": league, "fixture_id": fixture_id, "team_ids": team_ids,
            "provider_league_id": str(model.COMPETITIONS[league].fotmob_id),
            "market_kind": "match_winner", "side": side, "line": None, "team_side": None,
            "matchweek": item["round"], "condition_id": condition_id, "token_id": token_id,
            "rule": forward.RULE, "source_url": market_url, "evidence": {},
            "kickoff": kickoff,
        }
        forward._insert(connection, "football_forward_contract", contract)
        evidence = {
            "rule": forward.RULE, "condition_id": condition_id, "token_id": token_id,
            "fixture_id": fixture_id, "model_digest": feed.document_digest((fixture_id, model_at.isoformat())),
            "variants": [p + i * .001 for i in (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5)],
            "direct_contract_verified": True, "fixture_source_url": fixture_url,
            "model_source_url": cache["source"], "market_observed_at": feed.utc_iso(ready_at),
            "fixture_observed_at": feed.utc_iso(ready_at),
        }
        fields = (*forward.CONTRACT_KEY, "kickoff", "league", "market_kind", "side", "line", "team_side", "matchweek")
        forward._insert(connection, "football_forward_observation", {field: contract[field] for field in fields} | {
            "model_version": version, "cohort": "shadow", "decision": "rejected",
            "reason_codes": ["shadow_policy"], "executable": True, "counterfactual_pass": False,
            "observed_at": ready_at, "model_observed_at": model_at,
            "book_observed_at": ready_at - timedelta(minutes=6 if stale_book else 1),
            "model_probability": p, "market_price": price, "market_price_basis": "clob_midpoint",
            "bid_price": price - .01, "ask_price": price + .01, "entry_price": price + .01,
            "evidence": evidence,
        })
        forward._insert(connection, "football_forward_result", {
            **{field: contract[field] for field in forward.CONTRACT_KEY},
            "model_version": version, "kickoff": kickoff, "observed_at": kickoff + timedelta(hours=2),
            "state": "resolved", "won": side == "home", "home_goals": 1, "away_goals": 0,
            "source_url": fixture_url, "evidence": {
                "source_status": "FT", "rule": forward.RULE, "fixture_id": fixture_id,
                "team_ids": team_ids[::-1] if corrupt_result else team_ids,
                "condition_id": condition_id, "token_id": token_id,
            },
        })


def _evaluate_at(connection, monkeypatch, instant):
    monkeypatch.setattr(admission.store, "db_now", lambda _: instant)
    return admission.evaluate(connection)


def _scope(league):
    return league, "match_winner", None, None, MODEL


def test_exact_formal_pause_survives_missing_assessment_and_overrides_domestic_default(connection, monkeypatch):
    scope = admission.scope_key("epl", "total", "2.5", None, MODEL)
    other = admission.scope_key("epl", "total", "3.5", None, MODEL)
    assert {scope, other} <= admission.active_scopes(connection)
    verdict = {"status": evaluation.VERDICT_NOT_ASSESSABLE, "paused": True}
    def assessed(_, monitored, __):
        assert scope in monitored
        return {scope: verdict}, ""
    monkeypatch.setattr(admission, "_formal_promotions", assessed)
    first = admission.evaluate(connection)
    assert any(d["scope"] == admission._scope_document(scope) and d["reasons"] == ["managed_queue_paused"]
               for d in first["decisions"])
    monkeypatch.setattr(admission, "_formal_promotions", lambda *_: ({}, "unavailable"))
    admission.evaluate(connection)
    assert scope not in admission.active_scopes(connection) and other in admission.active_scopes(connection)
    verdict["paused"] = False
    monkeypatch.setattr(admission, "_formal_promotions", assessed)
    admission.evaluate(connection)
    assert {scope, other} <= admission.active_scopes(connection)


def _decision(document, league):
    return next(item for item in document["decisions"]
                if admission._decode_scope(item["scope"]) == _scope(league))


@pytest.mark.parametrize(("league", "n_gate_e", "n_holdout"), [("elc", 12, 24), ("ere", 8, 18)])
def test_valid_prospective_evidence_opens_exact_scope(connection, monkeypatch, league, n_gate_e, n_holdout):
    cache, calendar = _calendar(connection, league)
    initial = _evaluate_at(connection, monkeypatch, START)
    assert initial["studies"] == 1
    assert _scope(league) not in admission.active_scopes(connection)
    assert (league, "total", Decimal("2.5"), None, MODEL) in admission.active_scopes(connection)
    assert (league, "total", Decimal("2.5"), None, "alternate-model") not in admission.active_scopes(connection)
    assert ("epl", "spread", None, None, MODEL) not in admission.active_scopes(connection)
    for fixture_id, item in calendar.items():
        _observation(connection, league, cache, fixture_id, item, shift_revision=True)
    result = _evaluate_at(connection, monkeypatch, START + timedelta(days=11))
    decision = _decision(result, league)
    assert result["newly_admitted"] == [decision["scope"]]
    assert decision["status"] == "market_admitted"
    assert decision["study"]["gate_e_evidence"]["n_events"] == str(n_gate_e)
    assert decision["study"]["complete_matchweeks"] == 2
    assert decision["study"]["holdout_fixtures"] == n_holdout
    assert decision["formal_promotion"]["status"] == "not_assessable"
    assert _scope(league) in admission.active_scopes(connection)
    other = "ere" if league == "elc" else "elc"
    assert _scope(other) not in admission.active_scopes(connection)
    count = connection.execute("SELECT count(*) FROM football_admission_history").fetchone()["count"]
    repeat = _evaluate_at(connection, monkeypatch, START + timedelta(days=12))
    assert repeat["newly_admitted"] == []
    assert connection.execute("SELECT count(*) FROM football_admission_history").fetchone()["count"] == count


@pytest.mark.parametrize(("alteration", "reason"), [
    ({"remove_side": "draw"}, "wp_p3_gate_e_incomplete"),
    ({"change_clock": True}, "wp_p4_complete_matchweeks_missing"),
    ({"corrupt_result": True}, "wp_p4_complete_matchweeks_missing"),
    ({"stale_book": True}, "wp_p3_gate_e_incomplete"),
    ({"version": "alternate"}, "wp_p4_complete_matchweeks_missing"),
    ({"board": (0.38, 0.23, 0.39)}, "wp_p3_gate_e_failed"),
])
def test_incomplete_failed_or_mismatched_proof_stays_shadow(connection, monkeypatch, alteration, reason):
    cache, calendar = _calendar(connection, "ere")
    _evaluate_at(connection, monkeypatch, START)
    for index, (fixture_id, item) in enumerate(calendar.items()):
        _observation(connection, "ere", cache, fixture_id, item, **(alteration if index == 0 else {}))
    result = _evaluate_at(connection, monkeypatch, START + timedelta(days=12))
    assert reason in _decision(result, "ere")["reasons"]
    assert _scope("ere") not in admission.active_scopes(connection)


def test_deviation_over_six_points_fails_without_favorite_flip(connection, monkeypatch):
    cache, calendar = _calendar(connection, "ere")
    _evaluate_at(connection, monkeypatch, START)
    for fixture_id, item in calendar.items():
        _observation(connection, "ere", cache, fixture_id, item, board=(0.60, 0.20, 0.20))
    decision = _decision(_evaluate_at(connection, monkeypatch, START + timedelta(days=11)), "ere")
    assert decision["study"]["gate_e_evidence"]["flips"] == "0"
    assert decision["reasons"] == ["wp_p3_gate_e_failed"]


def test_partial_calendar_does_not_predeclare_post_hoc_study(connection, monkeypatch):
    cache, calendar = _calendar(connection, "ere", missing_member=True)
    assert _evaluate_at(connection, monkeypatch, START)["studies"] == 0
    for fixture_id, item in calendar.items():
        _observation(connection, "ere", cache, fixture_id, item)
    assert _evaluate_at(connection, monkeypatch, START + timedelta(days=12))["studies"] == 0
    assert _scope("ere") not in admission.active_scopes(connection)


def _managed_brazil_fixture(notification, native, index, version):
    kickoff = START + timedelta(hours=4 * index, minutes=30)
    when = kickoff - timedelta(minutes=30)
    result_at = kickoff + timedelta(hours=2)
    condition_id = f"0x{index+1:064x}"
    market_id = str(90001 + index)
    selected = index < evaluation.PROMOTION_MIN_ENTRIES
    won = index % 5 != 0
    forward._insert(notification, "football_forward_contract", {
        "fixture_key": f"bra-fixture-{index}", "fixture_revision": 1, "market_id": market_id, "outcome": "Over",
        "kickoff": kickoff, "league": "bra", "fixture_id": market_id, "team_ids": ["101", "102"],
        "provider_league_id": "268", "market_kind": "total", "side": "over", "line": 3.5,
        "condition_id": condition_id, "token_id": market_id, "rule": forward.RULE,
        "source_url": forward._market_url(market_id), "evidence": {"direct_contract_verified": True},
    })
    scan_id = native.execute(
        """INSERT INTO papersim.scan_runs
           (scan_key,scan_payload_sha256,team,started_at,finished_at,code_commit,schema_version,gate_version,operator,params)
           VALUES (%s,%s,'football',%s,%s,%s,1,%s,'automated','{}') RETURNING scan_id""",
        (str(index), "a" * 64, when, when, "a" * 40, admission.GATE_VERSION),
    ).fetchone()[0]
    candidate_id = native.execute(
        """INSERT INTO papersim.candidates
           (scan_id,candidate_key,condition_id,market_id,side,market_kind,market_type,team,model_name,model_version,
            input_payload,order_book,book_fetched_at,conclusion,gate_report,evaluated_at,event_key,event_start_at)
           VALUES (%s,%s,%s,%s,'YES','other','soccer-total','football','football-score',%s,'{}',%s,%s,%s,'{}',%s,%s,%s)
           RETURNING candidate_id""",
        (scan_id, market_id, condition_id, market_id, version,
         Jsonb({"asks": [{"price": ".50", "size": "1000"}]}) if selected else None, when if selected else None,
         "ACCEPTED" if selected else "REJECTED", when, str(index), kickoff),
    ).fetchone()[0]
    for role, offset, last in (("DECISION", 30, None), ("CLOSE", 1, Decimal("0.58"))):
        native.execute(
            """INSERT INTO papersim.candidate_price_evidence
               (evidence_key,candidate_id,evidence_role,observed_at,model_probability,market_ref_kind,
                market_ref,side,mid,last,source_kind)
               VALUES (%s,%s,%s,%s,0.75,'condition_id',%s,'YES',0.50,%s,'public_clob')""",
            (f"{index}-{role}", candidate_id, role, kickoff - timedelta(minutes=offset), condition_id, last),
        )
    outcome_id = native.execute(
        """INSERT INTO papersim.market_outcomes
           (evidence_key,condition_id,market_id,outcome,confirmed_at,observed_at,source_kind)
           VALUES (%s,%s,%s,%s,%s,%s,'gamma_close') RETURNING outcome_id""",
        (f"result-{index}", condition_id, market_id, "YES" if won else "NO", result_at, result_at),
    ).fetchone()[0]
    if selected:
        entry_id = native.execute(
            """INSERT INTO papersim.entries
               (candidate_id,stake,price,shares,fee_category,fee_rate,entry_fee,tier,entered_at)
               VALUES (%s,250.0,0.50,500,'sports',0.05,6.25,'standard',%s) RETURNING entry_id""",
            (candidate_id, when),
        ).fetchone()[0]
        gross = Decimal("250") if won else Decimal("-250")
        native.execute(
            """INSERT INTO papersim.settlements
               (entry_id,classification,win_loss,proceeds,pnl_gross,fee_total,pnl_net,source_outcome_id,
                confirmed_by,confirmed_at)
               VALUES (%s,'NATURAL',%s,%s,%s,6.25,%s,%s,'automated',%s)""",
            (entry_id, "win" if won else "loss", 500 if won else 0, gross, gross - Decimal("6.25"),
             outcome_id, result_at),
        )


def test_registered_brazil_scope_uses_native_a_to_f_and_exact_line(connection, native, monkeypatch, tmp_path):
    from polymarket_alpha_lab.papersim.football_admission import registry as research

    temporary_project = tmp_path / "managed_papersim"
    descriptor = temporary_project / ".local" / "postgres" / "instance.json"
    descriptor.parent.mkdir(parents=True)
    descriptor.touch()
    monkeypatch.setenv("PAPERSIM_MANAGED_REPO_ROOT", str(temporary_project))
    from psycopg import sql

    open_connection, _ = native
    database = "admission_" + uuid4().hex
    with open_connection() as admin:
        admin.execute("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pal_app') THEN CREATE ROLE pal_app; END IF; END $$")
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    reference = research._archive().models["bra"]
    candidate = replace(reference, holdout_start=(START - timedelta(days=2)).date(), inputs_sha256="b" * 64)
    version = candidate.version
    scope = ("bra", "total", Decimal("3.5"), None, version)
    report_at = START + timedelta(days=34)
    end = report_at + timedelta(minutes=4)
    with open_connection(database) as native:
        from psycopg.rows import tuple_row
        native.row_factory = tuple_row
        migrations = PROJECT / "database" / "papersim" / "migrations"
        for name in ("20261115000000_papersim_bootstrap.sql", "20261115000100_papersim_v2_core.sql",
                     "20261116000000_papersim_m2_operations.sql", "20261119173000_papersim_candidate_event_keys.sql"):
            native.execute((migrations / name).read_text())
        with native.transaction():
            for index in range(evaluation.PROMOTION_MIN_CANDIDATES):
                _managed_brazil_fixture(connection, native, index, version)
        source = spec_from_file_location("paper_original_f_fixture", PROJECT / "tests" / "test_papersim_evaluation_f.py")
        original = module_from_spec(source)
        source.loader.exec_module(original)
        candidates = cli._evaluation_candidates_from_store(native)
        managed = evaluation.evaluate_queues(candidates, f_evidence=original._green())
        assert all(check.verdict == evaluation.VERDICT_PASS for check in managed.queues[0].promotion)
        packet = report.assemble_report(report.ReportInputs(evaluation=managed, stage_evidence_times={"evaluate": report_at}))
        recorded = report_at + timedelta(minutes=1)
        store_psycopg.archive_report(native, packet, clock=lambda: recorded)

    def isolated_native(_project):
        session = open_connection(database)
        session.row_factory = tuple_row
        return session

    monkeypatch.setattr(store_psycopg, "connect_managed", isolated_native)
    _evaluate_at(connection, monkeypatch, end)
    assert scope not in admission.active_scopes(connection)

    registry = {version: {"registered_at": feed.utc_iso(START - timedelta(days=1)), "spec": candidate.spec}}
    connection.execute("INSERT INTO football_notify.source_cache (cache_key, payload) VALUES ('research/1', %s)",
                       (Jsonb({"research": {"version": research.SOURCE_VERSION, "model_registry": registry}}),))
    result = _evaluate_at(connection, monkeypatch, end)
    exact = next(decision for decision in result["decisions"] if admission._decode_scope(decision["scope"]) == scope)
    assert exact["status"] == "market_admitted", exact
    assert exact["formal_promotion"]["managed_report_sha256"] == packet.content_sha256
    assert exact["formal_promotion"]["scope_counts"]["entered"] == evaluation.PROMOTION_MIN_ENTRIES
    assert exact["formal_promotion"]["scope_counts"]["settled"] == evaluation.PROMOTION_MIN_ENTRIES
    assert scope in admission.active_scopes(connection)
    assert ("bra", "total", Decimal("2.5"), None, version) not in admission.active_scopes(connection)
    assert ("bra", "total", Decimal("3.5"), None, reference.version) not in admission.active_scopes(connection)
