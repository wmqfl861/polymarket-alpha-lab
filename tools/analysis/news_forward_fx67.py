"""Rebuild the preregistered five-league lineup comparison from the research archive."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

from polymarket_alpha_lab.papersim import euro_soccer_store as archive
from polymarket_alpha_lab.papersim.euro_soccer_markets import capture_slot, probability_vector
from polymarket_alpha_lab.papersim.euro_soccer_model import MODEL_VERSION
from polymarket_alpha_lab.papersim.euro_soccer_outcomes import _time as archive_time, observation_id
from polymarket_alpha_lab.papersim.news_iteration_scoring import DIRECTIONS, VERSION, build_europe_rows, evaluate
from polymarket_alpha_lab.papersim.news_iteration_sources import PREFIX
from polymarket_alpha_lab.papersim.optimize.metrics import multiclass_brier
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.analysis.sports_forward_scores import week_interval


STUDY = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/news-forward-fx67-20261130"
DEADLINE = datetime(2027, 3, 15, 23, 59, 59, 999999, tzinfo=UTC)
MIN_GAMES = 300
TRACKS = ("baseline", "context", "bayesian_average")
LIVE_PREFIX = PREFIX + "forecasts/"
LEAGUES = frozenset(("por", "scop", "bel1", "nor", "tur"))


def utc(value):
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("An explicit UTC offset is required")
    return instant.astimezone(UTC)


def read_archive(root, until):
    """Read a consistent snapshot bounded by the database's registration clock."""
    query = """
        SELECT source, content, content_sha256, fetched_at
        FROM papersim.snapshots
        WHERE kind = %s AND fetched_at <= %s
          AND ((starts_with(source, %s) AND (right(source, 8) = '/forward' OR right(source, 7) = '/result'))
               OR starts_with(source, %s))
        ORDER BY source, fetched_at
    """
    prefixes = (archive._document_source(MODEL_VERSION + "/"), archive._document_source(LIVE_PREFIX))
    with closing(connect_managed(root)) as conn:
        conn.read_only = True
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows = conn.execute(query, (archive._DOCUMENT, until, *prefixes)).fetchall()
    documents = {}
    for source, raw, digest, registered in rows:
        key = source.removeprefix(archive._SOURCE_PREFIX)
        if key in documents or sha256(raw).hexdigest() != digest:
            raise ValueError("Repeated document key or invalid archive digest")
        documents[key] = (archive._document(key, raw), digest, registered.astimezone(UTC))
    return documents


def prospective_seal(documents, source_key):
    """Verify both the archived timestamp and the binding to the original fixture."""
    live = documents.get(LIVE_PREFIX + source_key)
    if live is None:
        return None
    saved, _, saved_at = live
    source, digest, source_at = documents[source_key]
    if (saved.get("kind") != "prospective_forecast" or saved.get("version") != VERSION
            or saved.get("research_only") is not True or saved.get("amount_cny") != 0
            or saved.get("prediction_key") != source_key or saved.get("source_sha256") != digest
            or saved.get("fixture_id") != source["fixture_id"] or saved.get("league") != source["league"]):
        return None
    try:
        kickoff = utc(source["kickoff"])
        claimed = utc(saved["sealed_at_utc"])
        if (utc(saved["kickoff_utc"]) != kickoff or not source_at <= saved_at
                or claimed > saved_at or capture_slot(kickoff, claimed) != "forward"
                or capture_slot(kickoff, saved_at) != "forward"):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return live


def prior_fixtures(documents, registered):
    """Read only prior scoring coverage, not the values of the published Brier scores."""
    old = []
    for key, (doc, digest, sealed) in documents.items():
        if not key.endswith("/result") or sealed > registered or doc.get("kind") != "result":
            continue
        if doc.get("model_version") != MODEL_VERSION or doc.get("league") not in LEAGUES:
            continue
        forward = doc.get("forward") or {}
        scores = (forward.get("scores") or {}).get("match_winner") or {}
        tracks = [name for name in ("baseline", "context", "market")
                  if isinstance(scores.get(name), dict) and scores[name].get("brier") is not None]
        if not tracks:
            continue
        receipt = forward["receipt"]
        source_key = receipt["managed_observation_id"]
        observation, original, source_time = documents[source_key]
        if (utc(doc["kickoff"]) >= sealed or source_time > sealed
                or observation_id(observation) != forward["observation_id"]
                or doc["fixture_id"] != observation["fixture_id"] or doc["league"] != observation["league"]):
            raise ValueError("Archived score does not belong to its registered forecast")
        live = prospective_seal(documents, source_key)
        early_live = live[1] if live and live[2] <= registered else None
        old.append({"league": doc["league"], "fixture_id": doc["fixture_id"], "home": doc["home_name"],
                    "away": doc["away_name"], "kickoff": doc["kickoff"],
                    "score_registered_at": sealed.isoformat(), "scored_tracks_1x2": tracks,
                    "forward_sha256": original, "result_sha256": digest,
                    "prospective_iteration_forecast_sha256": early_live})
    return sorted(old, key=lambda game: (utc(game["kickoff"]), game["league"], game["fixture_id"]))


def score_rows(documents, exclusion, registered, cutoff):
    model = []
    for key, (doc, digest, sealed) in documents.items():
        if not key.startswith(MODEL_VERSION + "/") or sealed > cutoff:
            continue
        identity = (doc.get("league"), doc.get("fixture_id"))
        kickoff = archive_time(doc.get("kickoff"))
        if identity[0] in LEAGUES and identity not in exclusion and kickoff and registered < kickoff <= cutoff:
            model.append((key, doc, digest))
    # The adaptive probabilities below come from actual stored predictions. This
    # cohort replay is only for checking the original pair and its bound score.
    report = evaluate(build_europe_rows(model), as_of=cutoff)
    missing = Counter(report["counts"]["gaps"])
    eligible = []
    for prediction in report["predictions"]:
        kickoff = utc(prediction["kickoff_utc"])
        key = prediction["prediction_key"]
        identity = (prediction["league"], prediction["fixture_id"])
        observation, digest, sealed = documents[key]
        if capture_slot(kickoff, sealed) != "forward":
            missing["observation_registered_outside_forward"] += 1
            continue
        if prediction["status"] != "settled":
            missing[prediction["status"]] += 1
            continue
        reasons = [prediction[field + "_gap"] for field in ("context", "market") if prediction[field] is None]
        if reasons:
            missing.update(reasons)
            continue
        result = prediction["result"]
        completed = max(utc(result["available_at_utc"]), documents[result["result_key"]][2])
        index = DIRECTIONS.index(result["label"])
        probabilities = {name: probability_vector(prediction[name], DIRECTIONS)
                         for name in ("baseline", "context", "market")}
        adaptive_digest = None
        live = prospective_seal(documents, key)
        if live is not None and live[2] <= cutoff:
            saved, live_digest, _ = live
            tracks = saved.get("probabilities")
            if (isinstance(tracks, dict) and tracks.get("baseline") == prediction["baseline"]
                    and tracks.get("context") == prediction["context"]
                    and saved.get("market") == prediction["market"]):
                adaptive = probability_vector(tracks.get("bayesian_average"), DIRECTIONS)
                if adaptive is not None:
                    probabilities["bayesian_average"] = adaptive
                    adaptive_digest = live_digest
        losses = {name: multiclass_brier(vector, index) for name, vector in probabilities.items()}
        eligible.append({
            "league": identity[0], "fixture_id": identity[1], "kickoff": observation["kickoff"],
            "result_available_at": completed.isoformat(), "forward_sha256": digest,
            "result_sha256": result["document_sha256"], "prospective_iteration_forecast_sha256": adaptive_digest,
            "brier": losses,
            "gain": losses["baseline"] - losses["context"],
            "max_change_pp": 100 * max(abs(a - b) for a, b in zip(probabilities["baseline"], probabilities["context"], strict=True)),
        })
    eligible.sort(key=lambda row: (utc(row["result_available_at"]), row["league"], row["fixture_id"]))
    return eligible, dict(sorted(missing.items()))


def summarize(eligible, cutoff):
    cohort = eligible[:MIN_GAMES]
    interval = week_interval(cohort, lambda block: fmean(row["gain"] for row in block))
    mean = fmean(row["gain"] for row in cohort) if cohort else None
    ci = interval["interval_95"]
    if len(cohort) < MIN_GAMES:
        status = "insufficient_at_deadline" if cutoff >= DEADLINE else "collecting"
    elif ci is None:
        status = "interval_unavailable"
    else:
        status = "improved" if mean > 0 and ci[0] > 0 else "no_improvement"
    comparisons = {}
    for name in TRACKS:
        differences = [row["brier"][name] - row["brier"]["market"] for row in cohort if name in row["brier"]]
        comparisons[name] = {"n": len(differences), "mean": fmean(differences) if differences else None}
    return {"decision": status, "eligible_at_cutoff": len(eligible), "decision_cohort": len(cohort),
            "mean_brier_gain": mean, "utc_week_interval": interval, "track_minus_market": comparisons,
            "mean_max_lineup_change_pp": fmean(row["max_change_pp"] for row in cohort) if cohort else None,
            "fixtures": cohort}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prior", "report"))
    parser.add_argument("--study", required=True, type=Path, help="Root of the registered research database")
    parser.add_argument("--as-of", type=utc, help="Evidence cutoff for report (defaults to the registration instant)")
    args = parser.parse_args()
    receipt = json.loads((STUDY / "publication.json").read_bytes())
    if sha256((STUDY / "registration.md").read_bytes()).hexdigest() != receipt["registration_sha256"]:
        raise ValueError("Registration text digest mismatch")
    published_at = receipt["remote_main_verified_at_utc"]
    start = utc(published_at)
    cutoff = min(args.as_of or start, DEADLINE)
    if cutoff < start or (args.mode == "prior" and cutoff != start) or cutoff > datetime.now(UTC):
        parser.error("Use the registration instant for prior and a completed observation interval for report")
    documents = read_archive(args.study, cutoff)
    old = prior_fixtures(documents, start)
    output = {"registration_commit": receipt["registration_commit"], "registered_at_utc": published_at}
    if args.mode == "prior":
        output.update(earlier_scored_1x2_games=len(old),
                      paired_with_market=sum(len(game["scored_tracks_1x2"]) == 3 for game in old),
                      with_prospective_iteration_seal=sum(game["prospective_iteration_forecast_sha256"] is not None for game in old),
                      fixtures=old)
    else:
        excluded = {(game["league"], game["fixture_id"]) for game in old}
        eligible, gaps = score_rows(documents, excluded, start, cutoff)
        output.update(as_of_utc=published_at if cutoff == start else cutoff.isoformat(),
                      gaps=gaps, **summarize(eligible, cutoff))
    print(json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
