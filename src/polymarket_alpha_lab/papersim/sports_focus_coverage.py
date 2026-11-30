"""Assess received, single-request books for the preregistered FX-63 markets."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
from importlib.resources import files

from .adapters import polymarket as pm
from .sports_capture_windows import capture_window

FIRST_WEEK = "2026-11-30"
GAPS = ("missing_edge", "stale", "invalid")


@lru_cache(maxsize=1)
def registration():
    raw = files(__package__).joinpath("fx63_admission_scopes.json").read_bytes()
    data = json.loads(raw)
    focus = (
        set(data["independent_research_leagues"]) | set(data["table_active_football_leagues"]) | {"bkbbl", "nba"}
    )
    if focus != set(data["focus_leagues"]):
        raise ValueError("focus_league_registration_invalid")
    return data, sha256(raw).hexdigest()


def required_contracts(league, contracts):
    """Base markets must be offered. Other admitted lines count only where they are actually listed."""
    policy, _ = registration()
    soccer = league not in {"nba", "bkbbl"} and league in (
        policy["table_active_football_leagues"] + policy["independent_research_leagues"]
    )
    approved = {
        (s["market_kind"], float(s["line"]) if s["line"] else None, s["team_side"])
        for s in policy["active_scopes"]
        if s["league"] == league
    }
    nba = {kind for families in policy["nba_families"].values() for kind in families}
    base = {"home", "away", "draw", "ou2.5"} if soccer else {"winner"}
    seen = Counter()
    selected = []
    for contract in contracts:
        kind, line, side = contract["kind"], contract.get("line"), contract.get("team_side")
        directions = set(contract["directions"])
        if kind == "match_winner":
            if soccer:
                seen.update(directions & {"home", "draw", "away"})
            elif directions == {"away", "home"}:
                seen["winner"] += 1
        elif soccer and kind == "total" and line == 2.5:
            if directions == {"over", "under"}:
                seen["ou2.5"] += 1
        elif not soccer and kind in {"total", "spread"}:
            if contract.get("overtime_included") != "verified":
                continue
        elif (kind, line, side) not in approved and not (league == "nba" and kind in nba):
            continue
        selected.append(contract)
    gaps = set()
    if any(seen[leg] == 0 for leg in base):
        gaps.add("missing_edge")
    if any(seen[leg] > 1 for leg in base):
        gaps.add("invalid")
    return gaps, selected


def quote_signature(raw):
    """Match the actual levels and the exchange's book identity across independent receipts."""
    if not isinstance(raw, dict) or not isinstance(raw.get("hash"), str) or not raw["hash"]:
        return None
    return sha256(
        json.dumps(
            [raw.get(k) for k in ("asset_id", "market", "hash", "bids", "asks")],
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    ).hexdigest()


def assess_window(kickoff, slot, received, contracts, rows, earlier=()):
    """Earlier originals can prove an old unchanged book; their prices never enter the batch."""
    if capture_window(kickoff, received) != slot or not isinstance(rows, list):
        return {"complete": False, "gaps": ["invalid"], "old_quotes": []}
    by_token = defaultdict(list)
    for row in rows:
        if isinstance(row, dict):
            by_token[row.get("asset_id")].append(row)
    reasons, old = set(), []
    tokens = set()
    for contract in contracts:
        valid = contract.get("terms_valid") is True
        if not valid:
            reasons.add("invalid")
        for token in contract["tokens"]:
            if token in tokens:
                reasons.add("invalid")
            tokens.add(token)
            matches = by_token[token]
            if not matches:
                reasons.add("missing_edge")
                continue
            if len(matches) != 1 or matches[0].get("market") != contract["condition"]:
                reasons.add("invalid")
                continue
            raw = matches[0]
            try:
                book = pm._parse_order_book(token, raw)
            except (ValueError, TypeError, pm._MarketRejected):
                reasons.add("invalid")
                continue
            at = book.book_observed_at
            if at is None or at > received:
                reasons.add("invalid")
                continue
            if not book.best_bid or not book.best_ask or book.best_bid.size <= 0 or book.best_ask.size <= 0:
                reasons.add("missing_edge")
            elif book.best_bid.price >= book.best_ask.price:
                reasons.add("invalid")
            if received - at > timedelta(minutes=5):
                signature = quote_signature(raw)
                # One observation must first have seen the exact quoted version while it was fresh.
                # Later observations for this token/condition must not contradict that version.
                history = [
                    r
                    for r in earlier
                    if r["token"] == token
                    and r["condition"] == contract["condition"]
                    and at <= datetime.fromisoformat(r["received_at"]) < received
                ]
                fresh_match = [
                    r
                    for r in history
                    if r["signature"] == signature
                    and signature
                    and r["quote_at"] == at.isoformat()
                    and datetime.fromisoformat(r["received_at"]) - at <= timedelta(minutes=5)
                ]
                contradictions = [
                    r
                    for r in history
                    if r["signature"] != signature and r["quote_at"] and datetime.fromisoformat(r["quote_at"]) > at
                ]
                cause = (
                    "older_than_known_update"
                    if contradictions
                    else "same_exchange_book"
                    if fresh_match
                    else "unproved"
                )
                if cause != "same_exchange_book":
                    reasons.add("stale")
                old.append(
                    {
                        "token": token,
                        "condition": contract["condition"],
                        "age_seconds": (received - at).total_seconds(),
                        "quote_at": at.isoformat(),
                        "classification": cause,
                        "supporting_receipts": sorted({r["receipt"] for r in (contradictions or fresh_match)}),
                    }
                )
    if not tokens:
        reasons.add("missing_edge")
    return {"complete": not reasons, "gaps": sorted(reasons), "old_quotes": old}


def summarize_fixture(league, listing, lineup, windows):
    result = {"league": league, "listing": listing, "lineup": lineup, "windows": windows}
    applicable = ["forward", "closing"]
    if league not in {"nba", "bkbbl"} and lineup["status"] == "confirmed":
        applicable.append("lineup")
    complete = all(windows.get(slot, {}).get("complete", False) for slot in applicable)
    if league not in {"nba", "bkbbl"} and lineup["status"] == "unknown":
        complete = False
    return result | {"applicable": applicable, "complete": listing["status"] == "listed" and complete}


def summarize_league(games):
    counts = Counter()
    old_quotes = Counter()
    slots = {k: Counter() for k in ("lineup", "forward", "closing")}
    classes = Counter()
    for game in games:
        counts["scheduled"] += 1
        counts[game["listing"]["status"]] += 1
        if game["listing"]["status"] != "listed":
            continue
        counts["all_required_complete"] += game["complete"]
        counts["lineup_" + game["lineup"]["status"]] += 1
        for name in game["applicable"]:
            measure = game["windows"].get(name, {})
            slots[name]["eligible"] += 1
            slots[name]["received"] += bool(measure.get("book_receipt"))
            slots[name]["complete"] += bool(measure.get("complete"))
            classes.update(set(measure.get("gaps", [])))
            old_quotes.update(q["classification"] for q in measure.get("old_quotes", []))
    listed = counts["listed"]
    status = (
        "insufficient_evidence"
        if counts["unknown"]
        else "no_listed_games"
        if not listed
        else "passed"
        if 4 * counts["all_required_complete"] >= 3 * listed
        else "below_target"
    )
    return {
        "scheduled": len(games),
        "listed": listed,
        "unlisted": counts["unlisted"],
        "listing_unknown": counts["unknown"],
        "lineups_confirmed": counts["lineup_confirmed"],
        "lineups_unpublished": counts["lineup_unpublished"],
        "lineups_unknown": counts["lineup_unknown"],
        "complete_games": counts["all_required_complete"],
        "status": status,
        "by_slot": {n: {k: row[k] for k in ("eligible", "received", "complete")} for n, row in slots.items()},
        "gap_windows": {k: classes[k] for k in GAPS},
        "windows_missing": classes["window_missing"],
        "old_quote_classifications": dict(sorted(old_quotes.items())),
    }
