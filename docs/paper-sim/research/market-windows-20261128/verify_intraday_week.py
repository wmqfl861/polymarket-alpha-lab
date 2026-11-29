"""Replay the W48 intraday coverage and compare the two sets of sealed calendar and market originals."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from polymarket_alpha_lab.papersim import euro_soccer_markets, euro_soccer_sources, operating_sports_capture, sports_capture_windows
from polymarket_alpha_lab.papersim.euro_soccer_store import ArchivedResponse
from polymarket_alpha_lab.papersim.football_evidence.public_data import _fee_rate
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from verify_partial_week import ArchivedCalendars, check_equal, check_fixture_index, original, scheduled_keys, window_counts

SNAPSHOT = Path(__file__).with_name("coverage-2026-W48-intraday-20261129.json")


def read_previous(comparison, name, snapshot=SNAPSHOT):
    filename = "path" if name == "sha256" else "proof"
    raw = snapshot.with_name(comparison[filename]).read_bytes()
    check_equal(sha256(raw).hexdigest(), comparison[name], "previous snapshot")
    return json.loads(raw)


def response(connection, receipt_hash):
    receipt = json.loads(original(connection, receipt_hash))
    body_hash = receipt["body_sha256"]
    body = original(connection, body_hash)
    received = datetime.fromisoformat(receipt["received_at"])
    if received < datetime.fromisoformat(receipt["requested_at"]):
        raise ValueError("Response predates its request")
    return ArchivedResponse(json.loads(body), received, body_hash, body, receipt_hash), receipt["request"]


def basketball_contract_gaps(connection, document, book, kickoff, feeds):
    """Rebuild the event family and its contract eligibility from the archived Gamma responses."""
    football, basketball = feeds
    event_refs = []
    for ref in document["references"]:
        if ref["receipt_sha256"] == book.receipt_sha256:
            break
        event_refs.append(ref)
    else:
        raise ValueError("Book receipt missing from captured event family")

    originals = ArchivedCalendars(connection, event_refs, book.received_at)
    listings = {str(item.payload["id"]): item.payload for item in originals.responses.values()}
    check_equal(len(listings), len(event_refs), "distinct basketball events")
    tagged = {event_id: {basketball.SPORT_TAG} for event_id in listings}
    fixtures, rejected = basketball._identities(
        listings, tagged, {document["league"]: {}}, kickoff, kickoff + timedelta(seconds=1)
    )
    check_equal((len(fixtures), rejected), (1, 0), "basketball event family")
    check_equal(fixtures[0]["league"], document["league"], "basketball event league")
    contracts, sources, gaps = operating_sports_capture._collect_contracts(fixtures[0], originals, football, basketball)
    check_equal(contracts, document["contracts"], "replayed basketball contracts")
    check_equal([source.receipt_sha256 for source in sources], [ref["receipt_sha256"] for ref in event_refs],
                "basketball event receipts")
    return gaps


def verify_new_window(connection, entry, document, feeds):
    for field in ("league", "fixture_id", "slot", "received_at", "book_sha256", "complete", "gaps"):
        check_equal(entry[field], document[field], field)
    book, request = response(connection, entry["book_receipt_sha256"])
    check_equal((book.sha256, book.received_at), (entry["book_sha256"], datetime.fromisoformat(entry["received_at"])), "book receipt")
    check_equal((request["method"], request["url"]), ("POST", operating_sports_capture.pm.CLOB_BASE_URL + "/books"), "book request")
    kickoff = datetime.fromisoformat(document["kickoff"])
    slot = entry["slot"]
    check_equal(sports_capture_windows.capture_window(kickoff, book.received_at), slot, "book window")
    terms = {}
    for receipt in entry["terms_receipt_sha256s"]:
        gamma, get = response(connection, receipt)
        if get["method"] != "GET" or gamma.received_at > book.received_at:
            raise ValueError("Invalid terms receipt")
        terms[gamma.sha256] = gamma, get

    if entry["league"] in euro_soccer_sources.LEAGUES:
        check_equal(set(terms) | {book.sha256}, set(document["gamma_and_book_sha256s"]), "European terms and book sources")
        listings = []
        for gamma, get in terms.values():
            [kind] = parse_qs(urlsplit(get["url"]).query)["sports_market_types"]
            for row in gamma.payload:
                listing = euro_soccer_markets._listing(
                    entry["league"], row, kind, book.received_at, kickoff + timedelta(seconds=1), gamma
                )
                if listing is not None:
                    listings.append(listing)

        calls = []
        def archived_book(url, body):
            check_equal((url, body), (request["url"], request["body"]), "requested European contracts")
            calls.append(True)
            return book

        fixture = document["markets"]["fixture"]
        board = euro_soccer_markets.observe_markets(
            entry["league"], fixture["home"], fixture["away"], kickoff, listings, archived_book,
            fixture_id=entry["fixture_id"]
        )
        check_equal(len(calls), 1, "European request count")
        check_equal(board, document["markets"], "replayed European families and terms")
        gaps = sorted(name + "/" + reason for name, family in board["families"].items() for reason in family["reasons"])
        check_equal((gaps, board["status"] == "complete" and not gaps), (entry["gaps"], entry["complete"]), "European completeness")
    else:
        contracts = document["contracts"]
        tokens = sorted(token for contract in contracts for token in contract["tokens"].values())
        check_equal(request["body"], [{"token_id": token} for token in tokens], "requested contracts")
        gaps = operating_sports_capture.validate_batch(contracts, book, kickoff, slot)
        if entry["league"] not in operating_sports_capture.FOOTBALL:
            gaps.update(basketball_contract_gaps(connection, document, book, kickoff, feeds))
        for contract in contracts:
            gamma, _ = terms[contract["gamma_sha256"]]
            markets = gamma.payload["markets"]
            [source] = [row for row in markets if str(row["id"]) == contract["market_id"]]
            rules = source.get("description")
            terms_hash = sha256(rules.encode()).hexdigest() if isinstance(rules, str) else None
            check_equal(terms_hash, contract["terms_sha256"], "operating terms")
            rate = _fee_rate(source)
            check_equal(rate, contract["fee_rate"], "operating fee rate")
            if not isinstance(rules, str) or not rules or rate is None:
                gaps.add("rules_or_fee_missing")
        check_equal((sorted(gaps), not gaps), (entry["gaps"], entry["complete"]), "operating book completeness")

    if slot == "lineup":
        teams, get = response(connection, entry["lineup_receipt_sha256"])
        check_equal(teams.sha256, document["lineup_sha256"], "lineup original")
        check_equal((get["method"], get["url"]), ("GET", euro_soccer_sources.match_url(document["fixture_id"])), "lineup request")
        check_equal(sports_capture_windows.capture_window(kickoff, teams.received_at), slot, "lineup time")
        general = teams.payload["general"]
        check_equal((str(general["matchId"]), datetime.fromisoformat(general["matchTimeUTCDate"])),
                    (entry["fixture_id"], kickoff), "pregame fixture")
        check_equal((general["started"], general["finished"]), (False, False), "pregame status")
        data = teams.payload["content"]["lineup"]
        if data["lineupType"] not in ("confirmed", "standard") or data.get("source") == "lastStartingLineups":
            raise ValueError("Starting lineup was not confirmed")

        ids = []
        for side in ("home", "away"):
            group = data[side + "Team"]
            check_equal(str(group["id"]), document[side + "_id"], "starting team")
            check_equal(len(group["starters"]), 11, "starting players")
            ids.extend(str(player["id"]) for player in group["starters"])
        check_equal(len(set(ids)), 22, "distinct starting players")


def schedule(connection, league, week, refs, cutoff, feeds):
    calendars = ArchivedCalendars(connection, refs, cutoff)
    return scheduled_keys(calendars, league, week, refs, *feeds)


def schedule_key(change, version):
    row = change[version]
    return change["league"], change["fixture_id"], row["home_id"], row["away_id"], datetime.fromisoformat(row["kickoff"])


def verify_schedule_revision(connection, change, version, entries):
    row = change[version]
    if row["receipt_sha256"] not in {entry["receipt_sha256"] for entry in entries}:
        raise ValueError("Revision receipt is outside the official schedule")
    fixture = schedule_key(change, version)
    board, _ = response(connection, row["receipt_sha256"])
    [event] = [event for event in board.payload["events"] if event["id"] == change["fixture_id"]]
    [game] = event["competitions"]
    sides = {team["homeAway"]: team["id"] for team in game["competitors"]}
    check_equal((game["id"], sides["home"], sides["away"], datetime.fromisoformat(game["date"])), fixture[1:], "basketball revision")
    check_equal(game["status"]["type"]["name"], row["status"], "basketball status")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT,
                        help="Archived intraday report to verify against its original inputs")
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime_scripts.resolve(strict=True)))
    import basketball_feed
    import football_feed

    report = json.loads(args.snapshot.read_bytes())
    compared = report["compared_table"]
    prior = read_previous(compared, "sha256", args.snapshot)
    prior_proof = read_previous(compared, "proof_sha256", args.snapshot)
    check_equal(compared["cutoffs"], prior_proof["cutoffs"], "previous cutoffs")
    leagues = sorted(set(euro_soccer_sources.LEAGUES) | set(operating_sports_capture.SCOPE))
    check_equal(sorted(report["leagues"]), leagues, "registered league scope")
    check_equal(sorted(report["calendar_references_by_league"]), leagues, "registered schedule scope")
    week = date.fromisoformat(report["week_start_utc"])
    lineups, books, calendar_bodies, calendar_receipts, windows = set(), set(), set(), set(), set()
    new = {e["slot_record_sha256"]: e for e in report["new_windows"]}
    check_equal(len(new), len(report["new_windows"]), "distinct slot receipts")
    check_equal(len({e["book_receipt_sha256"] for e in new.values()}), len(new), "distinct book requests")
    verified_new = set()
    totals = {"leagues": len(leagues), "scheduled": 0, "all_three_complete": 0,
              "books_received": Counter(), "same_batch_complete": Counter()}
    with closing(connect_managed(args.study_root)) as connection:
        connection.read_only = True
        store = operating_sports_capture.MarketStore(connection)
        for league in leagues:
            european = league in euro_soccer_sources.LEAGUES
            profile = "european" if european else "operating"
            before = datetime.fromisoformat(compared["cutoffs"][profile])
            cutoff = datetime.fromisoformat(report["cutoffs"][profile])
            refs = report["calendar_references_by_league"][league]
            previous_refs = prior_proof["calendar_references_by_league"][league]
            feeds = football_feed, basketball_feed
            scheduled = schedule(connection, league, week, refs, cutoff, feeds)
            previous = schedule(connection, league, week, previous_refs, before, feeds)
            changes = [row for row in report["changed_schedules"] if row["league"] == league]
            for version, actual, entries in (("current", scheduled - previous, refs), ("earlier", previous - scheduled, previous_refs)):
                check_equal(actual, {schedule_key(row, version) for row in changes}, "schedule changes")
                for row in changes:
                    verify_schedule_revision(connection, row, version, entries)
            check_equal(len(previous), prior["leagues"][league]["scheduled"], "previous schedule")
            current = report["leagues"][league]
            counts = window_counts(store, connection, league, scheduled, cutoff, books)
            for field, actual in counts.items():
                check_equal(actual, current[field], field)
            for slot, (end, _) in sports_capture_windows.LEAD_MINUTES.items():
                elapsed = sum(cutoff >= key[-1] - timedelta(minutes=end) for key in scheduled)
                check_equal(elapsed, current["window_elapsed"][slot], "elapsed windows")
            indexed = set()
            check_fixture_index(store, connection, league, week, scheduled, cutoff, counts, indexed)
            check_equal(len(indexed), current["indexed_windows"], "league window count")
            digest = sha256("".join(key + "\n" for key in sorted(indexed)).encode()).hexdigest()
            check_equal(digest, current["sorted_window_receipts_sha256"], "league receipt digest")
            if windows.intersection(indexed):
                raise ValueError("Sealed window duplicated across leagues")
            windows.update(indexed)
            for key in indexed:
                document = json.loads(original(connection, key))["document"]
                if (european or league in operating_sports_capture.FOOTBALL) and document["slot"] == "lineup":
                    lineup = document["lineup_sha256"]
                    original(connection, lineup)
                    lineups.add(lineup)
                if datetime.fromisoformat(document["received_at"]) > before:
                    verify_new_window(connection, new[key], document, feeds)
                    verified_new.add(key)
            calendar_bodies.update(ref["sha256"] for ref in refs)
            calendar_receipts.update(ref["receipt_sha256"] for ref in refs)
            for name in ("books_received", "same_batch_complete"):
                totals[name].update(counts[name])
            for name in ("scheduled", "all_three_complete"):
                totals[name] += counts[name]

    check_equal(verified_new, set(new), "new indexed windows")
    check_equal(totals, report["totals_with_known_denominator"], "table totals")
    for values, field in ((books, "distinct_matched_window_books_rehashed"), (lineups, "distinct_lineup_body_hashes_rehashed_football"),
                          (windows, "indexed_windows"), (calendar_receipts, "distinct_calendar_receipt_hashes"),
                          (calendar_bodies, "distinct_calendar_body_hashes")):
        check_equal(len(values), report[field], field)
    print(f"{len(leagues)} leagues, {totals['scheduled']} scheduled games, {len(windows)} indexed windows, "
          f"{len(books)} distinct books, {len(calendar_receipts)} calendar receipts")
    print(f"{len(verified_new)} new single-batch windows, {sum(e['slot'] == 'lineup' for e in new.values())} new lineups, "
          f"{len(report['changed_schedules'])} revised schedules, {totals['all_three_complete']} games complete at all three times")


if __name__ == "__main__":
    main()
