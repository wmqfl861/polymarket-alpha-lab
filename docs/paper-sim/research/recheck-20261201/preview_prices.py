"""OPT-16 replay from sealed observations and the original order books. All prices are per share."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

from polymarket_alpha_lab.papersim import euro_soccer_store as archive, fees
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.euro_soccer_markets import MAX_AGE, capture_slot
from polymarket_alpha_lab.papersim.euro_soccer_model import MODEL_VERSION
from polymarket_alpha_lab.papersim.euro_soccer_sources import LEAGUES
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.analysis.scottish_news_facts import documents, utc

SIDES = ("home", "draw", "away")
CUTOFF = utc("2026-11-30T22:42:00Z")


def quotes(conn, obs, slot):
    market = obs["markets"]
    family = market["families"]["match_winner"]
    if family["status"] != "observed":
        return None
    batch = family["book_snapshot_sha256"]
    received = utc(family["observed_at"])
    kickoff = utc(obs["kickoff"])
    if (market["book_snapshot_sha256"] != batch or utc(market["observed_at"]) != received
            or capture_slot(kickoff, received) != slot or received > utc(obs["observed_at"])):
        return None
    row = conn.execute("SELECT content FROM papersim.snapshots WHERE kind=%s AND content_sha256=%s AND fetched_at<=%s",
                       (archive._RAW, batch, received)).fetchone()
    if not row or sha256(row[0]).hexdigest() != batch:
        raise ValueError("unbound order book body")
    books = json.loads(bytes(row[0]))
    tokens = {book["asset_id"]: book for book in books}
    if len(tokens) != len(books):
        raise ValueError("repeated order book token")
    request = archive.StudyStore.validate_request(pm.CLOB_BASE_URL + "/books", [{"token_id": tok} for tok in sorted(tokens)])
    key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    rows = conn.execute("SELECT content, content_sha256 FROM papersim.snapshots WHERE kind=%s AND source=%s AND fetched_at=%s",
                        (archive._RECEIPT, key, received)).fetchall()
    receipts = []
    for raw, digest in rows:
        rc = json.loads(bytes(raw))
        if (sha256(raw).hexdigest() == digest and rc["namespace"] == archive._NAMESPACE and rc["request_key"] == key
                and rc["request"] == request and rc["body_sha256"] == batch and utc(rc["received_at"]) == received
                and utc(rc["requested_at"]) <= received):
            receipts.append(digest)
    if len(receipts) != 1:
        raise ValueError("unbound order book receipt")
    sides = {}
    for side in SIDES:
        contract = family["contracts"][side]
        q = contract["tokens"]["yes"]
        token = q["token_id"]
        raw = tokens[token]
        book = pm._parse_order_book(token, raw)
        bids = [v for v in book.bids if v.size > 0]
        asks = [v for v in book.asks if v.size > 0]
        if (raw["market"] != contract["condition_id"] or not bids or not asks
                or bids[0].price != q["bid"] or asks[0].price != q["ask"]
                or book.book_observed_at != utc(q["book_observed_at"])
                or not received-MAX_AGE <= book.book_observed_at <= received
                or not 0 < q["bid"] < q["ask"] < 1):
            raise ValueError("sealed quote disagrees with original")
        if capture_slot(kickoff, book.book_observed_at) != slot:
            return None
        if (slot == "preview" and asks[0].size < 1) or (slot == "forward" and bids[0].size < 1):
            return None
        fee = fees.fee_per_share(q["ask"], contract["fee_rate"])
        if fee != q["fee_per_share_at_ask"]:
            raise ValueError("entry fee mismatch")
        sides[side] = ((contract["market_id"], contract["condition_id"], contract["rules_sha256"], token),
                       q["bid"], q["ask"], fee)
    return sides, received, batch, receipts[0]


def paired(conn, fixture, pair):
    early, late = pair["preview"][0], pair["forward"][0]
    first, second = quotes(conn, early, "preview"), quotes(conn, late, "forward")
    if not first or not second:
        return None
    price1, at1, raw1, rc1 = first
    price2, at2, raw2, rc2 = second
    if not at1 < at2 or any(price1[s][0] != price2[s][0] for s in SIDES):
        return None
    moves = {s: 50 * ((price2[s][1] + price2[s][2]) - (price1[s][1] + price1[s][2])) for s in SIDES}
    net = {s: 100 * (price2[s][1] - price1[s][2] - price1[s][3]) for s in SIDES}
    best = max(net.values())
    lead = (utc(early["kickoff"]) - at1).total_seconds()/3600
    forecast = late["forecast"]
    direction = None
    if forecast["baseline"] and forecast["context"]:
        product = (forecast["context"]["home_win"] - forecast["baseline"]["home_win"]) * moves["home"]
        direction = "same" if product > 0 else "opposite" if product < 0 else "flat"
    return {"league": fixture[0], "fixture_id": fixture[1], "kickoff_utc": early["kickoff"], "preview_hours": lead,
            "lead_band": "under_12" if lead < 12 else "12_to_24" if lead < 24 else "24_to_48",
            "midpoint_change_cents": moves, "perfect_direction_net_cents": best,
            "with_abstention_upper_cents": max(0, best), "home_direction": direction,
            "preview_original": [pair["preview"][1], raw1, rc1], "forward_original": [pair["forward"][1], raw2, rc2]}


def summarize(rows):
    def mean(values):
        return round(fmean(values), 6) if values else None
    counts = Counter(r["home_direction"] for r in rows if r["home_direction"])
    signed = counts["same"] + counts["opposite"]
    return {"fixtures": len(rows), "mean_mid_change_cents": {s: mean([r["midpoint_change_cents"][s] for r in rows]) for s in SIDES},
            "mean_perfect_direction_net_cents": mean([r["perfect_direction_net_cents"] for r in rows]),
            "mean_with_abstention_upper_cents": mean([r["with_abstention_upper_cents"] for r in rows]),
            "home_direction_counts": dict(counts), "nonzero_home_agreement": counts["same"]/signed if signed else None}


def replay(root):
    pairs = defaultdict(dict)
    with closing(connect_managed(root)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for key, obs, digest, saved in documents(conn, MODEL_VERSION + "/", CUTOFF):
            slot = obs.get("slot")
            if slot not in ("preview", "forward"):
                continue
            fixture = tuple(obs[k] for k in ("league", "fixture_id", "home_id", "away_id", "kickoff", "season", "phase"))
            if (key != obs["observation_id"] or not key.endswith("/"+slot) or obs["kind"] != "observation"
                    or obs["model_version"] != MODEL_VERSION or utc(obs["observed_at"]) > saved
                    or capture_slot(utc(obs["kickoff"]), utc(obs["observed_at"])) != slot or slot in pairs[fixture]):
                raise ValueError("unbound observation")
            pairs[fixture][slot] = (obs, digest)
        both = {f: pair for f, pair in pairs.items() if len(pair) == 2}
        rows = [result for f, pair in sorted(both.items()) if (result := paired(conn, f, pair)) is not None]
    return {"as_of_utc": CUTOFF.isoformat(), "fixtures_with_either_window": len(pairs),
            "fixtures_with_both_windows": len(both), "overall": summarize(rows),
            "by_league": {l: summarize([r for r in rows if r["league"] == l]) for l in sorted(LEAGUES)},
            "by_preview_hours": {b: summarize([r for r in rows if r["lead_band"] == b]) for b in ("under_12", "12_to_24", "24_to_48")},
            "fixtures": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    print(json.dumps(replay(parser.parse_args().study), sort_keys=True, indent=2, allow_nan=False))
