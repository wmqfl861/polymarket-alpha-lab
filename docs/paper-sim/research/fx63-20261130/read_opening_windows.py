"""Reconstruct the first 28 hours of W49 from the preweek schedule and stored receipts."""

import argparse
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture
from polymarket_alpha_lab.papersim import snapshots, sports_capture_windows, sports_focus_archive as archive
from polymarket_alpha_lab.papersim import store_psycopg


WEEK = date(2026, 11, 30)
CUTOFF = datetime.fromisoformat("2026-12-01T04:00:00+00:00")
CALENDAR = Path(__file__).resolve().parents[1] / "market-windows-20261128/schedule-2026-W49-preweek.json"
IDENTITY = ("fixture_id", "home_id", "away_id", "kickoff")


def inspect_window(league, doc, assessed, originals):
    reference, rows = originals.book(doc)
    details = {"slot_record_sha256": doc["slot_record_sha256"], "full_window_gaps": assessed["gaps"]}
    if reference is None:
        return details
    if assessed.get("book_sha256") != reference["sha256"]:
        raise ValueError("focus opening report book differs from assessed book")
    kickoff = archive.stamp(doc["kickoff"])
    received = archive.stamp(reference["received_at"])
    _, contracts = archive.focus.required_contracts(league, archive.contract_set(doc, originals)[0])
    missing = []
    for contract in contracts:
        result = archive.focus.assess_window(kickoff, doc["slot"], received, [contract], rows)
        if "missing_edge" in result["gaps"]:
            missing.append({"market_id": contract["id"], "kind": contract["kind"],
                            "line": contract.get("line"), "team_side": contract.get("team_side")})
    base = [c for c in contracts if c["kind"] == "match_winner" or (c["kind"] == "total" and c["line"] == 2.5)]
    expected = {"winner"} if league in operating_sports_capture.BASKETBALL else {"home", "draw", "away", "ou2.5"}
    base_gaps = set(archive.focus.assess_window(kickoff, doc["slot"], received, base, rows)["gaps"])
    if archive._base_seen(league, base) != expected:
        base_gaps.add("missing_edge")
    return details | {"book_sha256": reference["sha256"], "book_receipt_sha256": reference["receipt_sha256"],
                      "base_quote_gaps_before_unchanged_checks": sorted(base_gaps),
                      "contracts_missing_edges": missing}


def report(root):
    wire = CALENDAR.read_bytes()
    index = json.loads(wire)
    if index["week_start_utc"] != WEEK.isoformat():
        raise ValueError("unexpected preweek schedule")
    league_counts, incomplete = {}, []
    with closing(store_psycopg.connect_managed(root)) as conn:
        conn.read_only = True
        store = operating_sports_capture.MarketStore(conn)
        originals = archive.Originals(conn)
        for league in sorted(archive.focus.registration()[0]["focus_leagues"]):
            calendar = index["leagues"][league]
            if any(archive.stamp(ref["received_at"]).date() >= WEEK for ref in calendar["calendars"]):
                raise ValueError("calendar was not available before the week")
            schedule = archive.independent_schedule(originals, league, WEEK, calendar["calendars"])
            if len(schedule) != calendar["scheduled"]:
                raise ValueError("independent schedule does not match preweek index")
            elapsed = {k: g for k, g in schedule.items() if archive.stamp(g["kickoff"]) <= CUTOFF}
            slots = {k: {} for k in elapsed}
            namespace = (sports_capture_windows.NAMESPACE if league in euro_soccer_sources.LEAGUES
                         else operating_sports_capture.NAMESPACE)
            for doc in sports_capture_windows.week_records(store, namespace, [league], WEEK, include_receipts=True):
                key = tuple(doc[k] for k in IDENTITY)
                if key not in elapsed or snapshots.verify_snapshot(conn, doc["slot_record_sha256"])["fetched_at"] > CUTOFF:
                    continue
                if doc["slot"] in slots[key]:
                    raise ValueError("duplicate window for preweek fixture")
                slots[key][doc["slot"]] = doc
            fixtures = []
            for key, game in elapsed.items():
                fixture = archive.evaluate_fixture(league, game, slots[key], originals)
                fixtures.append(fixture)
                if fixture["complete"]:
                    continue
                incomplete.append({
                    "league": league, "fixture_id": game["fixture_id"], "kickoff": game["kickoff"],
                    "home": game["home_names"][0], "away": game["away_names"][0],
                    "windows": {name: inspect_window(league, doc, fixture["windows"][name], originals)
                                for name, doc in sorted(slots[key].items())},
                })
            summary = archive.focus.summarize_league(fixtures)
            league_counts[league] = {"elapsed": len(elapsed), "listed": summary["listed"],
                                     "complete": summary["complete_games"]}
    totals = {k: sum(row[k] for row in league_counts.values()) for k in ("elapsed", "listed", "complete")}
    return {"as_of": CUTOFF.isoformat(), "week_start": WEEK.isoformat(), "calendar_index_sha256": sha256(wire).hexdigest(),
            "league_counts": league_counts, "incomplete_fixtures": incomplete, "elapsed_listed_complete": totals,
            "complete_weeks_added": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.study_root), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))
