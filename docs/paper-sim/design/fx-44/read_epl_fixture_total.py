"""Read or collect the registered Coventry–Ipswich full-time total using its original outcome labels."""

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_store as archive, operating_sports_capture
from polymarket_alpha_lab.papersim import sports_focus_archive as focus, store_psycopg as pg
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.d1compare import acquire


START = datetime.fromisoformat("2026-12-01T04:51:00+00:00")
END = datetime.fromisoformat("2026-12-01T04:56:00+00:00")
KICKOFF = datetime.fromisoformat("2026-12-01T20:00:00+00:00")
KEY = "fx44-research/2026-12-01T0451Z/5795539/total-2.5"
EVENT_URL = pm.GAMMA_EVENTS_URL + "/1449690"
PRIOR_EVENT = "a00b02f405e1cd66e5f68e815d87b959aa0250fb727812700edf149d8eb3be76"
PRIOR_RECEIPT = "5fd2c348a93715aadffeb93837caaaa195186098c348df9bb937d9060dab24db"
CALENDAR = Path(__file__).resolve().parents[2] / "research/market-windows-20261128/schedule-2026-W49-preweek.json"
SIDES = ("Over", "Under")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def contract(event):
    check(event["id"] == "1449690" and event["slug"] == "epl-cov-ips-2026-12-01-more-markets"
          and str(event["gameId"]) == "90114196" and datetime.fromisoformat(event["startTime"]) == KICKOFF
          and event["active"] is True and event["closed"] is False and event.get("archived") is not True,
          "fixture identity or availability changed")
    teams = {t["ordering"]: t["name"] for t in event["teams"] if t.get("league") == "epl"}
    check(teams == {"home": "Coventry City FC", "away": "Ipswich Town FC"}, "fixture sides changed")
    market, = [m for m in event["markets"] if m["id"] == "7292559"]
    check(market["sportsMarketType"] == "totals" and str(market["line"]) == "2.5"
          and market["question"] == "Coventry City FC vs. Ipswich Town FC: O/U 2.5"
          and datetime.fromisoformat(market["gameStartTime"]) == KICKOFF
          and market["active"] is True and market["closed"] is False
          and market["acceptingOrders"] is True and market["enableOrderBook"] is True,
          "total contract or availability changed")
    rules = market["description"]
    check("only to the outcome within the first 90 minutes of regular play plus stoppage time." in rules
          and "will resolve 50-50" in rules and 'resolve to "Over"' in rules and 'resolve to "Under"' in rules,
          "expected regulation and split-payout terms missing")
    labels = json.loads(market["outcomes"])
    tokens = dict(zip(labels, json.loads(market["clobTokenIds"]), strict=True))
    check(len(labels) == 2 and set(tokens) == set(SIDES) and len(set(tokens.values())) == 2,
          "ambiguous outcome tokens")
    return {"condition_id": market["conditionId"], "tokens": tokens,
            "rules_sha256": sha256(market["description"].encode()).hexdigest()}


def fixture(conn):
    calendars = json.loads(CALENDAR.read_bytes())["leagues"]["epl"]["calendars"]
    games = focus.independent_schedule(focus.Originals(conn), "epl", date(2026, 11, 30), calendars)
    game = games["5795539", "8669", "9902", KICKOFF.isoformat()]
    check("Coventry City" in game["home_names"] and "Ipswich Town" in game["away_names"],
          "independent schedule disagrees")
    prior = acquire._snapshot(conn, PRIOR_EVENT)
    receipt = acquire._snapshot(conn, PRIOR_RECEIPT)
    ref = {"sha256": PRIOR_EVENT, "receipt_sha256": PRIOR_RECEIPT, "received_at": receipt["fetched_at"].isoformat()}
    meta, event = focus.Originals(conn).response(ref)
    check(prior["kind"] == archive._RAW and receipt["kind"] == archive._RECEIPT
          and receipt["source"] == meta["request_key"] and meta["request"] == {"method": "GET", "url": EVENT_URL, "body": None}
          and prior["fetched_at"] <= receipt["fetched_at"] < START, "fixture reference is not prospective")
    return game["calendar_reference"], contract(event)


def book_url(token):
    return pm.CLOB_BOOK_URL + "?token_id=" + token


class FixtureStore(archive.StudyStore):
    def __init__(self, conn, selection):
        super().__init__(conn)
        self.urls = {book_url(token) for token in selection["tokens"].values()}

    def validate_request(self, url, body):
        if url == EVENT_URL and body is None:
            return operating_sports_capture.MarketStore.validate_request(url, body)
        check(body is None and url in self.urls and acquire._request_fields(url)[0] == pm.SOURCE_KIND_CLOB,
              "request outside registered fixture")
        return {"method": "GET", "url": url, "body": None}


def first_archived(conn, request, earliest, end):
    for ref, receipt in focus.Originals(conn).by_request(request, earliest, end):
        if datetime.fromisoformat(receipt["requested_at"]) >= earliest:
            return ref
    return None


def first_receipt(store, url, earliest):
    existing = first_archived(store.conn, store.validate_request(url, None), earliest, END)
    if existing is not None:
        return existing
    check(earliest <= pg.d1_database_time(store.conn) < END, "outside registered capture window")
    got = store.fetch(url)
    return {"sha256": got.sha256, "receipt_sha256": got.receipt_sha256, "received_at": got.received_at.isoformat()}


def collect(root):
    with closing(pg.connect_managed(root)) as conn, pg.d1_operation_lock(conn, KEY):
        calendar, selection = fixture(conn)
        store = FixtureStore(conn, selection)
        if store.latest(KEY) is not None:
            return
        event = first_receipt(store, EVENT_URL, START)
        _, payload = focus.Originals(conn).response(event)
        check(contract(payload) == selection, "current contract differs from original")
        books = {}
        previous = event
        for side in SIDES:
            previous = first_receipt(store, book_url(selection["tokens"][side]), datetime.fromisoformat(previous["received_at"]))
            books[side] = previous
        check(pg.d1_database_time(conn) < END, "capture window ended before seal")
        store.save(KEY, {"calendar": calendar, "event": event, "books": books})


def response(conn, ref, url, earliest, cutoff):
    original = acquire._snapshot(conn, ref["sha256"])
    receipt = acquire._snapshot(conn, ref["receipt_sha256"])
    meta = json.loads(receipt["content"])
    request = {"method": "GET", "url": url, "body": None}
    source = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    received = datetime.fromisoformat(ref["received_at"])
    check(first_archived(conn, request, earliest, cutoff + timedelta(microseconds=1)) == ref,
          "sealed selection is not the first eligible receipt")
    check(original["kind"] == archive._RAW and original["fetched_at"] <= received
          and meta["request"] == request and meta["body_sha256"] == ref["sha256"]
          and receipt["kind"] == archive._RECEIPT and receipt["source"] == meta["request_key"] == source
          and meta["namespace"] == archive._NAMESPACE and datetime.fromisoformat(meta["received_at"]) == received
          and earliest <= datetime.fromisoformat(meta["requested_at"]) <= received == receipt["fetched_at"] <= cutoff,
          "original or receipt binding mismatch")
    return json.loads(original["content"]), received


def replay(root):
    with closing(pg.connect_managed(root)) as conn, pg.d1_read_view(conn):
        (digest,), = conn.execute("SELECT content_sha256 FROM papersim.snapshots WHERE kind=%s AND source=%s",
                                  (archive._DOCUMENT, archive._document_source(KEY))).fetchall()
        envelope = acquire._snapshot(conn, digest)
        doc = archive._document(KEY, envelope["content"])
        cutoff = envelope["fetched_at"]
        check(START <= cutoff < END, "seal outside registered window")
        calendar, selection = fixture(conn)
        check(calendar == doc["calendar"], "calendar reference mismatch")
        event, received = response(conn, doc["event"], EVENT_URL, START, cutoff)
        check(contract(event) == selection, "current contract differs from original")
        quotes = {}
        for side in SIDES:
            token = selection["tokens"][side]
            raw, received = response(conn, doc["books"][side], book_url(token), received, cutoff)
            check(raw["asset_id"] == token and raw["market"] == selection["condition_id"], "CLOB identity mismatch")
            book = pm._parse_order_book(token, raw)
            bid = next((q for q in book.bids if q.size > 0), None)
            ask = next((q for q in book.asks if q.size > 0), None)
            at = book.book_observed_at
            quotes[side] = {
                "bid": None if bid is None else [bid.price, bid.size], "ask": None if ask is None else [ask.price, ask.size],
                "source_time": at.isoformat() if at else None,
                "source_age_seconds": (cutoff - at).total_seconds() if at else None,
                "receipt_age_seconds": (cutoff - received).total_seconds(),
                "qualified": bool(at and at <= received and cutoff - at <= timedelta(seconds=300)
                                  and cutoff - received <= timedelta(seconds=60) and bid and ask and bid.price < ask.price),
            }
    return {"fixture_id": "5795539", "market_id": "7292559", "kickoff": KICKOFF.isoformat(), **selection,
            "cutoff": cutoff.isoformat(), "envelope_sha256": digest, "originals": doc, "quotes": quotes,
            "formal_comparison_days_added": 0}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--study-root", type=Path, required=True)
    cli.add_argument("--collect", action="store_true", help="collect once inside the registered window")
    flags = cli.parse_args()
    root = flags.study_root.resolve()
    if flags.collect:
        collect(root)
    print(json.dumps(replay(root), sort_keys=True, indent=2, allow_nan=False))
