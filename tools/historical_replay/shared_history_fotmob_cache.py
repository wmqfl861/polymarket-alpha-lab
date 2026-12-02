"""Supplement a frozen Alpha inventory with season-bound FotMob cache serializations."""
import argparse
from collections import Counter, defaultdict
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from tools.historical_replay.retained_fotmob import PRODUCER_MIRROR_COMMIT, RetainedMatches
from tools.historical_replay.retained_fotmob_calendars import BACKFILL, BACKFILL_AFTER, BACKFILL_BEFORE

from polymarket_alpha_lab.papersim.fotmob import HOST, _parse_league_payload
from tools.historical_replay import shared_history_alpha_inventory as inventory

INDEX = "971a0e9b86daf0b7a0a3c032c10c703390d3bf6f8cd85829c442857342ef7be6"
CATALOG = "4e14f7078613653ad0960d635af8e7da1935c5380253b7577f73092daa8ad3b5"
CUTOFF = datetime(2026, 12, 1, 23, 40, tzinfo=UTC)
VERSION = "20261201T234000Z-fotmob-calendar-1"
DATASET = "alpha-legacy-fotmob-fixtures"
CALENDARS = {
    "alpha-legacy-football": "4535b03c6d29ec84ff99b40be33fd26f8c8b3854241fdb2e81ef75588fc0b02f",
    "alpha-legacy-archived-xg-and-ratings": "1fa3de28e16137b79fba7025758330e15b0220bc048bdace451540790d0d1e5b",
}
PRODUCERS = {
    "tools/fotmob_adapter.py": "182494612533b2a4eec492a9b5fc7d139b53a683b8a35142f4c49cc27459cf50",
    "tools/fotmob_big5_backfill.py": "79615cb737af7a88b0012cc92478d7ae0940656a99eaeea9b92a9470889f1f64",
    "fotmob_backfill/fotmob_big5_season_backfill.py": "06f8ff7c2a989034435097ff33e3fa476c5843c10bee0ebf69db06e812ec3795",
}
RETAINED_PRODUCERS = {
    "tools/fotmob_adapter.py": ("a2b1b37db5ea99d6d7896d1d15e7061c61155cc8ee0dd7897bfc278b4d24197a",),
    "tools/fotmob_big5_backfill.py": ("857e0628f3e21b72e7b334a68acf775ca660aef7a851b67b3ab4584ce310664e",),
    BACKFILL: (BACKFILL_BEFORE, BACKFILL_AFTER),
}
PREFIX = r"(fotmob_backfill/cache|tools/fotmob_cache)"
CALENDAR_PATH = re.compile(PREFIX + r"/fixtures/leagues_(47|48|53|54|55|57|87)_(20[0-9]{2})(?:_probe)?\.json")
MEMBER_PATH = re.compile(PREFIX + r"/md/([1-9][0-9]*)\.json")
REASON = "cached_match_id_without_eligible_season_binding"


def pinned(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("frozen input digest differs")
    return raw


def fixture_bindings(root):
    raw = pinned(root / "catalogs/legacy-20261201T234000Z-r3.json", CATALOG)
    fixtures = defaultdict(set)
    source_calendars = {}
    for dataset in json.loads(raw)["datasets"]:
        digest = CALENDARS.get(dataset["dataset_id"])
        if digest is None:
            continue
        if digest != dataset["manifest_sha256"]:
            raise ValueError("approved calendar release changed")
        manifest = json.loads(pinned(root / dataset["manifest"], digest))
        for member in manifest["files"]:
            path = member["path"]
            match = CALENDAR_PATH.fullmatch(path)
            if not match:
                continue
            parent, league, season = match.groups()
            source = json.loads(pinned(root / "blobs" / member["sha256"], member["sha256"]))
            if str(source["details"]["id"]) != league:
                raise ValueError("frozen calendar league disagrees with filename")
            selected = source["details"]["selectedSeason"]
            origin = (league, selected, source["details"]["name"])
            for game in _parse_league_payload(source, season):
                game_id = str(game["id"])
                if not re.fullmatch(r"[1-9][0-9]*", game_id):
                    raise ValueError("invalid calendar match ID")
                fixtures[parent, game_id].add((origin, str(game["home"]["id"]), str(game["away"]["id"]),
                                               game["status"].get("utcTime"), path))
            source_calendars[path] = dict(manifest_sha256=digest, sha256=member["sha256"],
                                          league_id=league, selected_season=selected)
    return fixtures, source_calendars


def cache_identity(doc, match_id, rows):
    """Check the IDs of the current match, preserving the distinction from secondary competitions."""
    (league, season, league_name), home, away, _, _ = next(iter(rows))
    g, header, content = (doc.get(k, {}) for k in ("general", "header", "content"))
    if not all(isinstance(group, dict) for group in (g, header, content)):
        return "invalid_match_document"
    facts = content.get("matchFacts") or {}
    if not isinstance(facts, dict):
        return "invalid_match_facts"
    info = facts.get("infoBox") or {}
    if not isinstance(info, dict):
        return "invalid_match_facts"
    tournament = info.get("Tournament") or {}
    if not isinstance(tournament, dict):
        return "invalid_match_facts"
    if str(g.get("matchId")) != match_id:
        return "body_match_id_conflict"
    if not any(g.get(field) is not None for field in ("leagueId", "parentLeagueId")):
        return "missing_body_league_identity"
    # FotMob sometimes assigns a separate tournament ID to a season or playoff.
    # Its current-match tournament must explicitly relate that child to the calendar league.
    link = tournament.get("link")
    if link is not None and (not isinstance(link, str) or not link.startswith(f"/leagues/{league}/")):
        return "body_league_link_conflict"
    child = str(tournament.get("id", ""))
    related = (str(tournament.get("parentLeagueId")) == league and bool(link)
               and bool(re.fullmatch(r"[1-9][0-9]*", child)))
    if child and child != league and not related:
        return "body_league_id_conflict"
    for block in (doc, g, header, facts, tournament):
        for field in ("matchId", "match_id"):
            if block.get(field) is not None and str(block[field]) != match_id:
                return "body_match_id_conflict"
        if block.get("parentLeagueId") is not None and str(block["parentLeagueId"]) != league:
            return "body_league_id_conflict"
        for field in ("leagueId", "competitionId", "league_id"):
            value = str(block.get(field, ""))
            if value and value != league and not (related and value == child):
                return "body_league_id_conflict"
        for field in ("leagueName", "competitionName"):
            name = block.get(field)
            if name is not None and str(name).casefold() != league_name.casefold():
                # Both official displays must identify that name through the same linked competition.
                if not related or not isinstance(name, str) or name != tournament.get("leagueName"):
                    return "body_league_name_conflict"
        for field in ("season", "seasonName", "selectedSeason", "seasonId", "season_id"):
            if block.get(field) is None:
                continue
            stated = str(block[field]).replace("-", "/")
            if stated not in (season, season[:5] + season[-2:]):
                return "body_season_unverified_or_conflicting"
    for side, expected in (("homeTeam", home), ("awayTeam", away)):
        team = g.get(side)
        if team is not None and (not isinstance(team, dict) or str(team.get("id")) != expected):
            return "body_team_id_conflict"
    # The canonical timestamp and teams bind even actual playoff fixtures to their located season.
    stated = g.get("matchTimeUTCDate")
    if stated is not None:
        try:
            stamp = datetime.fromisoformat(stated)
            clocks = {datetime.fromisoformat(r[3]) for r in rows if r[3] is not None}
        except (ValueError, TypeError):
            return "unverifiable_match_kickoff"
        if stamp.utcoffset() is None or (clocks and stamp not in clocks):
            return "body_calendar_kickoff_conflict"
    return None


def selected_rows(index, bindings):
    raw = pinned(index, INDEX)
    ids = set()
    for line in gzip.decompress(raw).splitlines():
        row = json.loads(line)
        if row.get("index_only") != REASON:
            continue
        path = row.get("path", "")
        match = MEMBER_PATH.fullmatch(path)
        if not match or sha256(path.encode()).hexdigest() != row["path_sha256"]:
            raise ValueError("unrecognized candidate path in frozen index")
        prefix, match_id = match.groups()
        if match_id in ids:
            raise ValueError("duplicate candidate provider ID")
        ids.add(match_id)
        found = bindings.get((prefix, match_id), set())
        origins = {(origin, home, away) for origin, home, away, _, _ in found}
        yield row, match_id, found, len(origins) == 1


def cache_file(root, row):
    path = root / row["path"]
    if path.absolute() != path.resolve() or not path.is_file():
        return None, "unavailable_regular_source"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_size != row["bytes"]
                or before.st_mtime_ns > int(CUTOFF.timestamp()) * 1_000_000_000):
            return None, "source_size_or_cutoff_differs"
        raw = stream.read()
        after = os.fstat(stream.fileno())
    # Check the open file and its named directory entry before retaining the exact inspected bytes.
    identity = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if identity(before) != identity(after) or identity(before) != identity(path.lstat()):
        return None, "source_changed_while_read"
    return raw, None


def verify_producers(originals):
    for file, digest in PRODUCERS.items():
        source = sha256((originals / file).read_bytes()).hexdigest()
        if source == digest:
            continue
        if originals.resolve() != Path.home() / "paper-sim" or source not in RETAINED_PRODUCERS[file]:
            raise ValueError("frozen producer or installed retention reader differs")
        # The installed reader is operational code. Validate the *original* producer independently.
        reference = f"{PRODUCER_MIRROR_COMMIT}:docs/paper-sim/server-mirror/{file}"
        original = subprocess.check_output(["git", "--no-replace-objects", "cat-file", "blob", reference],
                                           cwd=Path(__file__).resolve().parents[2])
        if sha256(original).hexdigest() != digest:
            raise ValueError("immutable original FotMob producer differs")


def supplement(originals, approved, index, out):
    (out / "blobs").mkdir(parents=True, exist_ok=True)
    verify_producers(originals)
    bindings, calendars = fixture_bindings(approved)
    package = inventory.Package(out, DATASET, VERSION, "Alpha legacy FotMob matchDetails cache",
                                "alpha", inventory.PRIVATE)
    details = []
    counts = Counter()
    amounts = Counter()
    candidates = list(selected_rows(index, bindings))
    ids_by_directory = defaultdict(list)
    for item, match_id, _, _ in candidates:
        directory = (originals / item["path"]).parent
        ids_by_directory[directory].append({"id": match_id})
    retained = {d: RetainedMatches(d, ids) for d, ids in ids_by_directory.items()}
    for item, match_id, rows, unique in candidates:
        path = item["path"]
        result = {"path": path, "path_sha256": item["path_sha256"], "bytes": item["bytes"],
                  "provider": HOST, "match_id": match_id}
        if not unique:
            reason = "missing_or_conflicting_same_directory_calendar"
        else:
            origin = next(iter(rows))[0]
            result.update(league_id=origin[0], selected_season=origin[1],
                          calendar_paths=sorted({r[-1] for r in rows}))
            raw, reason = cache_file(originals, item)
            location = originals / path
            if reason == "unavailable_regular_source" and not os.path.lexists(location):
                archived = retained[location.parent].read(location)
                if archived is not None:
                    if len(archived) != item["bytes"]:
                        raise ValueError("retired cache differs from frozen inventory")
                    raw, reason = archived, None
            if reason is None:
                result["sha256"] = sha256(raw).hexdigest()
                try:
                    doc = json.loads(raw)
                    reason = cache_identity(doc, match_id, rows) if isinstance(doc, dict) else "invalid_match_document"
                except (ValueError, UnicodeError):
                    reason = "invalid_match_document"
                reason = reason or inventory.content_risk(path, raw)
                if reason is None:
                    digest = package.blob(raw, result["sha256"])
                    package.add(path, "legacy-file/" + item["path_sha256"] + "/" + digest, digest, len(raw))
        result["disposition"] = reason or "included"
        details.append(result)
        counts[result["disposition"]] += 1
        amounts[result["disposition"]] += item["bytes"]
    if len(details) != 6484:
        raise ValueError("frozen index candidate count changed")
    entry = package.finish()
    catalog = out / "catalogs" / (DATASET + "-" + VERSION + ".json")
    catalog_hash = inventory.persist(catalog, inventory.json_bytes({"datasets": [entry]}))
    lines = b"".join(inventory.json_bytes(x) for x in details)
    mapping = out / "evidence/dispositions.jsonl.gz"
    mapping_hash = inventory.persist(mapping, gzip.compress(lines, compresslevel=6, mtime=0))
    report = dict(cutoff_utc=CUTOFF.isoformat(), index_sha256=INDEX, approved_legacy_catalog_sha256=CATALOG,
                  calendars=calendars, producer_code_sha256=PRODUCERS, candidate_paths=len(details),
                  sources="Local FotMob cache serializations and approved FotMob league calendars",
                  clocks="The legacy cache has no archived HTTP receipt. Source publication and publisher receipt are null.",
                  dispositions=dict(counts), disposition_bytes=dict(amounts), mapping_sha256=mapping_hash,
                  catalog_sha256=catalog_hash, publication=entry)
    inventory.persist(out / "evidence/summary.json", inventory.json_bytes(report))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for option in ("originals", "approved", "index", "out"):
        cli.add_argument("--" + option, type=Path, required=True)
    args = cli.parse_args()
    os.umask(0o077)
    args.out.mkdir(parents=True, exist_ok=True)
    result = supplement(args.originals, args.approved, args.index, args.out)
    print(json.dumps({key:result[key] for key in ("candidate_paths", "dispositions", "catalog_sha256")}, sort_keys=True))
