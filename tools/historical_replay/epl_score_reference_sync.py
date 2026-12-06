"""Publish prospective zero-stake EPL score references from already archived public sources."""

from collections import Counter
from datetime import timedelta
import subprocess
import sys

from polymarket_alpha_lab.papersim import epl_score_reference as reference
from polymarket_alpha_lab.papersim.football_scan.prediction_report import football_predictions
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tools.historical_replay import epl_score_reference_inputs as sources, epl_scores
from tools.historical_replay.epl_score_reference_dec05 import pair
from tools.historical_replay.football_opponent_ratings import league_ratings
from tools.historical_replay.shared_history_reader import HistoryReader


def _db_now(connection):
    return reference.utc(connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"])


def _missing(reason, **evidence):
    return {"status": "unavailable", "reason": reason, "probabilities": {}, "baseline": {}, **evidence}


def _flat(home, away):
    result = epl_scores.probabilities(home, away)
    return dict(zip(("home", "draw", "away", "over_2_5", "under_2_5"),
                    [*result["winner"], *result["over_2_5"]], strict=True))


def _assessment(fixture, data):
    pairs, fixtures, _, proof = data
    clubs = pair(fixture["home"], fixture["away"])
    match = fixtures.get(pairs.get(clubs))
    if not match:
        return _missing("fixture_identity_unverified"), None
    if match["kickoff"] != reference.utc(fixture["kickoff"]) or match["issues"] or match["finished"]:
        return _missing("source_fixture_changed_or_finished", match_id=match["id"], issues=sorted(match["issues"])), None
    gaps = [r for r in proof["unresolved"] if set(clubs).intersection((r["home"], r["away"]))]
    evidence = {"match_id": match["id"], "training_sha256": proof["training_sha256"],
                "training_by_season": proof["training_by_season"], "last_training_kickoff": proof["last_training_kickoff"]}
    if gaps:
        return _missing("team_history_unverified", missing=gaps, **evidence), None
    return evidence, clubs


def _immutable(connection, key, document):
    connection.execute("""INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
                          ON CONFLICT(cache_key) DO NOTHING""", (key, jsonb(document)))
    retained = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()
    if not retained or retained["payload"] != document:
        raise ValueError("conflicting_immutable_epl_research_record")


def _store(connection, fixture, cutoff, prepared, proof, calculation=None):
    calculated = _db_now(connection)
    prior = reference.read_forecast(connection, fixture, calculated)
    if prior and reference.utc(prior["as_of"]) > cutoff:
        return "newer_already_published"
    effective = reference.digest({"fixture": fixture, "assessment": prepared})
    if prior and prior["effective_sha256"] == effective:
        return "reused"
    assessment = prepared
    if calculation and calculated > reference.utc(fixture["kickoff"]) - reference.LEAD:
        reason = prior.get("reason") if prior else None
        if reason not in ("inputs_changed_inside_final_hour", "first_calculation_window_closed", "calculation_missed_registered_lead"):
            reason = ("inputs_changed_inside_final_hour" if prior and prior.get("training_sha256")
                      else "first_calculation_window_closed")
        prepared = _missing(reason, **assessment)
        calculation = None
        effective = reference.digest({"fixture": fixture, "assessment": prepared})
        if prior and prior["effective_sha256"] == effective:
            return "reused"
    if calculation:
        clubs, fit = calculation
        h, a, attack, defence, count = fit()
        if count != sum(proof["training_by_season"].values()):
            raise ValueError("score_model_used_wrong_training_prefix")
        home, away = clubs
        prepared = {**prepared, "status": "score_only_research", "probabilities": _flat(
            h * attack.get(home, 1.0) * defence.get(away, 1.0), a * attack.get(away, 1.0) * defence.get(home, 1.0)),
            "baseline": _flat(h, a)}
        calculated = _db_now(connection)
    if proof:
        proof_sha = reference.digest(proof)
        _immutable(connection, reference.PREFIX + "inputs/" + proof_sha, proof)
    else:
        proof_sha = None
    published = _db_now(connection)
    if calculation and published > reference.utc(fixture["kickoff"]) - reference.LEAD:
        prepared = _missing("calculation_missed_registered_lead", **assessment)
        effective = reference.digest({"fixture": fixture, "assessment": prepared})
    document = {"fixture": fixture, "model_version": reference.MODEL, "registration": reference.REGISTRATION,
                "registered_at": reference.REGISTERED_AT.isoformat(), "as_of": cutoff.isoformat(),
                "calculated_at": calculated.isoformat(), "published_at": published.isoformat(),
                "eligible_for_recommendation": False, "amount_cny": 0, "effective_sha256": effective,
                "source_sha256": proof_sha, **prepared}
    digest = reference.digest(document)
    _immutable(connection, reference.key_prefix(fixture) + reference.clock_key(published) + "/" + digest,
               {**document, "sha256": digest})
    return prepared["status"]


def synchronize(connection, now, *, reader_factory=HistoryReader, current_model_reader=None):
    """Use the existing football connection and leave the scheduler's transaction ownership intact."""
    cutoff = reference.utc(now)
    if cutoff < reference.REGISTERED_AT:
        return {"state": "before_registration"}
    if cutoff > _db_now(connection):
        raise ValueError("score_research_cutoff_is_in_the_future")
    with connection.transaction():
        locked = connection.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS held",
                                    (reference.PREFIX,)).fetchone()["held"]
        if not locked:
            return {"state": "already_running"}
        rows = connection.execute("""
            SELECT id, revision, kickoff, info, last_seen, fixture_state FROM football_notify.fixture
             WHERE fixture_state='scheduled' AND first_seen<=%s AND last_seen<=%s AND kickoff>%s AND kickoff<=%s
               AND coalesce(info->>'sport','football')='football' AND info->>'league'='epl' ORDER BY id
        """, (cutoff, cutoff, cutoff, cutoff + timedelta(hours=24))).fetchall()
        if not rows:
            return {"state": "no_scheduled_fixtures"}
        missing, decisions = [], {}
        for row in rows:
            binding = reference.identity(row)
            if binding is None:
                decisions[row["id"]] = None
                continue
            try:
                attached = football_predictions({**row["info"], "kickoff": row["kickoff"].isoformat()}, as_of=cutoff)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                attached = {}
            secondary = (current_model_reader(connection, binding, cutoff)
                         if current_model_reader and not attached.get("probabilities") else None)
            if attached.get("probabilities") or (secondary or {}).get("probabilities"):
                decisions[row["id"]] = (_missing("current_xg_model_available"), None)
            else:
                missing.append(binding)
        proof = None
        if missing:
            try:
                data = sources.load(reader_factory(), missing, cutoff)
                proof = data[3]
                ratings = None

                def fit():
                    nonlocal ratings
                    if ratings is None:
                        ratings = league_ratings(data[2], cutoff)
                    return ratings

                for fixture in missing:
                    assessment, clubs = _assessment(fixture, data)
                    decisions[fixture["id"]] = assessment, (clubs, fit) if clubs else None
            except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
                reason = "score_source_unverified"
                for fixture in missing:
                    decisions[fixture["id"]] = _missing(reason, error_type=type(error).__name__), None
        counts = Counter()
        missing_ids = {f["id"] for f in missing}
        for row in rows:
            if decisions[row["id"]] is None:
                counts["fixture_identity_unverified"] += 1
                continue
            current = connection.execute("""SELECT id,revision,kickoff,info,last_seen,fixture_state
                FROM football_notify.fixture WHERE id=%s FOR SHARE""", (row["id"],)).fetchone()
            if (not current or current["fixture_state"] != "scheduled" or current["info"] != row["info"]
                    or current["last_seen"] > cutoff or reference.identity(current) != reference.identity(row)):
                counts["fixture_changed"] += 1
                continue
            prepared, calculate = decisions[row["id"]]
            counts[_store(connection, reference.identity(row), cutoff, prepared,
                          proof if row["id"] in missing_ids else None, calculate)] += 1
        return {"state": "evaluated", "as_of": cutoff.isoformat(), "fixtures": len(rows), "decisions": dict(counts)}


def main(argv=None):
    """Run from the existing calendar job's independent, deadline-limited child process."""
    from contextlib import closing
    import json
    from tools.historical_replay.calendar_service_post import _football_store, _pinned

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        return 2
    _pinned(args[0])
    with closing(_football_store()()) as connection:
        result = synchronize(connection, _db_now(connection))
    print(json.dumps({"epl_score_reference": result}, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
