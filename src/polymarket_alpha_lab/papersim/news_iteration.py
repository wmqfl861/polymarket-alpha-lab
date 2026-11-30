"""Scheduled, prospective iteration of the European football team-news research models."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from .euro_soccer_markets import capture_slot
from .euro_soccer_model import MODEL_VERSION
from .euro_soccer_store import document_bytes
from .news_iteration_codex import MODEL as CODEX_MODEL, OUTPUT_SCHEMA_VERSION, CodexReviewError, review_packet
from .news_iteration_nba import collect_nba_news_iteration
from .news_iteration_scoring import VERSION, build_europe_rows, evaluate
from .news_iteration_facts import ROOT as FACTS_ROOT, measure as measure_news_facts
from .news_iteration_sources import PREFIX, ClubFeedStore, club_evidence
from .store_psycopg import connect_managed


CANDIDATES = {"team_baseline": "baseline", "team_news": "context", "adaptive_mix": "bayesian_average"}
MAX_DAILY_RETRIES = 3
STOP_FOR_DAY = {"codex_auth_unavailable", "codex_rate_limited", "codex_provider_refused"}


def utc_now():
    return datetime.now(UTC)


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False).encode()).hexdigest()


@contextmanager
def worker_lock(conn):
    # Different lock from the minute-by-minute market collector. The session stays idle during inference.
    name = PREFIX + "worker"
    with conn.transaction():
        acquired = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (name,)).fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired and not conn.closed:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (name,))


def _decisions(store):
    return sorted((doc for _, doc in store.records(PREFIX + "reviews/") if doc["status"] == "selected"),
                  key=lambda doc: doc["available_at_utc"])


def record_live(store, report, decisions, started, clock):
    """Seal probabilities during the same open capture window; never recreate a live decision after kickoff."""
    prefix = PREFIX + "forecasts/"
    known = store.keys(prefix)
    for row in report["predictions"]:
        if row["status"] != "upcoming":
            continue
        key = prefix + row["prediction_key"]
        at = clock()
        cutoff = datetime.fromisoformat(row["decision_at_utc"])
        if (key in known or cutoff < started or datetime.fromisoformat(row["observed_at_utc"]) > at
                or capture_slot(datetime.fromisoformat(row["kickoff_utc"]), at) != "forward"):
            continue
        eligible = [d for d in decisions if datetime.fromisoformat(d["available_at_utc"]) < cutoff]
        decision = eligible[-1] if eligible else None
        choice = decision["review"]["candidate"] if decision else None
        selected = row["variant_probabilities"].get(CANDIDATES.get(choice))
        fallback = choice == "team_news" and selected is None
        store.save(key, {
            "kind": "prospective_forecast", "research_only": True, "amount_cny": 0, "version": VERSION,
            "prediction_key": row["prediction_key"], "fixture_id": row["fixture_id"], "league": row["league"],
            "sealed_at_utc": at.isoformat(), "source_decision_utc": row["decision_at_utc"],
            "source_sha256": row["observation_sha256"], "kickoff_utc": row["kickoff_utc"],
            "probabilities": row["variant_probabilities"], "market": row["market"],
            "news": row["news"], "weights_before": row["weights_before"],
            "previous_settled_pairs": row["prior_settled_pairs"], "candidate": choice,
            "decision_key": decision["key"] if decision else None,
            "selected_probability": row["baseline"] if fallback else selected,
            "context_fallback": fallback,
        })


def live_scores(store, predictions):
    """Compare methods on identical games with a later, still-valid result bound to the sealed input."""
    rows = {row["prediction_key"]: row for row in predictions}
    forecasts = store.records(PREFIX + "forecasts/")
    scores = []
    selected_scores = []
    adaptive_scores = []
    matched_market = []
    selected_market = []
    adaptive_market = []
    settled = 0
    conflicts = 0
    for _, saved in forecasts:
        row = rows.get(saved["prediction_key"])
        if not row or saved["source_sha256"] != row["observation_sha256"] or row["status"] == "conflicting_source_records":
            conflicts += 1
            continue
        result = row["result"]
        if result is None or datetime.fromisoformat(result["available_at_utc"]) <= datetime.fromisoformat(saved["sealed_at_utc"]):
            continue
        settled += 1
        label = result["label"]

        def losses(p):
            return sum((v - (k == label)) ** 2 for k, v in p.items()), -math.log(p[label])

        probabilities = {**saved["probabilities"], "codex_selected": saved["selected_probability"]}
        one = {k: losses(p) for k, p in probabilities.items() if p is not None}
        adaptive_scores.append({k: one[k] for k in ("baseline", "bayesian_average")})
        if "codex_selected" in one:
            selected_scores.append({k: one[k] for k in ("baseline", "codex_selected")})
        market = losses(saved["market"]) if saved["market"] and saved["market"][label] > 0 else None
        if market:
            adaptive_market.append({"bayesian_average": one["bayesian_average"], "market": market})
            if "codex_selected" in one:
                selected_market.append({"codex_selected": one["codex_selected"], "market": market})
        fixed = {name: one[name] for name in ("baseline", "context", "bayesian_average") if name in one}
        if len(fixed) != 3:
            continue
        scores.append(fixed)
        if market:
            matched_market.append({**fixed, "market": market})

    def summarize(cohort):
        return {"n": len(cohort), "scores": {name: {
            "brier": fmean(row[name][0] for row in cohort),
            "log_loss": fmean(row[name][1] for row in cohort),
        } for name in (cohort[0] if cohort else ())}}

    return {"sealed": len(forecasts), "settled": settled, "source_conflicts": conflicts,
            "selected_vs_baseline": summarize(selected_scores), "adaptive_vs_baseline": summarize(adaptive_scores),
            "selected_vs_market": summarize(selected_market), "adaptive_vs_market": summarize(adaptive_market),
            "paired": summarize(scores), "paired_with_market": summarize(matched_market)}


def make_packet(report, nba, feeds, live, *, available_at):
    stats = {"historical_replay": report["metrics"], "counts": report["counts"],
             "weights_after_settled": report["expert_weights"], "actual_prospective": live}
    evidence = [{"id": "euro-scores/" + digest(stats), "scope": "europe_one_x_two", **stats}]
    for row in sorted(report["predictions"], key=lambda p: p["decision_at_utc"], reverse=True)[:5]:
        evidence.append({"id": "euro-news/" + row["observation_sha256"], "scope": "europe_fixture",
                         "home": row["home"], "away": row["away"], "fixture_id": row["fixture_id"],
                         "decision_at_utc": row["decision_at_utc"], "lineup": row["news"],
                         "context_gap": row["context_gap"]})
    for source in feeds:
        evidence.extend(e for e in source["items"] if datetime.fromisoformat(e["version_received_utc"]) <= available_at)
    for entry in nba["evidence"]:
        evidence.append({"id": entry["source_id"], "scope": "nba_coverage_only", **entry})
    basis = {"europe": digest(stats), "news": sorted(e["id"] for e in evidence if e["id"].startswith(("club/", "euro-news/"))),
             "nba": [(e["source_id"], e["news_sha256"], e["status"], e["verified_roles"]) for e in nba["evidence"]],
             "nba_coverage": nba["coverage"], "nba_comparison": nba["model_comparison"],
             "feeds": [(s["source"], s["status"]) for s in feeds]}
    return {"model_version": VERSION, "score_cutoff_utc": report["as_of_utc"],
            "evidence_available_through_utc": available_at.isoformat(), "variants": CANDIDATES,
            "task": "Select one existing European football 1X2 candidate for subsequent observations. "
                    "Cite the euro-scores evidence ID. Club articles are background; NBA evidence concerns "
                    "basketball coverage only. No player coefficient can be inferred from these examples.",
            "evidence": evidence, "input_fingerprint": digest(basis),
            "nba_status": nba["status"], "nba_coverage": nba["coverage"], "nba_comparison": nba["model_comparison"],
            "club_sources": [{k: v for k, v in feed.items() if k != "items"} for feed in feeds]}


def review_candidates(packet):
    # Use short display references in inference. The stored packet and the final decision use the
    # original full evidence identifiers. The lookup is positional and contains only this frozen packet.
    evidence = []
    references = {}
    for index, fact in enumerate(packet["evidence"], start=1):
        label = f"E{index:02d}"
        references[label] = fact["id"]
        evidence.append({**fact, "id": label})
    presentation = {**packet, "evidence": evidence,
                    "task": packet["task"] + " E01 is the football score evidence. Cite the short E labels."}
    answer = review_packet(presentation)
    return {**answer, "evidence_ids": [references[label] for label in answer["evidence_ids"]]}


def _attempt_block(store, at):
    """Count every schema's attempts, including attempts made before the daily limit was added."""
    prefix = PREFIX + "attempts/" + at.date().isoformat() + "/"
    attempts = store.records(prefix)
    starts = store.keys(PREFIX + "call-starts/" + at.date().isoformat() + "/")
    day = at.date().isoformat()
    prior_choice = store.latest(PREFIX + "reviews/" + day)
    if (prior_choice and prior_choice["status"] == "selected") or store.latest(FACTS_ROOT + "success/" + day):
        return {"status": "codex_daily_success_limit"}
    yesterday = (at - timedelta(days=1)).date().isoformat()
    previous_success = store.latest(FACTS_ROOT + "success/" + yesterday)
    if previous_success and datetime.fromisoformat(previous_success["at_utc"]).astimezone(UTC).date() == at.date():
        return {"status": "codex_daily_success_limit"}
    previous_failures = store.records(PREFIX + "attempts/" + yesterday + "/")
    for _, receipt in previous_failures:
        if (receipt["status"] in STOP_FOR_DAY and receipt.get("at_utc")
                and datetime.fromisoformat(receipt["at_utc"]).astimezone(UTC).date() == at.date()):
            return receipt
    for _, receipt in attempts:
        if receipt["status"] in STOP_FOR_DAY:
            return receipt
    # Legacy rows have no pre-call reservation. Each later failure names its original start.
    consumed = len(starts) + sum(not receipt.get("start_key") for _, receipt in attempts)
    if consumed >= 1 + MAX_DAILY_RETRIES:
        return {"status": "codex_daily_retry_limit"}
    for key, receipt in attempts:
        if key.rsplit("/", 1)[-1] == at.strftime("%H"):
            return receipt
    if any(key.endswith("/" + at.strftime("%H")) for key in starts):
        return {"status": "codex_hour_already_attempted"}
    return None


def run_cycle(store, *, clock=utc_now, nba_reader=collect_nba_news_iteration, feeds_reader=club_evidence,
              analyst=None, facts_extractor=None):
    """The scheduled path archives subscriptions and seals the three fixed statistical tracks."""
    source_keys = sorted(key for key in store.keys(MODEL_VERSION + "/") if key.endswith(("/result", "/forward")))
    at = clock().astimezone(UTC)
    day = at.date().isoformat()
    registration = store.latest(PREFIX + "registration") or store.save(PREFIX + "registration", {
        "version": VERSION, "first_started_utc": at.isoformat(), "research_only": True, "amount_cny": 0})
    run = PREFIX + "cycles/" + day + "/" + digest(source_keys)
    if analyst is None:
        run += "/fixed-tracks-opt14"
    decision_key = PREFIX + "reviews/" + day
    attempt_slot = OUTPUT_SCHEMA_VERSION + "/" + at.strftime("%H")
    attempt_key = PREFIX + "attempts/" + day + "/" + attempt_slot
    cache_key = (run + "/" + at.strftime("%H") if analyst is None else run + "/complete")
    previous_run = store.latest(cache_key) or store.latest(run + "/attempt-" + attempt_slot)
    if previous_run:
        return {**previous_run, "repeat": True}

    # A source committed after the key read is picked up by the next tick with a new fingerprint.
    keys = set(source_keys)
    included = (row for row in store.records(MODEL_VERSION + "/", with_sha256=True) if row[0] in keys)
    report = evaluate(build_europe_rows(included), as_of=at)
    decisions = _decisions(store) if analyst is not None else []
    record_live(store, report, decisions, datetime.fromisoformat(registration["first_started_utc"]), clock)
    live = live_scores(store, report["predictions"])
    if analyst is None:
        feeds = feeds_reader(store, at)
        try:
            measurement = measure_news_facts(store, feeds, at, clock=clock, blocked=_attempt_block,
                                             extractor=facts_extractor)
        except (KeyError, TypeError, ValueError) as exc:
            measurement = {"status": "article_evidence_invalid", "error_type": type(exc).__name__,
                           "gap_count": None, "model_calls": None}
        return store.save(cache_key, {
            "version": VERSION, "research_only": True, "amount_cny": 0,
            "finished_at_utc": clock().isoformat(), "status": "fixed_tracks_only",
            "latest_choice": None, "active_candidate": None, "active_decision_key": None,
            "source_cutoff_utc": report["as_of_utc"], "historical": report["metrics"],
            "weights": report["expert_weights"], "counts": report["counts"], "prospective": live,
            "packet_key": None, "nba_status": None, "model_calls": measurement["model_calls"],
            "article_measurement": measurement,
            "club_feed_status": {d["source"]: d["status"] for d in feeds},
        })
    choice = store.latest(decision_key)
    packet_key = PREFIX + "packets/" + day
    packet = store.latest(packet_key)
    failure = _attempt_block(store, at)
    if choice is None and failure is None and report["counts"]["settled_pairs"]:
        if packet is None:
            feeds = feeds_reader(store, at)
            nba = nba_reader(as_of=at)
            packet = store.save(packet_key, make_packet(report, nba, feeds, live, available_at=clock()))
        available_at = clock()
        if decisions and decisions[-1]["input_fingerprint"] == packet["input_fingerprint"]:
            choice = store.save(decision_key, {"key": decision_key, "status": "unchanged_evidence",
                                "continues": decisions[-1]["key"], "available_at_utc": available_at.isoformat(),
                                "input_fingerprint": packet["input_fingerprint"]})
        else:
            if available_at.astimezone(UTC).strftime("%Y-%m-%d/%H") != at.strftime("%Y-%m-%d/%H"):
                return {"status": "deferred_to_next_hour", "amount_cny": 0, "model_calls": 0}
            start_key = PREFIX + "call-starts/" + day + "/" + at.strftime("%H")
            store.save(start_key, {"at_utc": at.isoformat(), "output_schema": OUTPUT_SCHEMA_VERSION})
            try:
                review = analyst(packet)
                if packet["evidence"][0]["id"] not in review["evidence_ids"]:
                    raise CodexReviewError("codex_missing_football_score_reference")
            except CodexReviewError as exc:
                failure = store.save(attempt_key, {"status": exc.code, "start_key": start_key,
                                                   "output_schema": OUTPUT_SCHEMA_VERSION,
                                                   "at_utc": clock().isoformat()})
            else:
                choice = store.save(decision_key, {"key": decision_key, "status": "selected", "review": review,
                                    "available_at_utc": clock().isoformat(), "input_fingerprint": packet["input_fingerprint"],
                                    "analyst": "codex", "analyst_model": CODEX_MODEL, "output_schema": OUTPUT_SCHEMA_VERSION,
                                    "packet_key": packet_key, "packet_sha256": digest(packet),
                                    "packet_envelope_sha256": sha256(document_bytes(packet_key, packet)).hexdigest()})
    status = choice["status"] if choice else (failure["status"] if failure else "waiting_for_settled_pairs")
    active = choice if choice and choice["status"] == "selected" else (decisions[-1] if decisions else None)
    summary = {"version": VERSION, "research_only": True, "amount_cny": 0,
               "finished_at_utc": clock().isoformat(), "status": status, "latest_choice": choice,
               "active_candidate": active["review"]["candidate"] if active else None,
               "active_decision_key": active["key"] if active else None,
               "source_cutoff_utc": report["as_of_utc"], "historical": report["metrics"],
               "weights": report["expert_weights"], "counts": report["counts"], "prospective": live,
               "packet_key": packet_key if packet else None,
               "nba_status": packet["nba_status"] if packet else None,
               "club_feed_status": {d["source"]: d["status"] for d in packet["club_sources"]} if packet else {}}
    suffix = "/complete" if choice or not failure else "/attempt-" + attempt_slot
    return store.save(run + suffix, summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("cycle", "status", "packet", "forecasts"))
    parser.add_argument("--repo-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with closing(connect_managed(args.repo_root)) as conn:
            store = ClubFeedStore(conn)
            if args.action == "cycle":
                with worker_lock(conn) as acquired:
                    result = run_cycle(store) if acquired else {"status": "worker_busy"}
            else:
                conn.read_only = True
                if args.action == "packet":
                    keys = sorted(store.keys(PREFIX + "packets/"))
                    result = store.latest(keys[-1]) if keys else {"status": "no_packet"}
                elif args.action == "forecasts":
                    result = {"forecasts": [doc for _, doc in store.records(PREFIX + "forecasts/")]}
                else:
                    rows = store.records(PREFIX + "cycles/")
                    result = max((doc for _, doc in rows), key=lambda d: d["finished_at_utc"],
                                 default={"status": "never_run"})
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))
        return int(args.action == "cycle" and (result["status"].startswith("codex_")
                   or result.get("article_measurement", {}).get("status") in STOP_FOR_DAY))
    except Exception as exc:
        print(json.dumps({"status": "iteration_failed", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
