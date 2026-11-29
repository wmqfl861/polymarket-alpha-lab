"""Verify the four forward-only club registrations from retained first-party schedule and event bytes."""

from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlencode
from zipfile import ZipFile

from polymarket_alpha_lab.papersim import soccer_team_directory as registered

HERE = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def opponent(name):
    # For these references the existing same-team rule needs only exact names or the FC/FK designation.
    return " ".join(part for part in name.casefold().split() if part not in {"fc", "fk"})


def event_identities(event, manifest):
    require(event["seriesSlug"] == "uzb1-games" and any(
        str(row["id"]) == manifest["gamma_series_id"] and row["slug"] == "uzb1-games" for row in event["series"]
    ), "unexpected event series")
    require(any(str(tag["id"]) == manifest["gamma_league_tag_id"] and tag["slug"] == "uzb1" for tag in event["tags"]), "league tag")
    require(str(event["gameId"]).isdecimal() and str(event["id"]).isdecimal(), "invalid public event identity")
    sides = {row["ordering"]: row for row in event["teams"]}
    require(len(event["teams"]) == 2 and set(sides) == {"home", "away"}, "ordered teams")
    require(all(row["league"] == "uzb1" for row in sides.values()), "club competition")
    for field in ("id", "providerId"):
        ids = {str(row[field]) for row in sides.values()}
        require(len(ids) == 2 and all(x.isdecimal() and int(x) > 0 for x in ids), "distinct public club identities")
    return sides


def pages(manifest, wire):
    historical = {}
    for offset in range(0, 250, 25):
        key = f"gamma-official-tag-{offset}"
        params = {"series_id": manifest["gamma_series_id"], "tag_id": manifest["gamma_league_tag_id"], "closed": "true",
                  "order": "startTime", "ascending": "false", "limit": 25, "offset": offset, "include_markets": "false"}
        require(manifest["sources"][key]["url"] == "https://gamma-api.polymarket.com/events?" + urlencode(params), "historical query")
        page = wire[key]
        require(len(page) == 25, "unexpected retained page length")
        for event in page:
            if not re.fullmatch(r"uzb1-[a-z0-9]+-[a-z0-9]+-\d{4}-\d{2}-\d{2}", event["slug"]):
                continue
            event_identities(event, manifest)
            key = str(event["id"])
            if key in historical:
                require(historical[key] == event, "conflicting duplicate event")
            historical[key] = event
    require(len({row["gameId"] for row in historical.values()}) == len(historical), "duplicate root match")
    return historical.values()


def verify():
    manifest_bytes = (HERE / "sources.json").read_bytes()
    digest = sha256(manifest_bytes).hexdigest()
    require(digest == registered.UZBEK_EVIDENCE, "registration source digest")
    manifest = json.loads(manifest_bytes)
    threshold = datetime.fromisoformat(manifest["registered_at_utc"])
    require(threshold == registered.REGISTRATION_TIMES["uzb1"], "registration time")
    wire = {}
    with ZipFile(HERE / "originals.zip") as archive:
        accounted = set()
        for source, meta in manifest["sources"].items():
            content = archive.read(meta["sha256"])
            require(sha256(content).hexdigest() == meta["sha256"] and len(content) == meta["bytes"], "original changed")
            require(datetime.fromisoformat(meta["requested_at"]) <= datetime.fromisoformat(meta["received_at"]) <= threshold, "receipt time")
            wire[source] = json.loads(content)
            accounted.add(meta["sha256"])
            if "receipt_sha256" in meta:
                raw = archive.read(meta["receipt_sha256"])
                receipt = json.loads(raw)
                require(sha256(raw).hexdigest() == meta["receipt_sha256"], "receipt digest")
                require(receipt["body_sha256"] == meta["sha256"] and receipt["received_at"] == meta["received_at"], "receipt binding")
                require(receipt["requested_at"] == meta["requested_at"] and receipt["request"] ==
                        {"method": "GET", "url": meta["url"], "body": None}, "original request")
                accounted.add(meta["receipt_sha256"])
        require(len(archive.namelist()) == len(accounted) and set(archive.namelist()) == accounted, "original inventory")

    rows = wire["gamma-uzb1"]
    require(0 < len(rows) < 100 and wire["gamma-uzb1-last"] == [], "complete public club directory")
    clubs = {str(row["id"]): row for row in rows}
    require(len(clubs) == len(rows) and all(row["league"] == "uzb1" for row in rows), "duplicate or foreign club")
    directory = {}
    for local_id, entry in manifest["clubs"].items():
        items = clubs[local_id]
        require((items["name"], str(items["providerId"])) == (entry["gamma_name"], entry["provider_id"]), "club directory record")
        directory["uzb1", local_id] = registered.Club(
            entry["gamma_name"], entry["provider_id"], entry["fotmob_id"], entry["published_alias"], digest
        )
    require(directory == registered.UZBEK_CLUBS and len(directory) == 4, "runtime registration differs")

    calendar = wire["fotmob-season"]
    require(str(calendar["details"]["id"]) == manifest["fotmob_league_id"] and str(calendar["details"]["selectedSeason"]) == "2026", "independent calendar")
    matches = defaultdict(list)
    for game in calendar["fixtures"]["allMatches"]:
        if not game.get("isFriendly") and game["status"].get("utcTime"):
            matches[datetime.fromisoformat(game["status"]["utcTime"])].append(game)

    roots = pages(manifest, wire)
    # Use only the other team's independently matched normal name to decide which row is relevant.
    corroboration = defaultdict(dict)
    for event in roots:
        if str(event["id"]) in manifest["targets"]:
            continue
        sides = event_identities(event, manifest)
        when = datetime.fromisoformat(event["startTime"])
        for side, rival in (("home", "away"), ("away", "home")):
            team = sides[side]
            local_id = str(team["id"])
            if local_id not in manifest["clubs"]:
                continue
            official = [game for game in matches[when] if any(
                opponent(sides[rival]["name"]) == opponent(game[rival][field]) for field in ("shortName", "name")
            )]
            if len(official) != 1:
                continue
            [game] = official
            entry = directory["uzb1", local_id]
            require((str(team["providerId"]), team["name"]) == (entry.provider_id, entry.gamma_name), "historical market club")
            require((str(game[side]["id"]), game[side]["name"]) == (entry.fotmob_id, entry.published_alias), "conflicting previous fixture")
            corroboration[local_id][str(event["id"])] = (when.date(), str(sides[rival]["id"]), str(game["id"]))
    for local_id, entry in manifest["clubs"].items():
        examples = corroboration[local_id]
        require(set(examples) == set(entry["corroborating_root_events"]), "missing or unexpected corroboration")
        require(all(len(set(column)) >= 2 for column in zip(*examples.values())), "insufficient independent opponents or dates")

    future_games = {str(game[side]["id"]) for when, games in matches.items() if when > threshold
                    for game in games for side in ("home", "away")}
    require(all(club.fotmob_id in future_games for club in directory.values()), "missing future official schedule")
    for event_id, fixture_id in manifest["targets"].items():
        name = "gamma-target-" + event_id
        event = wire[name]
        when = datetime.fromisoformat(event["startTime"])
        require(str(event["id"]) == event_id and datetime.fromisoformat(manifest["sources"][name]["received_at"]) < when < threshold,
                "target receipt or start time")
        sides = event_identities(event, manifest)
        same_time = [game for game in matches[when] if str(game["id"]) == fixture_id]
        require(len(same_time) == 1, "target independent fixture")
        for side, team in sides.items():
            expected = directory["uzb1", str(team["id"])]
            require((str(team["providerId"]), team["name"]) == (expected.provider_id, expected.gamma_name), "target event club")
            official = same_time[0][side]
            require((str(official["id"]), official["name"]) == (expected.fotmob_id, expected.published_alias), "target schedule club")
    return {"clubs": len(directory), "distinct_historical_root_games": len(roots), "independent_comparisons": sum(map(len, corroboration.values())),
            "historical_target_fixtures": len(manifest["targets"]), "new_historical_windows": 0}


if __name__ == "__main__":
    print(json.dumps(verify(), sort_keys=True))
