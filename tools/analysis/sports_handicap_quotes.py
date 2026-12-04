"""Replay full-game, two-team half-goal/half-point handicap quotes from registered public bytes."""

import argparse
from datetime import timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from polymarket_alpha_lab.papersim import sports_paper_pricing
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.basketball_study.research import CONDITION_ID, _market_scope
from polymarket_alpha_lab.papersim.football_evidence.public_data import _fee_rate, _regulation


DEPTH_METHOD = "sum_at_best_ask"


def registered(directory, entry):
    name = entry["source"]
    if not re.fullmatch(r"[a-z0-9-]+", name):
        raise ValueError("Invalid archive name")
    raw = gzip.decompress((directory / f"{name}.json.gz").read_bytes())
    receipt_bytes = (directory / f"{name}-receipt.json").read_bytes()
    receipt = json.loads(receipt_bytes)
    if (sha256(receipt_bytes).hexdigest() != entry["receipt_sha256"]
            or sha256(raw).hexdigest() != entry["body_sha256"]
            or receipt["body_sha256"] != entry["body_sha256"]):
        raise ValueError(f"Archive or receipt digest mismatch: {name}")
    requested = common.stamp(receipt["requested_at"])
    received = common.stamp(receipt["received_at"])
    key = "papersim/euro-soccer-study/v1/requests/" + common.document_digest(receipt["request"])
    if receipt["request_key"] != key or requested is None or received is None or requested > received:
        raise ValueError(f"Invalid registered request identity or time: {name}")
    return json.loads(raw), receipt


def registered_reader(directory):
    """Verify each distinct raw response and receipt once during a single replay."""
    verified = {}

    def read(entry):
        key = (entry["source"], entry["body_sha256"], entry["receipt_sha256"])
        if key not in verified:
            verified[key] = registered(directory, entry)
        return verified[key]

    return read


def handicap(event, market, sport):
    """Identify the team giving points from both the question and its settlement clauses."""
    if sport not in {"football", "basketball"}:
        raise ValueError("Unknown sport")
    if market.get("sportsMarketType") != "spreads" or not common._open_market(market):
        raise ValueError("Expected an open full-game spread")
    if not CONDITION_ID.fullmatch(market["conditionId"]):
        raise ValueError("Missing or invalid Gamma condition")
    question = re.fullmatch(r"Spread: (.+) \(-(\d+\.5)\)", market["question"])
    if not question:
        raise ValueError("Expected a named team giving a half-goal or half-point line")
    giver, amount = question[1], float(question[2])
    line = common.number(market.get("line"))
    if line is None or abs(line) != amount:
        raise ValueError("Question and numeric line disagree")
    base = event["slug"].removesuffix("-more-markets")
    if not re.fullmatch(r"[a-z0-9]+-[a-z0-9]+-[a-z0-9]+-\d{4}-\d{2}-\d{2}", base):
        raise ValueError("Expected the scheduled fixture or its More Markets event")
    suffix = question[2].replace(".", "pt")
    tokens = dict(common._contract_pairs(market))
    sides = {team["name"]: team.get("ordering") for team in event["teams"]}
    if (len(event["teams"]) != 2 or set(tokens) != sides.keys() or giver not in tokens
            or set(sides.values()) != {"home", "away"}):
        raise ValueError("Event teams and settlement tokens disagree")
    if market["slug"] != f"{base}-spread-{sides[giver]}-{suffix}":
        raise ValueError("Event, giving team and full-game market slug disagree")
    receiver, = (team for team in tokens if team != giver)
    threshold = int(amount) + 1
    noun = "goal" if sport == "football" else "point"
    unit = noun + ("s?" if threshold == 1 else "s")
    rules = market["description"]
    clauses = [row.strip() for row in rules.splitlines()
               if 'will resolve to "' in row and "50-50" not in row]
    team, other = re.escape(giver), re.escape(receiver)
    cover = rf'This market will resolve to "{team}" if (?:the )?{team} wins? the game by {threshold} or more {unit}\.'
    otherwise = rf'Otherwise, this market will resolve to "{other}"\.'
    if sport == "basketball":
        otherwise += rf'(?: If the game ends in a tie, this market will resolve to "{other}"\.)?'
    if (len(clauses) != 2 or not re.fullmatch(cover, clauses[0])
            or not re.fullmatch(otherwise, clauses[1])):
        raise ValueError("Settlement text does not verify the teams and winning margin")
    if sport == "football":
        scope = "90_minutes_plus_stoppage" if _regulation(market) else "regulation_unverified"
    else:
        scope = _market_scope(rules)
    return giver, amount, tokens, threshold, scope


def quote(raw, token, condition, received, *, sum_depth=True):
    if raw["asset_id"] != token or raw["market"] != condition:
        raise ValueError("CLOB token or condition does not match Gamma")
    book = pm._parse_order_book(token, raw)
    bid, ask = book.executable_top
    if not bid or not ask or bid.price >= ask.price:
        raise ValueError("Missing positive-sized two-sided book or crossed prices")
    ask_size = ask.size
    if sum_depth:
        depth = sports_paper_pricing.best_ask_details(raw["asks"])
        if not depth or float(depth[0]) != ask.price:
            raise ValueError("Displayed depth does not match the parsed best ask")
        ask_size = float(depth[1])
    if not book.book_observed_at or book.book_observed_at > received:
        raise ValueError("Missing or future exchange timestamp")
    age = received - book.book_observed_at
    return {"token_id": token, "bid": bid.price, "ask": ask.price, "ask_size": ask_size,
            "gross_decimal_odds": round(1 / ask.price, 4), "exchange_time": book.book_observed_at.isoformat(),
            "book_age_seconds": round(age.total_seconds(), 3), "within_five_minutes": age <= timedelta(minutes=5)}


def replay(directory, *, allow_missing_books=False, read_registered=None):
    read = read_registered or registered_reader(directory)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if "ask_depth_method" in manifest and manifest["ask_depth_method"] != DEPTH_METHOD:
        raise ValueError("Unknown registered ask depth method")
    sum_depth = "ask_depth_method" in manifest
    books, batch = read(manifest["books"])
    received = common.stamp(batch["received_at"])
    by_token = {book["asset_id"]: book for book in books}
    request = batch["request"]
    requested = [row["token_id"] for row in request["body"]]
    if (received is None or request["url"] != pm.CLOB_BASE_URL + "/books" or request["method"] != "POST"
            or len(by_token) != len(books) or len(set(requested)) != len(requested)
            or not by_token.keys() <= set(requested) or not allow_missing_books and len(by_token) != len(requested)):
        raise ValueError("Invalid batch or request and response token sets differ")
    used = set()
    output = []
    for entry in manifest["markets"]:
        event, discovery = read(entry)
        if discovery["request"] != {"method": "GET", "body": None,
                                    "url": pm.GAMMA_EVENTS_URL + "/" + event["id"]}:
            raise ValueError("Gamma receipt does not bind the requested event")
        market, = (m for m in event["markets"] if m["id"] == entry["market_id"])
        kickoff = common.stamp(event["startTime"])
        discovered = common.stamp(discovery["received_at"])
        if (kickoff is None or common.stamp(market.get("gameStartTime")) != kickoff
                or discovered is None or not discovered <= received < kickoff
                or event.get("active") is not True or event.get("closed") is not False
                or event.get("archived") or common._gamma_state(event) != "scheduled"):
            raise ValueError("Fixture clock or pregame event state mismatch")
        giver, amount, tokens, threshold, scope = handicap(event, market, entry["sport"])
        if used.intersection(tokens.values()) or not set(tokens.values()) <= set(requested):
            raise ValueError("Repeated or missing outcome token in the selected markets")
        used.update(tokens.values())
        sides = []
        for team, token in tokens.items():
            book = by_token.get(token)
            if book is not None and book.get("market") != market["conditionId"]:
                raise ValueError("CLOB token or condition does not match Gamma")
            try:
                if book is None:
                    raise ValueError("Missing requested outcome book")
                result = quote(book, token, market["conditionId"], received, sum_depth=sum_depth)
            except (ValueError, pm._MarketRejected) as error:
                if not allow_missing_books:
                    raise
                result = {"token_id": token, "quote_error": str(error)}
            sides.append({"team": team, "handicap": -amount if team == giver else amount, **result})
        row = {"sport": entry["sport"], "event": event["slug"], "market": market["slug"],
               "market_id": market["id"], "kickoff": kickoff.isoformat(), "giving_team": giver,
               "minimum_winning_margin": threshold, "settlement_scope": scope,
               "taker_fee_rate": _fee_rate(market), "sides": sides}
        if entry["sport"] == "basketball":
            row["parent_event_scope"] = _market_scope(event.get("description") or "")
        output.append(row)
    if used != set(requested):
        raise ValueError("Batch contains tokens outside the selected markets")
    return {"received_at": batch["received_at"], "batch_sha256": batch["body_sha256"], "markets": output}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="export containing manifest.json and registered bodies and receipts")
    print(json.dumps(replay(parser.parse_args().directory), indent=2, ensure_ascii=False))
