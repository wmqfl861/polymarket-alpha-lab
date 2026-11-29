"""Independently rederive the five forward-only club identities from the retained original bytes."""
import json
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile

from polymarket_alpha_lab.papersim.soccer_team_directory import CLUBS, REGISTERED_AT

EVIDENCE = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/market-windows-20261128/cup-club-identities"
SCOPES = ("ucl", "uel", "sea", "fl1")
SIDES = ("home", "away")
DIRECTORY = "https://gamma-api.polymarket.com/teams?"
LEAGUES = {"ucl": "42", "uel": "73"}


def source_url(name, offset, leagues=SCOPES):
    return DIRECTORY + urlencode([("league", league) for league in leagues]
                                 + [("name", name), ("limit", 100), ("offset", offset)])


def checked_rows(raw, terminal, name, current):
    assert isinstance(raw, list) and 0 < len(raw) < 100 and terminal == []
    assert all(isinstance(r, dict) and r["league"] in SCOPES and r["name"] == name
               and type(r["id"]) is int and r["id"] > 0 and type(r["providerId"]) is int
               and r["providerId"] > 0 for r in raw)
    assert len({r["id"] for r in raw}) == len({r["league"] for r in raw}) == len(raw)
    assert {r["providerId"] for r in raw} == {current["providerId"]}
    anchor, = [r for r in raw if r["league"] == current["league"]]
    assert anchor["id"] == current["id"]
    return {r["alias"] for r in raw if r["league"] != current["league"] and r.get("alias")}


def verify():
    if not __debug__:
        raise RuntimeError("run club identity verification in normal Python mode")
    index = json.loads((EVIDENCE / "manifest.json").read_bytes())
    assert tuple(index["scope"]) == SCOPES and datetime.fromisoformat(index["registered_utc"]) == REGISTERED_AT
    archive = EVIDENCE / "originals.zip"
    assert sha256(archive.read_bytes()).hexdigest() == index["archive_sha256"]
    result, future_games = {}, set()
    with ZipFile(archive) as z:
        names = z.namelist()
        assert len(names) == index["archived_originals"] == len(set(names))
        verified = {}
        for filename in names:
            b = z.read(filename)
            assert filename == sha256(b).hexdigest() + ".json"
            verified[filename[:-5]] = json.loads(b)
        def read(h):
            return verified[h]
        for record in index["links"]:
            cup, side = record["league"], record["registered_side"]
            assert cup in LEAGUES and side in SIDES
            fields = {key: read(value["value_sha256"]) for key, value in record["gamma_field_bytes"].items()}
            assert record["gamma_event"]["url"] == "https://gamma-api.polymarket.com/events/" + str(fields["id"])
            assert fields["slug"].startswith(cup + "-")
            kickoff = datetime.fromisoformat(fields["startTime"])
            assert kickoff == datetime.fromisoformat(record["match_utc"])
            assert len(fields["teams"]) == 2
            teams = {team["ordering"]: team for team in fields["teams"]}
            assert set(teams) == set(SIDES) and len({t["providerId"] for t in teams.values()}) == 2
            assert len({t["id"] for t in teams.values()}) == 2
            aliases = {}
            for pos, current in teams.items():
                name = current["name"]
                source = record["catalogue"][pos]
                first, last = source["first"], source["last"]
                raw = read(first["body_sha256"])
                assert current["league"] == cup and first["url"] == source_url(name, 0)
                assert last["url"] == source_url(name, len(raw))
                first_at = datetime.fromisoformat(first["received_utc"])
                last_at = datetime.fromisoformat(last["received_utc"])
                assert datetime.fromisoformat(first["requested_utc"]) <= first_at
                assert datetime.fromisoformat(last["requested_utc"]) <= last_at <= REGISTERED_AT
                assert timedelta(0) <= last_at - first_at <= timedelta(minutes=2)
                aliases[pos] = checked_rows(raw, read(last["body_sha256"]), name, current)
            cal = index["leagues"][cup]
            meta, data = read(cal["receipt_sha256"]), read(cal["sha256"])
            assert meta["body_sha256"] == cal["sha256"] and meta["received_at"] == cal["received_at"]
            assert meta["request"]["method"] == "GET" and meta["request"]["body"] is None
            assert str(data["details"]["id"]) == LEAGUES[cup] and data["details"]["selectedSeason"] == "2026/2027"
            assert datetime.fromisoformat(cal["received_at"]) <= REGISTERED_AT
            games = data["fixtures"]["allMatches"]
            scheduled, = [g for g in games if str(g["id"]) == record["fotmob_fixture_id"]]
            target = scheduled[side]
            def display_names(team):
                return {team[k] for k in ("name", "shortName", "longName") if team.get(k)}
            alias, = aliases[side] & display_names(target)
            other = "away" if side == "home" else "home"
            companion = teams[other]
            companion_labels = aliases[other] | {s for s in (companion["name"], companion.get("alias")) if s}
            # The unmodified primary matcher already handles the standalone "FC" prefix in these pre-existing cases.
            companion_labels |= {s.removeprefix("FC ") for s in companion_labels}
            if supplemental := record.get("companion_directory"):
                rows = read(supplemental["sha256"])
                extra, = rows
                tail = supplemental["terminal"]
                assert supplemental["url"] == source_url(companion["name"], 0, ("bun",))
                assert tail["url"] == source_url(companion["name"], 1, ("bun",)) and read(tail["sha256"]) == []
                assert datetime.fromisoformat(supplemental["received"]) <= datetime.fromisoformat(tail["received"]) <= REGISTERED_AT
                assert extra["league"] == "bun" and extra["name"] == companion["name"]
                assert extra["providerId"] == companion["providerId"]
                companion_labels.add(extra["alias"])
            matches = [g for g in games if datetime.fromisoformat(g["status"]["utcTime"]) == kickoff
                       and alias in display_names(g[side]) and companion_labels & display_names(g[other])
                       and alias not in display_names(g[other]) and not companion_labels & display_names(g[side])]
            assert len(matches) == 1 and matches[0]["id"] == scheduled["id"] and not scheduled.get("isFriendly")
            current = teams[side]
            key = (cup, str(current["id"]))
            assert key not in result
            result[key] = (current["name"], str(current["providerId"]), str(target["id"]), alias,
                           record["catalogue"][side]["first"]["body_sha256"])
            # This additional calendar entry was still in the future when the alias was registered.
            expected = record["previously_scheduled"]
            upcoming, = [g for g in games if str(g["id"]) == expected["fixture_id"]]
            state = upcoming["status"]
            assert datetime.fromisoformat(state["utcTime"]) == datetime.fromisoformat(expected["kickoff"]) > REGISTERED_AT
            assert not any(state.get(k) for k in ("started", "finished", "cancelled", "scoreStr"))
            assert str(upcoming[expected["side"]]["id"]) == str(target["id"])
            assert alias == expected["recorded_name"] and alias in display_names(upcoming[expected["side"]])
            future_games.add(expected["fixture_id"])
    assert result == CLUBS and len(future_games) == len(result)
    return {"verified_clubs": len(result), "ordered_historical_identity_comparisons": len(index["links"]),
            "as_yet_unplayed_calendar_examples": len(future_games), "originals": len(names),
            "new_scheduled_window_observations": 0, "additional_http_at_capture": 0}


if __name__ == "__main__":
    print(json.dumps(verify(), sort_keys=True))
