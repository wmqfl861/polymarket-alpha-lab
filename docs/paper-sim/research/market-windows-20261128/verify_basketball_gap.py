"""Replay the 2026-11-29 basketball sampling interval and the three missed forward windows."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode

from verify_partial_week import ArchivedCalendars, check_equal, original, scheduled_keys
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import sports_capture_windows as windows
from polymarket_alpha_lab.papersim.euro_soccer_store import _NAMESPACE, _RECEIPT, _encode
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


HERE = Path(__file__).resolve().parent
UNIT = "pal-euro-soccer-study.service"


def read(name):
    return json.loads((HERE / name).read_bytes())


def digests_by_request(connection, request, start, end):
    source = _NAMESPACE + "/requests/" + sha256(_encode(request)).hexdigest()
    receipts = connection.execute(
        "SELECT content_sha256, content, fetched_at FROM papersim.snapshots "
        "WHERE kind=%s AND source=%s AND fetched_at >= %s AND fetched_at < %s "
        "ORDER BY fetched_at, content_sha256", (_RECEIPT, source, start, end),
    )
    for digest, wire, received in receipts:
        check_equal(sha256(bytes(wire)).hexdigest(), digest, "request receipt SHA-256")
        envelope = json.loads(bytes(wire))
        check_equal((envelope["request"], envelope["request_key"]), (request, source), "request identity")
        check_equal(datetime.fromisoformat(envelope["received_at"]), received, "receipt time")
        yield digest, envelope["body_sha256"]


def check_three_games(connection, facts):
    start = datetime.fromisoformat(facts["forward_window"]["start_inclusive"])
    end = datetime.fromisoformat(facts["forward_window"]["end_exclusive"])
    cutoff = datetime.fromisoformat(facts["cutoff_utc"])
    records = windows.week_records(capture.MarketStore(connection), capture.NAMESPACE,
                                  {"cbb", "cwbb"}, windows.week_start(start), include_receipts=True)
    for game in facts["affected_games"]:
        fixture = game["official_game"]
        tip = datetime.fromisoformat(game["kickoff_utc"])
        url = capture.ESPN + "/" + capture.ESPN_CODES[game["league"]] + "/summary?" + urlencode({"event": fixture})
        refs = list(digests_by_request(connection, capture._request(url, None),
                                      tip - timedelta(minutes=75), tip - timedelta(minutes=30)))
        digests = [receipt for receipt, body in refs]
        lineup = game["lineup_window"]
        aggregate = sha256("".join(value + "\n" for value in sorted(digests)).encode()).hexdigest()
        check_equal((len(refs), aggregate, digests[0], digests[-1]),
                    (lineup["request_receipts"], lineup["sorted_receipt_ids_sha256"],
                     lineup["first_receipt"], lineup["last_receipt"]), "complete lineup receipt set")
        matching = 0
        for receipt, body in refs:
            header = json.loads(original(connection, body))["header"]
            item, = header["competitions"]
            sides = {team["homeAway"]: str(team["team"]["id"]) for team in item["competitors"]}
            if (header["id"] == item["id"] == fixture and datetime.fromisoformat(item["date"]) == tip
                    and item["status"]["type"]["state"] == "pre"
                    and sides == {"home": game["home_id"], "away": game["away_id"]}):
                matching += 1
        check_equal(matching, lineup["same_fixture_pregame"], "official pregame team and time")

        count = 0
        for event in game["forward_market_event_ids"]:
            request = capture._request(capture.pm.GAMMA_EVENTS_URL + "/" + event, None)
            count += sum(1 for _ in digests_by_request(connection, request, start, end))
        check_equal(count, game["forward_market_receipts"], "incoming market details in the forward window")
        relevant = [row for row in records if row["league"] == game["league"]
                    and row["fixture_id"] in {fixture, "operating/" + game["inventory_id"]}
                    and datetime.fromisoformat(row["kickoff"]) == tip
                    and datetime.fromisoformat(row["received_at"]) <= cutoff]
        check_equal([row["slot"] for row in relevant], ["closing"], "registered and operating window seals")
        closed, = relevant
        expected = game["closing"]
        check_equal(tuple(closed[key] for key in ("slot_record_sha256", "received_at", "book_sha256")),
                    tuple(expected[key] for key in ("slot_record_sha256", "received_at", "book_sha256")), "closing seal")
        receipt = json.loads(original(connection, expected["book_receipt_sha256"]))
        check_equal(receipt["body_sha256"], closed["book_sha256"], "closing receipt body binding")
        check_equal(receipt["received_at"], closed["received_at"], "closing receipt time")
        tokens = sorted(token for contract in closed["contracts"] for token in contract["tokens"].values())
        request = capture._request(capture.pm.CLOB_BASE_URL + "/books", [{"token_id": token} for token in tokens])
        check_equal(receipt["request"], request, "closing book batch and complete requested direction set")
        original(connection, closed["book_sha256"])


def check_identity_groups(archive, league, week, inventory, expected, eligible, football, basketball):
    if not eligible:
        return
    games, _, missing = calendars.for_week(archive, week, football, basketball, leagues={league})
    check_equal(missing, {}, "independent daily schedule availability")
    same_league = [row for row in inventory if row["league"] == league]
    bound = calendars.bind_inventory(same_league, games, football, basketball)
    official = {windows.fixture_identity(capture.operating_identity(row)) for row in bound}
    categories = defaultdict(list)
    for game in games:
        key = windows.fixture_identity(game)
        if key not in eligible:
            continue
        if key in official:
            categories["bound_in_inventory"].append(game["fixture_id"])
            continue
        reversed_pair = False
        for row in same_league:
            if datetime.fromisoformat(row["kickoff"]) != key[-1]:
                continue
            def matches(side, target):
                return any(basketball._side_matches(row, side, name) for name in game[target + "_names"])
            if matches("home", "away") and matches("away", "home") and not matches("home", "home") and not matches("away", "away"):
                reversed_pair = True
                break
        category = "reverse_pair_unbound" if reversed_pair else "no_matching_inventory_evidence"
        categories[category].append(game["fixture_id"])
    check_equal({label: sorted(ids) for label, ids in categories.items()}, expected, "fixture identity groups")


def check_calendars(connection, facts, weekly, following, football, basketball):
    cutoff = datetime.fromisoformat(facts["cutoff_utc"])
    beginning = datetime.fromisoformat(facts["interval_start_utc"])
    projection = (HERE / "basketball-gap-inventory-20261129.jsonl").read_bytes()
    check_equal(sha256(projection).hexdigest(), facts["inventory_projection_sha256"], "inventory SHA-256")
    inventory = [json.loads(line) for line in projection.splitlines()]
    check_equal(len(inventory), facts["inventory_projection_rows"], "inventory size")
    if any(datetime.fromisoformat(row["first_seen"]) > datetime.fromisoformat(row["kickoff"]) - timedelta(minutes=75)
           for row in inventory):
        raise ValueError("inventory game appeared after lineup window opened")
    first_seen = {row["id"]: row["first_seen"] for row in inventory}
    for game in facts["affected_games"]:
        check_equal(first_seen[game["inventory_id"]], game["inventory_first_seen_utc"], "pre-window inventory discovery")
    for league, counts in facts["schedule"].items():
        entries = weekly["calendar_references_by_league"][league]
        old = ArchivedCalendars(connection, entries, cutoff)
        keys = scheduled_keys(old, league, date.fromisoformat(weekly["week_start_utc"]), entries, football, basketball)
        check_equal(len(keys), counts["scheduled"], "W48 " + league)
        # For this particular week no basketball game straddled either end of the interval.
        before = {key for key in keys if key[-1] <= beginning}
        after = {key for key in keys if key[-1] - timedelta(minutes=75) >= cutoff}
        eligible = {key for key in keys if key[-1] - timedelta(minutes=75) >= beginning and key[-1] <= cutoff}
        ids = [fixture for group in counts["eligible_fixture_ids"].values() for fixture in group]
        check_equal(sorted(ids), sorted(key[1] for key in eligible), "three fully elapsed windows")
        check_identity_groups(old, league, date.fromisoformat(weekly["week_start_utc"]), inventory,
                              counts["eligible_fixture_ids"], eligible, football, basketball)
        check_equal((len(before), len(eligible), len(after), len(keys)),
                    (counts["before_sampling_interval"], counts["fully_observed_interval"],
                     counts["after_cutoff"], len(before) + len(eligible) + len(after)), "week partition")
        next_row = following["leagues"][league]
        references = next_row["calendars"]
        next_cutoff = datetime.fromisoformat(following["profiles"]["operating"]["as_of_utc"])
        upcoming = ArchivedCalendars(connection, references, next_cutoff)
        next_keys = scheduled_keys(upcoming, league, date.fromisoformat(following["week_start_utc"]),
                                   references, football, basketball)
        check_equal((len(next_keys), sum(key[-1] - timedelta(minutes=75) < cutoff for key in next_keys)),
                    (counts["scheduled_next_week"], counts["elapsed_next_week"]), "W49 " + league)


def journal(since, until):
    raw = subprocess.check_output(["journalctl", "--user", "-u", UNIT, "--since", since, "--until", until,
                                  "--no-pager", "-o", "json"])
    for line in raw.splitlines():
        entry = json.loads(line)
        time = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC)
        yield entry, time


def check_journal(facts):
    expected = facts["pre_fix_timer_minutes"]
    observed = {key: dict.fromkeys(values, False) for key, values in expected.items()}
    for entry, when in journal("2026-11-28 23:59:00 UTC", "2026-11-29 00:11:59 UTC"):
        minute = when.isoformat(timespec="minutes")
        status = observed[minute]
        message = entry["MESSAGE"]
        if message.startswith("{"):
            data = json.loads(message)
            if "leagues" in data:
                status["norway_calendar_missing"] |= any(
                    row["league"] == "nor" and {"current_calendar_unavailable", "fixed_window_source_unavailable"} <= set(row["gaps"])
                    for row in data["leagues"]
                )
            elif "pending_or_already_sealed" in data or "saved" in data:
                status["operating_result"] = True
        else:
            status["europe_start"] |= message.startswith("Starting")
            status["europe_returncode_1"] |= "status=1/FAILURE" in message
            status["failed"] |= message.startswith("Failed")
            status["finished"] |= message.startswith("Finished")
    check_equal(observed, expected, "historical timer activations")
    by_activation = defaultdict(list)
    for entry, when in journal("2026-11-29 13:05:00 UTC", "2026-11-29 13:05:59 UTC"):
        if entry["MESSAGE"].startswith("{"):
            result = json.loads(entry["MESSAGE"])
            if result.get("scan") in {"european_research", "operating_market_windows"}:
                by_activation[entry["_SYSTEMD_INVOCATION_ID"]].append(result | {"returned_at_utc": when.isoformat()})
    check_equal(list(by_activation.values()), [facts["post_fix_natural_tick"]], "same natural activation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--journal", action="store_true", help="also read the retained research host's service journal")
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime_scripts))
    import basketball_feed
    import football_feed
    facts = read("basketball-gap-20261129.json")
    with closing(connect_managed(args.study_root)) as connection:
        connection.read_only = True
        check_calendars(connection, facts, read("coverage-2026-W48-intraday-20261129.json"),
                        read("schedule-2026-W49-preweek.json"), football_feed, basketball_feed)
        check_three_games(connection, facts)
    print("Basketball W48 and W49 calendars, three forward gaps, 135 pregame receipts and three closing books verified.")
    if args.journal:
        check_journal(facts)
        print("Eleven failed research activations and both exits from the natural 13:05 UTC tick verified.")


if __name__ == "__main__":
    main()
