"""Read 2025/26 FotMob sporting facts by joining two evidence members through Alpha's ordinary reader.

Run from the project checkout, or provide it and its src directory on PYTHONPATH.
Only build and verify need the frozen origin decision register. Read needs center access only.
"""
import argparse
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from functools import lru_cache
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from tools.historical_replay.shared_history_alpha_inventory import Package, json_bytes, persist
from tools.historical_replay.shared_history_reader import HistoryReader


DATASET = "alpha-fotmob-season-facts-index"
VERSION = "2025-2026-origin-calendar-r1"
SEASON = "2025/2026"
DECISION_SHA = "e16e9b7f315a65124623661eae3feb77e0b6c90256be760982daa7aed40dfa2f"
ORIGIN_REPORT_SHA = "5b5c05fd4cc4b0b7335ee0c8af0653a7cc1fbad567f91945587d0bf617e95ccc"
ORIGIN_CUTOFF = "2026-12-01T23:40:00Z"
PROVIDER = "FotMob"
DEFAULT_DECISIONS = (Path.home() / ".local/share/pm-alpha-history-publication/fotmob-supplement/"
                     "package/evidence/dispositions.jsonl.gz")
PINS = {
    12: ("alpha-legacy-archived-xg-and-ratings", "20261201T234000Z-r2",
         "1fa3de28e16137b79fba7025758330e15b0220bc048bdace451540790d0d1e5b"),
    29: ("alpha-legacy-football", "20261201T234000Z-r2",
         "4535b03c6d29ec84ff99b40be33fd26f8c8b3854241fdb2e81ef75588fc0b02f"),
}
LEAGUES = {
    "47": ("Premier League", "EPL", 192), "48": ("Championship", "Championship", 223),
    "53": ("Ligue 1", "Ligue_1", 51), "54": ("Bundesliga", "Bundesliga", 126),
    "55": ("Serie A", "Serie_A", 145), "57": ("Eredivisie", "Eredivisie", 0),
    "87": ("LaLiga", "La_liga", 126),
}
BIG5 = "fotmob_backfill/big5_2025.json"
CHAMP = "championship_20261108/xg_fotmob_championship.json"
CHAMP_OLD = "round31/raw/xg_fotmob_championship.json"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(raw):
    return sha256(raw).hexdigest()


def member_path(league):
    return f"football/fotmob/2025-2026/{league}/index.json"


def utc(value, *, aggregate=False):
    point = datetime.fromisoformat(value)
    if aggregate and point.tzinfo is None:
        point = point.replace(tzinfo=UTC)  # The FotMob adapter's Understat-shaped dates are UTC.
    check(point.utcoffset() is not None, "kickoff has no timezone")
    return point.astimezone(UTC).isoformat().replace("+00:00", "Z")


def positive_id(value):
    text = str(value)
    check(bool(re.fullmatch(r"[1-9][0-9]{0,11}", text)), "invalid sporting identifier")
    return text


def goals(value):
    check(bool(re.fullmatch(r"[0-9]{1,2}", str(value))), "invalid goals")
    return int(value)


def xg(value):
    amount = Decimal(str(value))
    check(amount.is_finite() and 0 <= amount <= 30, "invalid expected goals")
    return format(amount.normalize(), "f")


def origin_rows(path):
    raw = path.read_bytes()
    check(digest(raw) == DECISION_SHA, "frozen decision register hash differs")
    rows = defaultdict(dict)
    for line in gzip.decompress(raw).splitlines():
        item = json.loads(line)
        if item["disposition"] != "email_address":
            continue
        league = item["league_id"]
        mid = positive_id(item["match_id"])
        check(league in LEAGUES and item["selected_season"] == SEASON, "unregistered competition or season")
        check(mid not in rows[league] and re.fullmatch(r"[a-f0-9]{64}", item["sha256"]), "invalid origin binding")
        rows[league][mid] = item
    check(all(len(rows[league]) == spec[2] for league, spec in LEAGUES.items()), "frozen population changed")
    check(len({mid for group in rows.values() for mid in group}) == 863, "provider IDs are not unique")
    return rows


class Evidence:
    def __init__(self):
        self.reader = HistoryReader()

    @lru_cache(maxsize=None)
    def manifest(self, batch):
        return self.reader.manifest(*PINS[batch])

    @lru_cache(maxsize=None)
    def member(self, batch, path):
        manifest = self.manifest(batch)
        selected = [item for item in manifest["files"] if item["path"] == path]
        check(len(selected) == 1, "missing or repeated center member")
        entry = selected[0]
        check(entry["source_published_at"] is None and entry["publisher_received_at"] is None,
              "legacy observation clocks changed")
        raw = self.reader.read(manifest, selected)[path]
        pin = {"batch_id": batch, "dataset_id": PINS[batch][0], "version": PINS[batch][1],
               "manifest_sha256": PINS[batch][2], "member_path": path, "member_sha256": entry["sha256"]}
        return pin, json.loads(raw)

    @lru_cache(maxsize=None)
    def sources(self, league):
        prefix = "tools/fotmob_cache" if league == "48" else "fotmob_backfill/cache"
        key = LEAGUES[league][1] + "_2025"
        pin, doc = self.member(29 if league == "48" else 12, f"{prefix}/fixtures/leagues_{league}_2025.json")
        check(str(doc["details"]["id"]) == league and doc["details"]["selectedSeason"] == SEASON,
              "calendar league or season differs")
        calendar = self.by_id(doc["fixtures"]["allMatches"])
        # The corrected Championship export removes two abandoned originals.
        # Its older register is needed only for the observations at abandonment.
        paths = (CHAMP, CHAMP_OLD) if league == "48" else (BIG5,)
        date_files = []
        for path in paths:
            ref, archive = self.member(12, path)
            date_files.append((ref, self.by_id(archive[key]["dates"])))
        return pin, calendar, date_files

    @staticmethod
    def by_id(rows):
        found = {positive_id(row["id"]): row for row in rows}
        check(len(found) == len(rows), "center source contains duplicate match IDs")
        return found

    def resolve(self, league, mid):
        _, calendar, date_files = self.sources(league)
        game = calendar[mid]
        status = game["status"]
        check(status.get("finished") is True and not (status.get("awarded") or status.get("postponed")),
              "unknown calendar result status")
        abandoned = status.get("cancelled") is True
        if abandoned:
            reason = status.get("reason", {})
            check(reason.get("shortKey") == "aborted_short" or reason.get("longKey") == "aborted",
                  "unverified abandonment")
        result = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", status["scoreStr"])
        check(result is not None, "ambiguous calendar score")
        ids = [positive_id(game[side]["id"]) for side in ("home", "away")]
        check(ids[0] != ids[1], "repeated team")
        score = [int(result[1]), int(result[2])]
        time = utc(status["utcTime"])
        observations = []
        for pin, dates in date_files:
            if mid not in dates:
                continue
            date = dates[mid]
            check(date["isResult"] is True and [positive_id(date[s]["id"]) for s in ("h","a")] == ids,
                  "calendar and xG team identity differs")
            check(utc(date["datetime"], aggregate=True) == time and [goals(date["goals"][s]) for s in ("h","a")] == score,
                  "calendar and xG kickoff or result differs")
            values = [xg(date["xG"][s]) for s in ("h","a")]
            observations.append((pin["member_path"], values))
        check(bool(observations) and all(pair == observations[0][1] for _, pair in observations),
              "no verified expected-goals pair or conflicting aggregate versions")
        return ({"provider": PROVIDER, "league_id": league, "season": SEASON, "match_id": mid,
                 "kickoff_utc": time, "status": "abandoned" if abandoned else "finished",
                 "observation_scope": "at_abandonment" if abandoned else "completed_match",
                 "completed_result_eligible": not abandoned, "home_team_id": ids[0], "away_team_id": ids[1],
                 "home_observed_goals": score[0], "away_observed_goals": score[1],
                 "home_final_goals": None if abandoned else score[0], "away_final_goals": None if abandoned else score[1],
                 "home_xg": observations[0][1][0], "away_xg": observations[0][1][1]},
                [path for path, _ in observations])


def index_league(evidence, league, origin):
    sources, rows, repeats = {}, [], 0
    if origin:
        calendar, _, aggregates = evidence.sources(league)
        sources["calendar"] = calendar
        sources["dates"] = [ref for ref, _ in aggregates]
    for mid, item in sorted(origin.items(), key=lambda pair: int(pair[0])):
        check(sources["calendar"]["member_path"] in item["calendar_paths"], "frozen source calendar differs")
        facts, paths = evidence.resolve(league, mid)
        repeats += len(paths) - 1
        rows.append({"match_id": mid, "dates_member_index": next(i for i, ref in enumerate(sources["dates"])
                                                             if ref["member_path"] == paths[0]),
                     "observation_scope": facts["observation_scope"], "origin_cache_sha256": item["sha256"],
                     "sporting_facts_sha256": digest(json_bytes(facts))})
    doc = {"format": "fotmob-existing-sporting-observation-index-v1", "provider": PROVIDER, "league_id": league,
           "league": LEAGUES[league][0], "season": SEASON, "source_members": sources, "matches": rows,
           "origin_decision_register_sha256": DECISION_SHA, "origin_report_sha256": ORIGIN_REPORT_SHA,
           "origin_inventory_cutoff_utc": ORIGIN_CUTOFF, "original_http_received_at": None, "source_published_at": None,
           "observation_encoding": "UTF-8 sorted compact JSON plus LF. Expected goals are canonical decimal strings."}
    return doc, repeats


def build(out, decisions):
    origin = origin_rows(decisions)
    ev = Evidence()
    package = Package(out, DATASET, VERSION, "Cross-index of existing FotMob 2025/26 calendar and expected-goals observations",
                      "alpha", "Owner-directed Alpha-only historical sports evidence. This release contains references and "
                               "verification hashes; the original restricted cache stays at its origin.")
    duplicates = {}
    for league in LEAGUES:
        doc, duplicates[league] = index_league(ev, league, origin[league])
        raw = json_bytes(doc)
        sha = package.blob(raw)
        package.add(member_path(league), f"fotmob-existing-facts-index/{league}/2025-2026/{sha}", sha, len(raw))
    release = package.finish()
    catalog = out / "catalogs" / f"{DATASET}.json"
    catalog_sha = persist(catalog, json_bytes({"datasets": [release]}))
    return {"catalog": str(catalog), "catalog_sha256": catalog_sha, "manifest_sha256": release["manifest_sha256"],
            "origin_matches": sum(map(len, origin.values())), "matched_again_in_secondary_aggregate": duplicates}


def read(manifest_sha, league=None, match=None, *, decisions=None):
    ev = Evidence()
    index = ev.reader.manifest(DATASET, VERSION, manifest_sha)
    leagues = [league] if league else list(LEAGUES)
    wanted = {member_path(code): code for code in leagues}
    selected = [m for m in index["files"] if m["path"] in wanted]
    check(len(selected) == len(wanted) and {m["path"] for m in index["files"]} == {member_path(c) for c in LEAGUES},
          "registered league indexes changed")
    documents = ev.reader.read(index, selected)
    expected = origin_rows(decisions) if decisions is not None else None
    found, counts, statuses = [], {}, defaultdict(int)
    proof = sha256()
    for path, league in sorted(wanted.items()):
        doc = json.loads(documents[path])
        check(doc["format"] == "fotmob-existing-sporting-observation-index-v1" and doc["season"] == SEASON
              and doc["league_id"] == league and len(doc["matches"]) == LEAGUES[league][2], "unexpected league index")
        if expected is not None:
            regenerated, _ = index_league(ev, league, expected[league])
            check(json_bytes(regenerated) == documents[path], "readback differs from origin register or center sports sources")
        if doc["matches"]:
            cal, _, archives = ev.sources(league)
            check(doc["source_members"]["calendar"] == cal and doc["source_members"]["dates"] == [p for p,_ in archives],
                  "registered sports source pin differs")
        counts[league] = 0
        for record in doc["matches"]:
            mid = record["match_id"]
            if match is not None and mid != match:
                continue
            facts, choices = ev.resolve(league, mid)
            chosen = doc["source_members"]["dates"][record["dates_member_index"]]
            check(chosen["member_path"] == choices[0] and record["observation_scope"] == facts["observation_scope"]
                  and digest(json_bytes(facts)) ==
                  record["sporting_facts_sha256"], "published index sport hash differs on reconstruction")
            counts[league] += 1
            statuses[facts["status"]] += 1
            proof.update(json_bytes([league, mid, record["origin_cache_sha256"], record["sporting_facts_sha256"]]))
            if expected is None:
                found.append(facts)
    if match is not None:
        check(len(found) == 1, "provider match ID not in the requested season and league")
    if expected is None:
        return found
    listing = [r for r in ev.reader.request("list")["entries"] if (r["dataset_id"],r["version"],r["manifest_sha256"])
               == (DATASET,VERSION,manifest_sha)]
    check(len(listing) == 1 and listing[0]["audience"] == "alpha", "published private batch is not visible as expected")
    return {"dataset_id": DATASET, "version": VERSION, "manifest_sha256": manifest_sha,
            "batch_id": listing[0]["batch_id"], "center_published_at": listing[0]["published_at"],
            "season": SEASON, "counts": counts, "status_counts": dict(statuses), "verified_matches": sum(counts.values()),
            "verified_index_members": len(documents), "origin_and_sport_hashes_sequence_sha256": proof.hexdigest(),
            "ordinary_alpha_readback_utc": datetime.now(UTC).isoformat(), "new_observation_bodies": 0,
            "restricted_originals_read": 0, "original_http_receipt_time_known": False,
            "original_source_publication_time_known": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    ops = parser.add_subparsers(dest="op", required=True)
    prepare = ops.add_parser("build")
    prepare.add_argument("--out", type=Path, required=True)
    prepare.add_argument("--decisions", type=Path, default=DEFAULT_DECISIONS)
    verify = ops.add_parser("verify")
    verify.add_argument("--manifest-sha256", required=True)
    verify.add_argument("--decisions", type=Path, default=DEFAULT_DECISIONS)
    verify.add_argument("--receipt", type=Path, required=True)
    lookup = ops.add_parser("read")
    lookup.add_argument("--manifest-sha256", required=True)
    lookup.add_argument("--league", choices=sorted(LEAGUES), required=True)
    lookup.add_argument("--match")
    args = parser.parse_args()
    if args.op == "build":
        result = build(args.out, args.decisions)
    elif args.op == "verify":
        result = read(args.manifest_sha256, decisions=args.decisions)
        persist(args.receipt, json_bytes(result))
    else:
        result = read(args.manifest_sha256, args.league, args.match)
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
