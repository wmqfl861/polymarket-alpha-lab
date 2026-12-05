"""Reproduce the 2026-12-05 pregame input coverage from existing publications and receipts."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import fixture_predictions as forecasts
from polymarket_alpha_lab.papersim import sports_focus_archive, store_psycopg as pg
from polymarket_alpha_lab.papersim.football_admission.calendar import MODEL_AGE, details_url
from polymarket_alpha_lab.papersim.football_evidence.public_data import LINEUP_BASELINE_LEAD, stamp
from polymarket_alpha_lab.papersim.football_scan import clubs, espn_research_evidence as espn
from tools.historical_replay.openfootball_calendar_check import LEAGUES, club_name, window_fixtures
from tools.historical_replay.shared_history_reader import HistoryReader
from tools.historical_replay.shared_openfootball_consumer import STUDY


MARKET_SHA = "611a4d863ebfb6b539da877294b817c6e4d430053a40ffd7279be3349d0bc567"
SCORE_BATCH = ("peer-results-refresh-football-15", "delta-20261203-c7f374ec7ea6",
               "9357f5e158ac6dbe322aa094a7e24ec23283d2b2ce35a4635004f8789a72fbd5")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def center_scores(cutoff):
    reader = HistoryReader()
    manifest = reader.manifest(*SCORE_BATCH, as_of=cutoff.isoformat())
    paths = {f"football/{code}/2026-27/regulation-delta.json": league for league, code in (("epl", "en"), ("lal", "es"))}
    members = [f for f in manifest["files"] if f["path"] in paths]
    check(len(members) == len(paths), "center score members missing")
    bodies = reader.read(manifest, members, as_of=cutoff.isoformat())
    scores = {}
    for member in members:
        for r in json.loads(bodies[member["path"]])["rows"]:
            key = paths[member["path"]], r["date"], club_name(r["home"]), club_name(r["away"])
            check(key not in scores, "ambiguous center score")
            scores[key] = {"score": [r["h90"], r["a90"]], "member_sha256": member["sha256"],
                           "source_receipt": r["source_receipt"]}
    return scores


def local_scores(conn, cutoff):
    rows = conn.execute("""SELECT payload FROM football_notify.source_cache
        WHERE cache_key LIKE 'sports/research-fixture-result/%%/verified/%%'
          AND (payload->>'recorded_at')::timestamptz <= %s ORDER BY cache_key""", (cutoff,))
    scores = {}
    for record in rows:
        d = record["payload"]
        row = conn.execute("SELECT id, revision, kickoff, info FROM football_notify.fixture WHERE id=%s", (d["fixture_id"],)).fetchone()
        documents = {}
        for route in ("summary", "scoreboard"):
            digest = d[route + "_sha256"]
            original = espn.read_wire(espn.saved_value(conn, espn.WIRE_PREFIX + digest))
            receipt_sha = d[route + "_receipt_sha256"]
            wire = espn.read_wire(espn.saved_value(conn, espn.WIRE_PREFIX + receipt_sha))
            check(sha256(wire).hexdigest() == receipt_sha, "receipt hash mismatch")
            receipt = json.loads(wire)
            check(sha256(original).hexdigest() == digest == receipt["sha256"], "raw score hash mismatch")
            check(stamp(receipt["requested_at"]) <= stamp(receipt["received_at"]) <= cutoff, "score receipt outside cutoff")
            documents[route] = json.loads(original)
        result = espn.verify_observations(row, d, documents["scoreboard"], documents["summary"], identity_as_of=cutoff)
        check([result["home"], result["away"]] == [d["home_score"], d["away_score"]], "published score disagrees")
        key = d["league"], stamp(d["kickoff"]).date().isoformat(), club_name(d["home"]), club_name(d["away"])
        scores[key] = {"score": [result["home"], result["away"]], "recorded_at": d["recorded_at"],
                       "summary_sha256": d["summary_sha256"], "scoreboard_sha256": d["scoreboard_sha256"]}
    return scores


def inputs(scan):
    # Use the installed scanner's peer-authenticated session in its normal runtime environment.
    import football_store

    start, _, fixtures = window_fixtures(scan)
    cutoff = datetime.fromisoformat(start)
    wanted = {r["registered_fixture"]: r for r in fixtures}
    center = center_scores(cutoff)
    output, middle, tallies = [], {}, {key: Counter() for key in LEAGUES}
    with closing(football_store.connect(read_only=True)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        snapshot = conn.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key='feed/1'").fetchone()["payload"]
        seasons = snapshot["seasons"]
        scores = local_scores(conn, cutoff)
        stored = [r for r in forecasts._rows(conn, cutoff, 24, 0) if r["id"] in wanted]
        published = forecasts._published_pregame(conn, stored, cutoff)
        check(set(published) == set(wanted), "missing cutoff publication")
        for row in stored:
            doc, frozen = published[row["id"]], wanted[row["id"]]
            league = frozen["league"]
            current, prior = (seasons[f"{league}:{year}"] for year in (2026, 2025))
            at = stamp(current["calendar_at"])
            check(stamp(prior["calendar_at"]) <= at <= cutoff, "cache is from after the audit cutoff")
            info = row["info"]
            kickoff = stamp(frozen["kickoff_beijing"])
            match = clubs._match_fixture(dict(info, kickoff=kickoff.isoformat()), current["calendar"])
            check(match is not None, "published fixture not found in prior calendar")
            mid, game = match
            teams = {game["home_id"], game["away_id"]}
            done = clubs._finished(current["calendar"], at)
            recent = {i: v for i, v in done.items() if teams.intersection([v["home_id"], v["away_id"]])}
            past = clubs._finished(prior["calendar"], at)
            def covered(games, season):
                return sum(clubs._known_result(season["results"].get(i), v) is not None for i, v in games.items())
            valid_now, valid_prior = covered(recent, current), covered(past, prior)
            check(len(past) == clubs.COMPETITIONS[league].matches_per_season, "unexpected prior season")
            models = doc["forecast"].get("models", [])
            archived = doc["forecast"]["basis"] == "archived_team_model" and bool(models)
            intervening = []
            for i, v in current["calendar"].items():
                if not teams.intersection([v["home_id"], v["away_id"]]) or not at <= stamp(v["kickoff"]) <= cutoff:
                    continue
                if v["state"] in {"cancelled", "postponed", "awarded"}:
                    continue
                intervening.append(i)
                key = league, stamp(v["kickoff"]).date().isoformat(), club_name(v["home"]), club_name(v["away"])
                middle[i] = {"league": league, "home": v["home"], "away": v["away"], "kickoff": v["kickoff"],
                             "cached_xg": clubs._known_result(current["results"].get(i), v) is not None,
                             "espn": scores.get(key), "center": center.get(key)}
            if archived:
                model = models[0]
                check(model["archive"]["match_id"] == mid and model["archive"]["current_calendar_sha256"] == current["calendar_sha256"]
                      and model["archive"]["prior_calendar_sha256"] == prior["calendar_sha256"]
                      and model["archive"]["history_count"] == [valid_now, valid_prior]
                      and model["probabilities"] == frozen["models"][0]["probabilities"], "archive and cutoff report disagree")
            fresh = cutoff - at <= MODEL_AGE
            check(kickoff - cutoff > LINEUP_BASELINE_LEAD, "window now includes a confirmed-lineup observation period")
            counts = tallies[league]
            counts.update({"fixtures": 1, "verified_archived_models": int(archived), "fresh_calendar": int(fresh),
                           "pending_games": bool(intervening), "current_lineup_window": 0,
                           "complete_xg_at_december1": int(valid_now == len(recent) and valid_prior == len(past))})
            output.append({"league": league, "fixture": row["id"], "official_match_id": mid, "home": frozen["home"],
                           "away": frozen["away"], "published_at": doc["recorded_at"], "published_sha256": doc["sha256"],
                           "calendar_at": current["calendar_at"], "calendar_sha256": current["calendar_sha256"],
                           "prior_calendar_sha256": prior["calendar_sha256"],
                           "current_results_verified_required": [valid_now, len(recent)],
                           "prior_results_verified_required": [valid_prior, len(past)],
                           "archived_model_sha256": models[0]["sha256"] if archived else None,
                           "intervening_official_ids": sorted(intervening)})
        lineup_cache_entries = len(snapshot.get("lineup_history", {}).get("matches", {}))
    with closing(pg.connect_managed(STUDY)) as conn, pg.d1_read_view(conn):
        originals = sports_focus_archive.Originals(conn)
        for mid, game in middle.items():
            request = {"method": "GET", "url": details_url(mid), "body": None}
            refs = originals.by_request(request, stamp(game["kickoff"]), cutoff)
            game["official_postgame_detail_receipts_by_cutoff"] = [ref["receipt_sha256"] for ref, _ in refs]
    return {"start_utc": start, "market_sha256": MARKET_SHA, "official_model_max_age_minutes": MODEL_AGE.total_seconds() / 60,
            "retained_lineup_baseline_matches": lineup_cache_entries, "center_score_batch": SCORE_BATCH,
            "by_league": tallies, "fixtures": sorted(output, key=lambda x: x["fixture"]), "intervening": middle}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market_scan", type=Path)
    path = parser.parse_args().market_scan
    body = path.read_bytes()
    check(sha256(body).hexdigest() == MARKET_SHA, "wrong frozen market list")
    print(json.dumps(inputs(json.loads(body)), ensure_ascii=False, sort_keys=True, indent=2))
