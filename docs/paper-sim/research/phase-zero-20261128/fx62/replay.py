"""Join the published, frozen rows to each selected token's two actual books."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import gzip
import hashlib
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
RESEARCH = HERE.parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from polymarket_alpha_lab.papersim import fees
from tools.analysis.sports_midpoint_scores import SCHEMA


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def identity(fields):
    return digest(json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_originals():
    packet = (HERE / "quote-originals.json.gz").read_bytes()
    require(digest(packet) == "9eeb97f96590f78978b601a612b1a6be74207bf9a657a641f17578e9d225dfd9",
            "Quote archive hash mismatch")
    all_raw = json.loads(gzip.decompress(packet))
    for group in all_raw.values():
        for ref, text in group.items():
            require(digest(text.encode()) == ref, "Original observation hash mismatch")
    return {name: {ref: json.loads(raw) for ref, raw in group.items()}
            for name, group in all_raw.items()}


def nba_book(originals, row, slot):
    source = originals[row[slot + "_observation_sha256"]]
    require(source["fixture_key"] == row["fixture_id"] and source["kickoff"] == row["kickoff"]
            and source["side"] == row["direction"] and source["market_kind"] == row["market"]
            and source["settlement_scope"] == "full_game_including_overtime"
            and source["book_in_window"] is True and source["direct_contract_verified"] is True,
            "NBA frozen fixture, selected side or market mismatch")
    time = datetime.fromisoformat(source["book_observed_at"])
    received = datetime.fromisoformat(source["book_received_at"])
    kickoff = datetime.fromisoformat(row["kickoff"])
    start, end = (30, 20) if slot == "forward" else (3, 0)
    require(kickoff - timedelta(minutes=start) <= time <= received < kickoff - timedelta(minutes=end)
            and received - time <= timedelta(minutes=5)
            and time == datetime.fromisoformat(row[slot + "_book_observed_at"]),
            "NBA quote time outside frozen window")
    return {
        "contract_identity_sha256": identity([source["market_id"], source["condition_id"], source["token_id"]]),
        "contract_terms_sha256": source["contract_digest"],
        "bid": source["best_bid"], "ask": source["best_ask"],
    }, source["fee_rate"]


def euro_book(originals, row, game, slot):
    ref = game[slot]
    document = originals[ref["sealed_document_sha256"]]["document"]
    require(document["fixture_id"] == row["fixture_id"] and document["league"] == row["league"]
            and document["slot"] == slot
            and datetime.fromisoformat(document["kickoff"]) == datetime.fromisoformat(row["kickoff"]),
            "European frozen fixture, window or competition mismatch")
    family = document["markets"]["families"][row["market"]]
    contract = family["contracts"][row["market"]]
    token = contract["tokens"][row["direction"]]
    body = ref["book_response_sha256"]
    receipt = originals[ref["book_receipt_sha256"]]
    batch = originals[body]
    request = receipt["request"]
    clock = datetime.fromisoformat(ref["book_received_at"])
    require(receipt["body_sha256"] == family["book_snapshot_sha256"] == body
            and request["method"] == "POST" and request["url"] == "https://clob.polymarket.com/books"
            and datetime.fromisoformat(receipt["requested_at"]) <= clock
            and datetime.fromisoformat(receipt["received_at"]) == clock
            and clock == datetime.fromisoformat(document["markets"]["observed_at"]),
            "European HTTP response receipt mismatch")
    published = sorted(entry["asset_id"] for entry in batch)
    require(sorted(entry["token_id"] for entry in request["body"]) == published
            and len(set(published)) == len(published), "Incomplete or duplicate token in batch")
    book, = [item for item in batch if item["asset_id"] == token["token_id"]]
    require(book["market"] == contract["condition_id"], "Selected token's condition mismatch")
    observed = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(book["timestamp"]))
    require(observed == datetime.fromisoformat(token["book_observed_at"])
            and observed == datetime.fromisoformat(row[slot + "_book_observed_at"])
            and observed <= clock, "Selected token's quote time mismatch")
    quote = {}
    for side, best in (("bid", max), ("ask", min)):
        levels = [Decimal(r["price"]) for r in book[side + "s"] if Decimal(r["size"]) > 0]
        require(all(0 < p < 1 for p in levels), "Unusable price in historic book")
        quote[side] = float(best(levels)) if levels else None
        require(quote[side] == token[side], "Raw and sealed best price disagree")
    quote["contract_identity_sha256"] = identity([contract["market_id"], contract["condition_id"], token["token_id"]])
    quote["contract_terms_sha256"] = contract["rules_sha256"]
    return quote, contract["fee_rate"]


def inputs():
    originals = read_originals()
    initial = json.loads((RESEARCH / "forward-inputs.json").read_bytes())
    rows = [r for r in initial["rows"] if r["league"] == "nba"]
    fixtures = {}
    for name, key in (("europe-inputs", "fixtures"), ("increment-1255", "new_fixtures_or_windows"),
                      ("increment-1517", "added")):
        data = json.loads((RESEARCH / "forward-20261129" / (name + ".json")).read_bytes())
        rows.extend(data["rows"])
        for game in data[key]:
            fixtures[game["fixture_id"]] = game

    result = []
    for row in rows:
        enriched = row.copy()
        if row["direction"] is not None:
            if row["league"] == "nba":
                # Probabilities and outcomes for the joint test retain the original home label.
                source = originals["nba"][row["forward_observation_sha256"]]
                forecast = source if source["model_version"] == row["model"] else source["shadow_predictions"][row["model"]]
                enriched["directed_model_probability"] = forecast["model_probability"]
                require(enriched["directed_model_probability"] == row["directed_model_probability"],
                        "NBA frozen model or selected side mismatch")
                books = [nba_book(originals["nba"], row, slot) for slot in ("forward", "closing")]
            else:
                enriched["directed_model_probability"] = row["model_probability"]
                books = [euro_book(originals["europe"], row, fixtures[row["fixture_id"]], slot)
                         for slot in ("forward", "closing")]
            for (quote, rate), (slot, side, price, fee) in zip(
                books, (("forward", "ask", "entry_ask", "entry_fee"),
                        ("closing", "bid", "close_bid", "close_fee")), strict=True
            ):
                require(quote["contract_identity_sha256"] == row["contract_identity_sha256"]
                        and quote["contract_terms_sha256"] == row["contract_terms_sha256"],
                        "Frozen contract identity or terms mismatch")
                require(quote[side] == row[price]
                        and math.isclose(fees.fee_per_share(quote[side], rate), row[fee], abs_tol=1e-14),
                        "Frozen executable quote or fee mismatch")
                enriched[slot + "_book"] = quote
        result.append(enriched)
    return {"schema": SCHEMA, "rows": result}


if __name__ == "__main__":
    print(json.dumps(inputs(), sort_keys=True, ensure_ascii=False, allow_nan=False))
