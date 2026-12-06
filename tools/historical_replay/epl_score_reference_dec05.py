"""Reproduce the registered 5 December EPL score-only reference from the ordinary center reader."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.historical_replay import epl_scores
from tools.historical_replay.epl_production_scoring_inputs import CSV_NAMES
from tools.historical_replay.football_input_coverage import SCORE_BATCH
from tools.historical_replay.football_opponent_ratings import league_ratings
from tools.historical_replay.openfootball_calendar_check import EPL_UTC_PATH, OPENFOOTBALL, OPENLIGADB, club_name, instant
from tools.historical_replay.shared_history_reader import HistoryReader


DIRECTORY = epl_scores.RESEARCH.parent / "recommendation-league-coverage-20261205"
CUTOFF = instant("2026-12-05T12:45:00Z")
LAST_TRAINING = CUTOFF - epl_scores.RESULT_LAG
SEASON = "2026-27"
CORRECTIONS = ("peer-results-refresh-football-corrections", "delta-20261203-9a710888a997",
               "ca89c1e9ba49c372e41ae17a18196c04c2f8313c8bb9074f322e5d347e666263")
SCORE_PATH = "football/en/2026-27/regulation-delta.json"
FIXTURES = DIRECTORY / "fixtures-20261205T1212Z.csv"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pair(home, away):
    return tuple(club_name(CSV_NAMES.get(name, name)) for name in (home, away))


def score(home, away):
    require(all(type(v) is int and v >= 0 for v in (home, away)), "invalid regulation score")
    return home, away


def publication(reader, catalog, pin, inventory, select, *, cutoff=CUTOFF):
    dataset, version, digest = pin
    record, = [r for r in catalog if (r["dataset_id"], r["version"], r["manifest_sha256"]) == pin]
    published = instant(record["published_at"])
    require(published <= cutoff, "publication outside the registered cutoff")
    options = {"as_of": cutoff.isoformat()}
    manifest = reader.manifest(dataset, version, digest, **options)
    members = [e for e in manifest["files"] if select(e)]
    bodies = reader.read(manifest, members, **options)
    for entry in members:
        received = instant(entry["publisher_received_at"]) if entry["publisher_received_at"] else None
        if received:
            require(received <= published, "source receipt after publication")
        if entry["source_published_at"]:
            require(instant(entry["source_published_at"]) <= (received or published), "source publication clock invalid")
    inventory.append({"dataset": dataset, "version": version, "manifest_sha256": digest, "batch": record["batch_id"],
                      "center_published_at": published.isoformat(), "members": members})
    return [(e, bodies[e["path"]]) for e in members]


def past_seasons(reader, catalog, inventory, *, cutoff=CUTOFF):
    sources = json.loads((epl_scores.RESEARCH / "sources.json").read_bytes())
    pins = {"research/" + sources[c]["receipt_sha256"]: c for c in ("2425", "2526")}
    selected = publication(reader, catalog, (epl_scores.CENTER_DATASET, epl_scores.CENTER_VERSION, epl_scores.CENTER_MANIFEST),
                           inventory, lambda e: e["receipt_id"] in pins, cutoff=cutoff)
    require(len(selected) == 2, "both registered warm-up seasons required")
    history = []
    for entry, body in selected:
        code = pins[entry["receipt_id"]]
        require(all(entry[k] == sources[code][s] for k, s in
                    (("sha256", "sha256"), ("bytes", "bytes"), ("publisher_received_at", "received_at"))),
                "registered season member mismatch")
        games = epl_scores.season_games(code, body)
        for g in games:
            home, away = pair(g["home"], g["away"])
            history.append({"kickoff": g["kickoff"], "home": home, "away": away, "score": g["score"], "season": code})
        require(len({pair(g["home"], g["away"]) for g in games}) == 380, "aliases collapsed distinct fixtures")
    return history


def season_calendar(parts, *, last_training=LAST_TRAINING):
    full, = [body for e, body in parts if e["path"] == EPL_UTC_PATH]
    by_pair, fixtures = {}, {}
    for g in json.loads(full):
        ident = g["matchID"]
        clubs = pair(g["team1"]["teamName"], g["team2"]["teamName"])
        require(type(ident) is int and ident > 0 and ident not in fixtures and clubs not in by_pair
                and all(clubs) and clubs[0] != clubs[1], "ambiguous season fixture")
        by_pair[clubs] = ident
        ids = (g["team1"]["teamId"], g["team2"]["teamId"])
        require(all(type(club_id) is int and club_id > 0 for club_id in ids) and ids[0] != ids[1], "ambiguous club IDs")
        fixtures[ident] = {"id": ident, "clubs": clubs, "team_ids": ids, "kickoff": instant(g["matchDateTimeUTC"]),
                           "scores": set(), "issues": set(), "evidence": set(), "finished": False}
    teams = {name for clubs in by_pair for name in clubs}
    require(len(teams) == 20 and set(by_pair) == set(permutations(teams, 2)), "incomplete league identity")
    for e, body in sorted(parts, key=lambda item: instant(item[0]["publisher_received_at"])):
        received = instant(e["publisher_received_at"])
        for g in json.loads(body):
            require((g["leagueId"], g["leagueSeason"], g["leagueShortcut"]) == (5996, 2026, "pl"),
                    "wrong competition in EPL calendar")
            item = fixtures[g["matchID"]]
            clubs = pair(g["team1"]["teamName"], g["team2"]["teamName"])
            kickoff = instant(g["matchDateTimeUTC"])
            ids = g["team1"]["teamId"], g["team2"]["teamId"]
            if clubs != item["clubs"] or ids != item["team_ids"] or kickoff != item["kickoff"]:
                item["issues"].add("calendar_pair_or_kickoff_conflict")
            require(type(g["matchIsFinished"]) is bool, "source match status unverified")
            if g["matchIsFinished"]:
                item["finished"] = True
            if item["kickoff"] > last_training or not g["matchIsFinished"]:
                continue
            require(received > kickoff, "premature final score observation")
            finals = [r for r in g["matchResults"] if r["resultTypeKind"] == "After90Minutes"]
            if len(finals) == 1:
                item["scores"].add(score(finals[0]["pointsTeam1"], finals[0]["pointsTeam2"]))
                item["evidence"].add(e["sha256"])
    return by_pair, fixtures


def add_dated_score(fixtures, by_pair, clubs, day, result, digest, *, last_training=LAST_TRAINING, received=None):
    item = fixtures[by_pair[clubs]]
    london_day = item["kickoff"].astimezone(epl_scores.LONDON).date().isoformat()
    if received is not None:
        item["finished"] = True
        if received <= item["kickoff"]:
            item["issues"].add("score_received_before_kickoff")
            return
    if item["kickoff"] <= last_training:
        if day != london_day:
            item["issues"].add("dated_score_does_not_match_fixture")
        else:
            item["scores"].add(score(*result))
            item["evidence"].add(digest)


def current_season(reader, catalog, inventory, *, cutoff=CUTOFF, extra_liga=(), extra_openfootball=()):
    limit = cutoff - epl_scores.RESULT_LAG
    parts = publication(reader, catalog, OPENLIGADB, inventory,
                        lambda e: "/getmatchdata/pl/2026" in e["path"], cutoff=cutoff)
    by_pair, fixtures = season_calendar([*parts, *extra_liga], last_training=limit)
    original = publication(reader, catalog, OPENFOOTBALL, inventory, lambda e: e["path"] == "2026-27/en.1.json", cutoff=cutoff)
    for entry, body in (*original, *extra_openfootball):
        for g in json.loads(body)["matches"]:
            final = g.get("score")
            if isinstance(final, dict) and "ft" in final:
                add_dated_score(fixtures, by_pair, pair(g["team1"], g["team2"]), g["date"], final["ft"], entry["sha256"],
                                last_training=limit, received=instant(entry["publisher_received_at"]))
    (entry, body), = publication(reader, catalog, SCORE_BATCH, inventory, lambda e: e["path"] == SCORE_PATH, cutoff=cutoff)
    delta = json.loads(body)
    require((delta["league"], delta["season"]) == ("en", SEASON), "wrong score delta")
    for g in delta["rows"]:
        attribution = delta["attribution"][g["source_receipt"]]
        require(g["league"] == "en" and g["season"] == SEASON and g["stage"] == "regular" and
                instant(attribution["publisher_received_at"]) <= instant(inventory[-1]["center_published_at"]),
                "score supplied outside its registered season or receipt")
        add_dated_score(fixtures, by_pair, pair(g["home"], g["away"]), g["date"], (g["h90"], g["a90"]), entry["sha256"],
                        last_training=limit, received=instant(attribution["publisher_received_at"]))
    # This fixed correction batch covers Belgium, Denmark and France. A future change must be examined explicitly.
    manifest = reader.manifest(*CORRECTIONS, as_of=cutoff.isoformat())
    require(not any(e["path"].startswith("football/en/") for e in manifest["files"]), "EPL score correction requires review")
    corrections = {"manifest_sha256": CORRECTIONS[2], "paths_checked": [e["path"] for e in manifest["files"]]}
    return by_pair, fixtures, delta["attribution"], corrections


def report(reader):
    inventory = []
    catalog = reader.request("list", as_of=CUTOFF.isoformat())["entries"]
    history = past_seasons(reader, catalog, inventory)
    by_pair, fixtures, attribution, corrections = current_season(reader, catalog, inventory)
    unresolved, scores_used = [], []
    for item in fixtures.values():
        if item["kickoff"] > LAST_TRAINING:
            continue
        home, away = item["clubs"]
        if len(item["scores"]) != 1 or item["issues"]:
            unresolved.append({"id": item["id"], "home": home, "away": away, "issues": sorted(item["issues"]),
                               "observed_scores": sorted(item["scores"])})
            continue
        result, = item["scores"]
        game = {"home": home, "away": away, "season": "2627", "kickoff": item["kickoff"].isoformat(), "score": result}
        history.append(game)
        scores_used.append({**game, "id": item["id"], "members": sorted(item["evidence"])})
    history.sort(key=lambda g: (g["kickoff"], g["home"], g["away"]))
    home_rate, away_rate, attack, defense, count = league_ratings(history, CUTOFF)
    require(count == len(history), "publication lag disagrees with the fit")
    baseline = epl_scores.probabilities(home_rate, away_rate)
    rows = []
    with FIXTURES.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["联赛代码"] != "epl":
                continue
            home, away = row["主队（盘口顺序）"], row["客队（盘口顺序）"]
            kickoff = datetime.fromisoformat(row["北京时间开赛"]).replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(UTC)
            clubs = pair(home, away)
            item = fixtures.get(by_pair.get(clubs))
            target = {"home": home, "away": away, "kickoff": kickoff.isoformat(), "match_id": item["id"] if item else None}
            if kickoff < CUTOFF + timedelta(hours=1):
                target["status"] = "outside_registered_lead"
            elif not item or item["kickoff"] != kickoff or item["issues"]:
                target["status"] = "fixture_unverified"
            elif missing := [u["id"] for u in unresolved if set(clubs).intersection((u["home"], u["away"]))]:
                target.update(status="team_history_unverified", missing_ids=missing)
            else:
                h, a = clubs
                ht = home_rate * attack.get(h, 1.0) * defense.get(a, 1.0)
                at = away_rate * attack.get(a, 1.0) * defense.get(h, 1.0)
                target.update(status="score_only_research", team=epl_scores.probabilities(ht, at))
            rows.append(target)
    return {"as_of_utc": CUTOFF.isoformat(), "calculated_at_utc": datetime.now(UTC).isoformat(),
            "protocol_commit": "1f388f3d57f576d247814eb1198de169aa4f9cdb", "input_fixture_list_sha256": sha256(FIXTURES.read_bytes()).hexdigest(),
            "model": "published EPL opponent-adjusted score research", "winner_order": ["home", "draw", "away"],
            "total_order": ["over_2_5", "under_2_5"], "amount_cny": 0, "eligible_for_recommendation": False,
            "training_by_season": dict(Counter(g["season"] for g in history)), "training_count": count,
            "last_training_kickoff": history[-1]["kickoff"], "league_baseline": baseline, "fixtures": rows,
            "unresolved_eligible_history": unresolved, "current_season_training": sorted(scores_used, key=lambda g: g["id"]),
            "sources": inventory, "score_delta_attribution": attribution, "correction_manifest_checked": corrections}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    document = report(HistoryReader())
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(document, output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write("\n")
