"""Replay all 50 directions of the archived Arsenal–Manchester City batch, using local files."""
import argparse
from decimal import Decimal
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "historical-forward-comparison"))
from replay_epl_forward_sample import check_books, checked_levels, digest, receipt, require, stamp


def summarize(bundle, result):
    raw = bundle["source_bytes_utf8"]
    require(set(raw) == {result["seal_sha256"], result["book_sha256"], result["book_receipt_sha256"]},
            "expected the sealed document, single batch and request receipt")
    require(all(digest(text.encode()) == key for key, text in raw.items()), "source digest")
    blobs = {key: json.loads(text) for key, text in raw.items()}
    envelope = blobs[result["seal_sha256"]]
    document = envelope["document"]
    require((document["league"], document["fixture_id"], document["slot"], document["kickoff"]) ==
            ("epl", result["fixture_id"], "forward", result["kickoff_utc"]), "fixture and window")
    require(document["book_sha256"] == result["book_sha256"] and document["received_at"] == result["received_utc"],
            "sealed book binding")
    received = receipt(blobs, result["book_receipt_sha256"], "POST", "https://clob.polymarket.com/books")
    require(received["body_sha256"] == document["book_sha256"] and received["received_at"] == document["received_at"]
            and any(r["receipt_sha256"] == result["book_receipt_sha256"] and r["sha256"] == document["book_sha256"]
                    and r["received_at"] == document["received_at"] for r in document["references"]), "batch receipt")
    expected_tokens = [s for market in document["contracts"] for s in market["tokens"].values()]
    require(received["request"]["body"] == [{"token_id": token} for token in sorted(expected_tokens)], "requested sides")
    books = blobs[document["book_sha256"]]
    levels = check_books(document["contracts"], books, stamp(received["received_at"]), stamp(document["kickoff"]))
    require(levels["affected_directions"] == result["affected_directions"], "published count")
    require(len(document["contracts"]) == result["contracts"] and len(books) == result["directions"], "market count")
    market_index = {entry["market_id"]: entry for entry in result["contract_terms"]}
    books_by_token = {row["asset_id"]: row for row in books}
    excerpts = bundle["affected_market_terms"]
    found = []
    for market in document["contracts"]:
        market_id = market["market_id"]
        for direction, token in market["tokens"].items():
            book = books_by_token[token]
            missing = [side for side in ("bids", "asks") if not checked_levels(book[side])]
            if not missing:
                continue
            evidence = excerpts[market_id]
            text = evidence["description"]
            source = market_index[market_id]
            require(source["terms_sha256"] == market["terms_sha256"] == digest(text.encode()) and
                    source["gamma_sha256"] == market["gamma_sha256"] and market["kind"] == "team_total", "market terms")
            line = Decimal(str(market["line"]))
            needed = line + Decimal("0.5")
            require(needed == needed.to_integral_value() and direction in ("Over", "Under"), "team total and half-goal line")
            team = evidence["team"]
            require(f'This market will resolve to "Over" if {team} score {int(needed)} or more goals' in text and
                    f'If {team} score less than {int(needed)} goals' in text and
                    "within the first 90 minutes of regular play plus stoppage time" in text and
                    f"This market is based solely on {team}'s score" in text, "team and threshold in original terms")
            found.append({"market_id": market_id, "team_total": team, "line": str(line), "direction": direction,
                          "missing": missing})
    require(set(excerpts) == {item["market_id"] for item in found}, "exact markets with missing levels")
    return sorted(found, key=lambda item: (Decimal(item["line"]), item["direction"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=HERE / "arsenal-city-missing-levels.json.gz")
    parser.add_argument("--result", type=Path, default=HERE / "arsenal-city-forward-result.json")
    args = parser.parse_args()
    raw = args.result.read_bytes()
    require(sha256(raw).hexdigest() == "f00aae293a38235cfad4f248b25632189a18d9202164064970f54d0d3f243673",
            "published forward result digest")
    found = summarize(json.loads(gzip.decompress(args.bundle.read_bytes())), json.loads(raw))
    print(json.dumps(found, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
