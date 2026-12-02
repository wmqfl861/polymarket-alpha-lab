"""Recover individually named ESPN soccer scoreboards from the fixed legacy index."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
import errno
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from tools.historical_replay import shared_history_alpha_inventory as history


DATASET = "alpha-legacy-espn-football"
DIAGNOSTICS = "alpha-legacy-espn-source-diagnostics"
VERSION = "20261201T234000Z-espn-r1"
CUTOFF = datetime(2026, 12, 1, 23, 40, tzinfo=timezone.utc)
INDEX = "evidence/legacy-index-20261201T234000Z-r2.jsonl.gz"
INDEX_SHA = "971a0e9b86daf0b7a0a3c032c10c703390d3bf6f8cd85829c442857342ef7be6"
APPROVED = {
    "manifests/alpha-legacy-football/20261201T234000Z-r2.json":
        "4535b03c6d29ec84ff99b40be33fd26f8c8b3854241fdb2e81ef75588fc0b02f",
    "manifests/alpha-research-espn/20261201T234000Z-r2.json":
        "229623e9f94242259d77868a949ce8f6bf3b395b6f6823441191f3d01422688a",
}
ORIGINAL_REASON = "unclassified_or_mixed_discovery_and_operational_data"
CODE_PATH = re.compile(
    r"(?:round(?:13|15|16)/raw/espn/|round32/raw/espn_)"
    r"(?P<league>eng\.[12]|eng\.fa|(?:esp|fra|ger|ita)\.1)_(?P<day>\d{8})\.json"
)
NAMED_PATH = re.compile(r"round46/raw/espn_soc_(?P<league>[A-Za-z0-9_-]+)_(?P<day>\d{8})\.json")
NAMED_LEAGUES = {
    "A-League": "aus.1", "Argentina_Primera": "arg.1", "Brasileirao": "bra.1",
    "Chinese_Super_League": "chn.1", "Indian_Super_League": "ind.1", "J1_League": "jpn.1",
    "Liga_MX": "mex.1", "Liga_Portugal": "por.1", "MLS": "usa.1", "Saudi_Pro_League": "ksa.1",
    "Serie_B": "ita.2", "Thai_League_1": "tha.1",
}
LEAGUE_IDS = {
    "arg.1": "745", "aus.1": "3906", "bra.1": "630", "chn.1": "8376", "eng.1": "700",
    "eng.2": "3914", "eng.fa": "3918", "esp.1": "740", "fra.1": "710", "ger.1": "720",
    "ind.1": "8316", "ita.1": "730", "ita.2": "3931", "jpn.1": "750", "ksa.1": "21231",
    "mex.1": "760", "por.1": "715", "tha.1": "8344", "usa.1": "770",
}


@dataclass(frozen=True)
class Candidate:
    path: str
    league: str
    day: date
    wrapped: bool


def candidate(path):
    match = CODE_PATH.fullmatch(path)
    wrapped = match is None
    if wrapped:
        match = NAMED_PATH.fullmatch(path)
        if match is None or match["league"] not in NAMED_LEAGUES:
            return None
    league = NAMED_LEAGUES[match["league"]] if wrapped else match["league"]
    try:
        day = date.fromisoformat(match["day"])
    except ValueError:
        return None
    if wrapped:
        first, last = date(2026, 11, 9), date(2026, 11, 11)
    elif path.startswith("round32/"):
        first, last = date(2026, 11, 1), date(2026, 11, 10)
    else:
        first, last = date(2026, 10, 22), date(2026, 10, 27)
    if not first <= day <= last:
        return None
    return Candidate(path, league, day, wrapped)


class Excluded(ValueError):
    """This original stays in its source archive with a metadata-only disposition."""


def require(condition, reason):
    if not condition:
        raise Excluded(reason)


def utc(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(result.utcoffset() is not None, "clock_has_no_timezone")
    return result.astimezone(timezone.utc)


def check_calendar(entries, first, last, *, nested=False):
    windows = []
    for entry in entries:
        if isinstance(entry, str):
            require(first <= utc(entry).date() <= last, "mixed_season_calendar")
            continue
        start, end = utc(entry["startDate"]).date(), utc(entry["endDate"]).date()
        require(first <= start <= last and start <= end, "mixed_season_calendar")
        if end > last:
            # The FA Cup's named final display window extends past the forecast
            # season end. No additional event or result is implied by this end date.
            require(nested and end.year == last.year and set(entry) <=
                    {"label", "detail", "value", "startDate", "endDate"}, "mixed_season_calendar")
            windows.append({"round": entry["label"], "start": start.isoformat(),
                            "end": end.isoformat(), "season_end": last.isoformat()})
        windows.extend(check_calendar(entry.get("entries", []), first, last, nested=True))
    return windows


@dataclass(frozen=True)
class Scoreboard:
    dataset: str
    received: str | None
    event_count: int
    season_year: int
    season_start: date
    season_end: date
    display_windows: list


def inspect_scoreboard(item, raw):
    risk = history.content_risk(item.path, raw)
    require(not risk, risk)
    try:
        doc = json.loads(raw)
        received = None
        if item.wrapped:
            require(set(doc) == {"data", "fetched_at", "window"}, "mixed_or_unknown_envelope")
            received = doc["fetched_at"]
            start, end = map(utc, doc["window"])
            require(start <= utc(received) <= end and utc(received) <= CUTOFF, "unbound_collection_clock")
            doc = doc["data"]
        require(set(doc) == {"events", "leagues", "provider"}, "mixed_or_unknown_scoreboard")
        require(len(doc["leagues"]) == 1 and isinstance(doc["events"], list), "mixed_or_unknown_league")
        league = doc["leagues"][0]
        uid = league["uid"]
        require(league["slug"] == item.league and league["id"] == LEAGUE_IDS[item.league]
                and uid == "s:600~l:" + league["id"], "sport_or_league_mismatch")
        # Older ESPN responses print an HTTP logo URL. No asset URL is fetched.
        logos = [urlsplit(logo["href"]) for logo in league["logos"]]
        require(logos and all(url.scheme in {"http", "https"} and url.netloc == "a.espncdn.com"
                              for url in logos), "official_source_unconfirmed")
        season = league["season"]
        first, last = utc(season["startDate"]).date(), utc(season["endDate"]).date()
        dataset = DATASET
        if not (season["year"] == 2026 and first.year == 2026 and first <= item.day <= last):
            # Thai League 1 is outside the registered European and five-new-league holdouts.
            # The stale empty feed proves only that this response was received.
            require(item.league == "tha.1" and item.wrapped and not doc["events"]
                    and season["year"] == 2025 and first == date(2025, 7, 1)
                    and last == date(2026, 7, 1) and last < item.day,
                    "season_mismatch_or_query_day_outside_season")
            dataset = DIAGNOSTICS
        windows = check_calendar([league["calendarStartDate"], league["calendarEndDate"], *league["calendar"]],
                                 first, last)
        for event in doc["events"]:
            event_uid = uid + "~e:" + event["id"]
            require(event["uid"] == event_uid and event["season"]["year"] == season["year"]
                    and utc(event["date"]).date() == item.day, "event_league_season_or_date_mismatch")
            require(event["competitions"] and all(
                c["uid"] == event_uid + "~c:" + c["id"] and utc(c["date"]).date() == item.day
                for c in event["competitions"]
            ), "competition_league_or_date_mismatch")
        return Scoreboard(dataset, received, len(doc["events"]), season["year"], first, last, windows)
    except Excluded:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise Excluded("malformed_scoreboard_or_clock") from error


def original(archive, item, size):
    # Open each registered directory relative to its parent without following symlinks.
    parts = Path(item.path).parts
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(archive, dir_flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, dir_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT, errno.EACCES):
            raise Excluded("missing_inaccessible_or_linked_original") from error
        raise
    finally:
        os.close(parent)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Excluded("original_is_not_a_regular_file")
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(before.st_size == size and before.st_mtime <= CUTOFF.timestamp(), "source_bytes_or_cutoff_changed")
        raw = stream.read(size + 1)
        after = os.fstat(stream.fileno())
        require(len(raw) == size and after.st_mtime_ns == before.st_mtime_ns
                and after.st_ctime_ns == before.st_ctime_ns, "changed_during_read")
    return raw


def select(index):
    rows = []
    for line in gzip.decompress(index).splitlines():
        entry = json.loads(line)
        if entry.get("index_only") != ORIGINAL_REASON:
            continue
        relative = entry.get("path", "")
        item = candidate(relative)
        if item:
            if sha256(relative.encode()).hexdigest() != entry["path_sha256"]:
                raise ValueError("candidate path differs from fixed index")
            rows.append((item, entry))
    return rows


def stage(registered, archive, output):
    for filename, digest in APPROVED.items():
        if history.file_sha(registered / filename) != digest:
            raise ValueError("approved source manifest digest mismatch")
    index = (registered / INDEX).read_bytes()
    if sha256(index).hexdigest() != INDEX_SHA:
        raise ValueError("fixed legacy index digest mismatch")
    rows = select(index)
    basis = {"index_sha256": INDEX_SHA, "source_manifests": APPROVED, "candidates": [
        {"path": i.path, "league": i.league, "query_date": i.day.isoformat(), "bytes": r["bytes"]}
        for i, r in rows
    ]}
    selection_sha = history.persist(output / "evidence" / "selection.json", history.json_bytes(basis))
    packages = {
        DATASET: history.Package(output, DATASET, VERSION, "ESPN daily soccer scoreboards in the Alpha legacy archive",
                                 "alpha", history.PRIVATE),
        DIAGNOSTICS: history.Package(output, DIAGNOSTICS, VERSION,
                                    "ESPN stale empty source responses, unavailable as query-day scoreboards",
                                    "alpha", history.PRIVATE),
    }
    totals = Counter()
    leagues = Counter()
    rejected = []
    diagnostics = []
    display_windows = []
    for item, entry in rows:
        try:
            raw = original(archive, item, entry["bytes"])
            board = inspect_scoreboard(item, raw)
        except Excluded as error:
            rejected.append({"path": item.path, "bytes": entry["bytes"], "reason": str(error)})
            continue
        pkg = packages[board.dataset]
        digest = pkg.blob(raw)
        pkg.add(item.path, f"legacy-file/{entry['path_sha256']}/{digest}", digest, len(raw), received=board.received)
        if board.dataset == DIAGNOSTICS:
            diagnostics.append({"path": item.path, "league": item.league, "query_day": item.day.isoformat(),
                                "reported_season_year": board.season_year, "season_start": board.season_start.isoformat(),
                                "season_end": board.season_end.isoformat(), "fetched_at": board.received,
                                "event_observations": board.event_count, "query_day_coverage": "unavailable"})
            continue
        display_windows.extend({"path": item.path, **window} for window in board.display_windows)
        totals["member_bytes"] += len(raw)
        totals["files_with_events" if board.event_count else "empty_scoreboards"] += 1
        totals["event_observations"] += board.event_count
        totals["embedded_received_at" if board.received else "unknown_received_at"] += 1
        leagues[item.league] += 1
    datasets = [p.finish() for p in packages.values() if p.rows]
    catalog = output / "catalogs" / f"espn-{VERSION}.json"
    catalog_sha = history.persist(catalog, history.json_bytes({"datasets": datasets}))
    result = {"datasets": datasets, "catalog_sha256": catalog_sha, "fixed_index_sha256": INDEX_SHA,
              "source_cutoff_utc": CUTOFF.isoformat(), "selection_sha256": selection_sha,
              "candidates": len(rows), "rejected": rejected, "source_diagnostics": diagnostics,
              "display_windows_past_season_end": display_windows, "scoreboard_counts": totals, "by_league": leagues}
    history.persist(output / "evidence" / "stage.json", history.json_bytes(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registered", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = stage(args.registered, args.archive.absolute(), args.output)
    print(json.dumps({"selected": result["candidates"], "excluded": len(result["rejected"]),
                      "members": {d["dataset_id"]: d["files"] for d in result["datasets"]},
                      "catalog_sha256": result["catalog_sha256"]}))


if __name__ == "__main__":
    main()
