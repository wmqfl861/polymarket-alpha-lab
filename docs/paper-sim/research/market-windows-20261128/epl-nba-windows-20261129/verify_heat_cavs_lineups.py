"""Repeat one NBA pregame lineup check using the archived ESPN receipts and selected fields."""
from argparse import ArgumentParser
from collections import Counter
from datetime import date, datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re


ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
SHA = re.compile("[0-9a-f]{64}")
GAME_ID = re.compile("[1-9][0-9]{0,15}")


def check(value, why):
    if not value:
        raise ValueError(why)


def stamp(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    check(value.utcoffset() == timedelta(0), "UTC required")
    return value


def hash_bytes(data):
    return sha256(data).hexdigest()


def positive(value):
    text = str(value)
    return text if GAME_ID.fullmatch(text) else None


def time_text(value):
    try:
        return stamp(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def extract_fields(body):
    header = body.get("header") or {}
    competitions = header.get("competitions") or []
    game = competitions[0] if len(competitions) == 1 else {}
    state = (game.get("status") or {}).get("type", {}).get("state")
    teams = [
        {"role": r.get("homeAway") if r.get("homeAway") in ("home", "away") else "other",
         "team_id": positive((r.get("team") or {}).get("id"))}
        for r in game.get("competitors", [])
    ]
    fields = {
        "identity": {"event_id": positive(header.get("id")), "competition_count": len(competitions),
                     "competition_id": positive(game.get("id")), "start": time_text(game.get("date")),
                     "state": state if state in ("pre", "in", "post") else "other", "competitors": teams}
    }
    sources = {"rosters": body.get("rosters") or [], "boxscore": (body.get("boxscore") or {}).get("players") or []}
    for name, groups in sources.items():
        fields[name] = []
        for group in groups:
            if name == "rosters":
                rows = group.get("roster") or group.get("athletes") or []
            else:
                rows = [player for stat in group.get("statistics", []) for player in stat.get("athletes", [])]
            starters = [positive((r.get("athlete") or {}).get("id")) for r in rows if r.get("starter") is True]
            fields[name].append({"team_id": positive((group.get("team") or {}).get("id")), "player_rows": len(rows),
                                 "with_starter_field": sum("starter" in r for r in rows),
                                 "starter_true_player_ids": starters})
    return fields


def confirmed_lineups(groups, expected, *, exact_rows=False):
    if len(groups) != 2 or {g["team_id"] for g in groups} != expected:
        return {}
    result = {}
    for group in groups:
        starters = group["starter_true_player_ids"]
        check(len(starters) <= group["with_starter_field"] <= group["player_rows"], "starter field counts")
        if any(positive(player) != player or player is None for player in starters):
            return {}
        if len(set(starters)) != 5 or (exact_rows and len(starters) != 5):
            return {}
        result[group["team_id"]] = sorted(set(starters))
    return result if len(set().union(*result.values())) == 10 else {}


def check_fields(fields, game):
    sides = {role: game[role]["id"] for role in ("home", "away")}
    ident = fields["identity"]
    teams = Counter((team["role"], team["team_id"]) for team in ident["competitors"])
    matched = (ident["event_id"] == ident["competition_id"] == game["game_id"]
               and ident["competition_count"] == 1 and ident["start"] is not None
               and stamp(ident["start"]) == stamp(game["start"]) and ident["state"] == "pre"
               and teams == Counter(sides.items()))
    confirmed = {}
    if matched:
        for label in ("rosters", "boxscore"):
            result = confirmed_lineups(fields[label], set(sides.values()))
            if result:
                confirmed[label] = result
    exact = bool(matched and confirmed_lineups(fields["rosters"], set(sides.values()), exact_rows=True))
    return matched, confirmed, exact


def check_receipt(text, reference, url):
    original = text.encode("utf8")
    check(hash_bytes(original) == reference, "original request receipt digest")
    row = json.loads(original)
    request = row["request"]
    canonical = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    namespace = "papersim/euro-soccer-study/v1"
    check(row["namespace"] == namespace and row["request_key"] == namespace+"/requests/"+hash_bytes(canonical),
          "request binding")
    check(request == {"method": "GET", "url": url, "body": None} and
          SHA.fullmatch(row["body_sha256"]) and stamp(row["requested_at"]) <= stamp(row["received_at"]),
          "public request and timing")
    return row


def schedule_fields(body, event_id):
    event, = (item for item in body["events"] if str(item["id"]) == event_id)
    comp, = event["competitions"]
    check(len(comp["competitors"]) == 2, "calendar sides")
    return {"event_id": str(event["id"]), "competition_id": str(comp["id"]),
            "teams": {r["homeAway"]: positive(r["team"]["id"]) for r in comp["competitors"]},
            "start": time_text(comp["date"])}


def source_outcome(counts):
    if counts["confirmed_either_structure"]:
        return "BOTH_TEAMS_CONFIRMED"
    if counts["matching_pregame"]:
        return "MATCHED_PREGAME_WITHOUT_TWO_COMPLETE_LINEUPS"
    if counts["receipts"]:
        return "NO_MATCHING_PREGAME_SUMMARY"
    return "NO_STUDY_RECEIPTS_IN_WINDOW"


def recompute(document, body_reader=None):
    game = document["game"]
    start, end, kickoff = [stamp(game[k]) for k in ("window_start_inclusive", "window_end_exclusive", "start")]
    check((kickoff-start, kickoff-end) == (timedelta(minutes=75), timedelta(minutes=30)), "registered window")
    check(end <= stamp(document["first_read_utc"]) <= stamp(document["second_read_utc"]), "ordered readbacks")
    check(all(SHA.fullmatch(document[k]) for k in ("first_read_sha256", "second_read_sha256")), "readback hashes")
    sides = {role: game[role]["id"] for role in ("home", "away")}
    check(len(set(sides.values())) == 2 and all(positive(i) == i and i for i in sides.values()), "distinct teams")
    fixture_id = game["game_id"]
    check(positive(fixture_id) == fixture_id and fixture_id, "game identifier")
    calendar = document["schedule"]
    scoreboard_day = date.fromisoformat(calendar["scoreboard_date"]).strftime("%Y%m%d")
    receipt = check_receipt(calendar["receipt_utf8"], calendar["receipt_sha256"],
                            ESPN+"scoreboard?dates="+scoreboard_day+"&limit=1000")
    check(receipt["body_sha256"] == calendar["body_sha256"] and
          stamp(receipt["received_at"]) == stamp(calendar["received_utc"]) <= start, "independent pre-window calendar")
    item = calendar["fixture_fields"]
    check((item["event_id"], item["competition_id"], item["teams"], stamp(item["start"])) ==
          (fixture_id, fixture_id, sides, kickoff), "archived calendar fixture")
    if body_reader:
        raw = body_reader(calendar["body_sha256"])
        check(hash_bytes(raw) == calendar["body_sha256"] and schedule_fields(json.loads(raw), fixture_id) == item,
              "calendar source bytes")
    projected = document["source_fields_by_body_sha256"]
    if body_reader:
        for digest, fields in projected.items():
            check(SHA.fullmatch(digest), "source body digest format")
            raw = body_reader(digest)
            check(hash_bytes(raw) == digest and extract_fields(json.loads(raw)) == fields, "summary source bytes")
    counts = dict(receipts=0, matching_pregame=0, confirmed_either_structure=0, confirmed_rosters=0,
                  confirmed_boxscore=0, rosters_with_exactly_ten_starter_rows=0)
    originals = {}
    ordered = []
    covered_minutes = set()
    first_confirmed = None
    exact_receipts = set()
    for ref in document["receipts"]:
        digest = ref["receipt_sha256"]
        check(digest not in originals, "duplicate receipt")
        entry = check_receipt(ref["receipt_utf8"], digest, ESPN+"summary?event="+fixture_id)
        body = entry["body_sha256"]
        when = stamp(entry["received_at"])
        check(start <= when < end, "within game window")
        matched, confirmed, exact = check_fields(projected[body], game)
        counts["receipts"] += 1
        counts["matching_pregame"] += matched
        counts["confirmed_rosters"] += "rosters" in confirmed
        counts["confirmed_boxscore"] += "boxscore" in confirmed
        counts["confirmed_either_structure"] += bool(confirmed)
        counts["rosters_with_exactly_ten_starter_rows"] += exact
        if exact:
            exact_receipts.add(digest)
        if confirmed and first_confirmed is None:
            first_confirmed = entry["received_at"]
        originals[digest] = (body, when)
        ordered.append((when, digest))
        covered_minutes.add(int((when-start).total_seconds())//60)
    check(ordered == sorted(ordered), "original receipt order")
    check({value[0] for value in originals.values()} == set(projected), "all projected bodies referenced")
    counts["distinct_bodies"] = len(projected)
    counts["minutes_with_receipts"] = len(covered_minutes)
    counts["missing_minutes"] = sorted(set(range(45))-covered_minutes)
    counts["first_confirmed_utc"] = first_confirmed
    indexes = [rh+" "+body for rh, (body, _) in originals.items()]
    counts["originals_index_sha256"] = hash_bytes("\n".join(indexes).encode())
    seal = document["formal_study_seal"]
    if seal is not None:
        source = seal["lineup_source"]
        rh = source["receipt_sha256"]
        check(rh in exact_receipts and originals[rh] == (source["sha256"], stamp(source["received_at"])),
              "formal lineup source link")
        book = seal["book_sha256"]
        check(SHA.fullmatch(seal["seal_sha256"]) and (book is None or SHA.fullmatch(book)) and
              isinstance(seal["complete"], bool) and seal["complete"] == bool(book and not seal["gaps"]) and
              start <= stamp(source["received_at"]) <= stamp(seal["received_utc"]) < end and
              stamp(seal["received_utc"]) <= stamp(seal["sealed_utc"]),
              "formal evidence status")
    return counts


def verify(document, body_reader=None):
    actual = recompute(document, body_reader)
    check(actual == document["window_result"], "independent readback counts")
    check(document["outcome"] == source_outcome(actual), "lineup outcome")
    return actual


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("artifact", nargs="?", type=Path,
                        default=Path(__file__).with_name("heat-cavaliers-lineup-window.json.gz"))
    parser.add_argument("--originals", type=Path, help="Directory of existing ESPN response bytes named by SHA-256")
    args = parser.parse_args()
    document = json.loads(gzip.decompress(args.artifact.read_bytes()))
    get_bytes = (lambda digest: (args.originals / digest).read_bytes()) if args.originals else None
    actual = verify(document, get_bytes)
    print(json.dumps({"game": document["game"]["game_id"], "source_result": document["outcome"],
                      "window_result": actual, "formal_study_seal": document["formal_study_seal"],
                      "original_response_bytes_checked": get_bytes is not None}, indent=2))


if __name__ == "__main__":
    main()
