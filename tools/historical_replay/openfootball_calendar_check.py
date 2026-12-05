"""Compare a retained 24-hour market fixture list with pinned, as-of center calendars."""

import argparse
from collections import Counter
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim.football_admission.inputs import team_key
from tools.historical_replay.calendar_snapshot import OPENLIGADB_SEASONS
from tools.historical_replay.shared_history_reader import HistoryReader


OPENFOOTBALL = (
    "peer-openfootball-history", "git-e6744429ee39-65dabb82a8e4",
    "8e9877b48ca004697f21c466478f446d79560a8f775ea011bdf3c829c471deed",
)
OPENFOOTBALL_NATIVE = (
    "peer-openfootball-native-football-json", "source-f3c8128ba5ff0253fa84",
    "9b0e06aa69a649f6037376bfb0d8a67749761a7096a99340fe4225d96ef787c5",
)
OPENLIGADB = (
    "peer-openligadb-epl", "source-00576d64d99491634fdd",
    "77782a4113a8d07c864593a22f6653c918233a18554bdfdeb3e89005e155c55c",
)
EPL_UTC_PATH = (
    "versions/b8b95a74468c081c2b9c6779b8c0aeb05d5c4c4d191c456b610bb2a9441a73b1/"
    "getmatchdata/pl/2026.json"
)
LEAGUES = {
    "epl": ("Europe/London", OPENFOOTBALL, "2026-27/en.1.json"),
    "elc": ("Europe/London", OPENFOOTBALL_NATIVE, "2026-27/en.2.json"),
    "lal": ("Europe/Madrid", OPENFOOTBALL, "2026-27/es.1.json"),
    "sea": ("Europe/Rome", OPENFOOTBALL, "2026-27/it.1.json"),
    "bun": ("Europe/Berlin", OPENFOOTBALL, "2026-27/de.1.json"),
    "fl1": ("Europe/Paris", OPENFOOTBALL, "2026-27/fr.1.json"),
    "ere": ("Europe/Amsterdam", OPENFOOTBALL_NATIVE, "2026-27/nl.1.json"),
}


def instant(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("An explicit UTC offset is required")
    return stamp.astimezone(UTC)


def window_fixtures(scan):
    start, end = instant(scan["as_of_beijing"]), instant(scan["end_beijing"])
    if end - start != timedelta(days=1):
        raise ValueError("Expected an exact 24-hour market window")
    rows = []
    seen = set()
    for row in scan["fixtures"]:
        if row["league"] not in LEAGUES or row["sport"] != "football":
            continue
        if not start <= instant(row["kickoff_beijing"]) < end:
            continue
        fixture_id = row["registered_fixture"]
        if not fixture_id or fixture_id in seen:
            raise ValueError("Expected a distinct registered fixture for each market match")
        seen.add(fixture_id)
        rows.append(row)
    return start.isoformat(), end.isoformat(), rows


def _openligadb_team_name(team, eredivisie):
    # Round 39's Eredivisie registration maps Twente to the market's FC Twente.
    # Both sealed 2026 calendars give this full name and short name to club 8990.
    name = team["teamName"]
    if (eredivisie and type(team.get("teamId")) is int and team["teamId"] == 8990
            and name == "FC Twente Enschede" and team.get("shortName") == "Twente"):
        return "FC Twente"
    return name


def calendar_rows(body, *, openligadb=False):
    raw = json.loads(body)
    if not openligadb:
        return [
            (row["team1"], row["team2"], row.get("date"), row.get("time"), row.get("status"))
            for row in raw["matches"]
        ]
    rows = []
    season = OPENLIGADB_SEASONS["ere"]
    for row in raw:
        # OpenLigaDB's local timestamp alone cannot certify UTC.
        utc = row.get("matchDateTimeUTC")
        timestamp = instant(utc) if utc else None
        day = timestamp.date().isoformat() if timestamp else None
        clock = timestamp.timetz().isoformat() if timestamp else None
        status = "finished" if row["matchIsFinished"] else "not_finished"
        eredivisie = (row.get("leagueShortcut"), row.get("leagueId"), str(row.get("leagueSeason"))) == (
            season.shortcut, season.league_id, str(season.year))
        rows.append((_openligadb_team_name(row["team1"], eredivisie),
                     _openligadb_team_name(row["team2"], eredivisie), day, clock, status))
    return rows


def club_name(value):
    normalized = team_key(value.casefold().replace("f.c.", "fc")) if isinstance(value, str) else ""
    # The retained scan32/scan33 club tables register the short and long names for both clubs.
    return {"real racing club santander": "racing santander", "tsg hoffenheim": "hoffenheim"}.get(normalized, normalized)


def check_fixture(fixture, calendar, zone):
    kickoff = instant(fixture["kickoff_beijing"])
    home, away = club_name(fixture["home"]), club_name(fixture["away"])
    local_day = kickoff.astimezone(zone).date()
    matches, reversed_matches = [], []
    for row in calendar:
        first, second, day, _, _ = row
        if not day or abs((date.fromisoformat(day) - local_day).days) > 14:
            continue
        pair = club_name(first), club_name(second)
        if pair == (home, away) and all(pair):
            matches.append(row)
        elif pair == (away, home) and all(pair):
            reversed_matches.append(row)
    if len(matches) != 1:
        reason = "ambiguous_pair" if matches else ("reversed_pair" if reversed_matches else "unmatched_pair")
        return {"identity": reason, "clock": "not_checked", "date": "not_checked"}
    _, _, day, clock, status = matches[0]
    answer = {
        "identity": "same_home_away", "date": "same_day" if day == local_day.isoformat() else "different_day",
        "source_date": day, "source_time": clock, "source_status": status,
    }
    if status and status not in ("not_finished", "scheduled"):
        return {**answer, "clock": "source_status_requires_review"}
    if not clock:
        return {**answer, "clock": "missing_time"}
    try:
        source = datetime.fromisoformat(f"{day}T{clock}")
    except ValueError:
        return {**answer, "clock": "unrecognized_time"}
    if source.utcoffset() is None:
        # Local wall-clock agreement is a diagnostic only, never exact UTC evidence.
        wall_diff = source - kickoff.astimezone(zone).replace(tzinfo=None)
        return {**answer, "clock": "unspecified_timezone",
                "league_local_assumption_delta_minutes": wall_diff.total_seconds() / 60}
    delta = (source - kickoff).total_seconds() / 60
    return {**answer, "clock": "exact" if delta == 0 else "different_time",
            "source_minus_market_minutes": delta}


def pinned_calendars(reader, cutoff):
    listings = {row["manifest_sha256"]: row for row in reader.request("list", as_of=cutoff)["entries"]}
    sources = {"openligadb:epl": (OPENLIGADB, EPL_UTC_PATH)}
    for league, (_, pin, path) in LEAGUES.items():
        sources[f"openfootball:{league}"] = pin, path
    calendars, evidence = {}, {}
    for pin in dict.fromkeys(pin for pin, _ in sources.values()):
        dataset, version, expected = pin
        listed = listings[expected]
        if (listed["dataset_id"], listed["version"]) != (dataset, version) or instant(listed["published_at"]) > instant(cutoff):
            raise ValueError("Pinned center publication was not available at the market cutoff")
        manifest = reader.manifest(*pin, as_of=cutoff)
        files = {f["path"]: f for f in manifest["files"]}
        selected = {key: files[path] for key, (source, path) in sources.items() if source == pin}
        bodies = reader.read(manifest, selected.values(), as_of=cutoff)
        for key, member in selected.items():
            path = member["path"]
            calendars[key] = calendar_rows(bodies[path], openligadb=pin == OPENLIGADB)
            evidence[key] = {
                "dataset": dataset, "version": version, "manifest_sha256": expected,
                "batch_id": listed["batch_id"], "center_published_at": listed["published_at"],
                **{field: member[field] for field in ("path", "bytes", "sha256", "source_published_at", "publisher_received_at")},
            }
    return calendars, evidence


def report(scan, reader):
    start, end, fixtures = window_fixtures(scan)
    calendars, evidence = pinned_calendars(reader, start)
    rows = []
    for fixture in fixtures:
        league = fixture["league"]
        zone = ZoneInfo(LEAGUES[league][0])
        entry = {k: fixture[k] for k in ("registered_fixture", "league", "home", "away", "kickoff_beijing")}
        entry["openfootball"] = check_fixture(fixture, calendars[f"openfootball:{league}"], zone)
        if league == "epl":
            entry["openligadb"] = check_fixture(fixture, calendars["openligadb:epl"], zone)
        rows.append(entry)
    counts = {}
    for source in calendars:
        publisher, league = source.split(":")
        checks = [r[publisher] for r in rows if r["league"] == league]
        counts[source] = {
            "market_fixtures": len(checks),
            **{key: dict(Counter(c[key] for c in checks)) for key in ("identity", "date", "clock")},
            "unverified_wall_time_agrees": sum(c.get("league_local_assumption_delta_minutes") == 0 for c in checks),
        }
    return {"start_utc": start, "end_utc_exclusive": end, "market_source": scan["source"],
            "markets": len(rows), "sources": evidence, "counts": counts, "fixtures": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-scan", type=Path, required=True)
    parser.add_argument("--market-sha256", required=True)
    args = parser.parse_args()
    raw = args.market_scan.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != args.market_sha256:
        parser.error("Market scan differs from the specified SHA-256")
    result = report(json.loads(raw), HistoryReader())
    print(json.dumps({"market_sha256": digest, **result}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
