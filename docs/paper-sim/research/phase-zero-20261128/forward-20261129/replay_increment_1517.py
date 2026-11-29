"""Verify two results and executable moves from the public originals, then rerun the registered scoring."""
import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import sys


def check(value, reason):
    if not value:
        raise ValueError(reason)


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def score_hash(report):
    return sha256((json.dumps(report, indent=2, sort_keys=True, allow_nan=False)+"\n").encode()).hexdigest()


def receipt(blobs, receipt_hash, body_hash, when):
    recv = blobs[receipt_hash]
    request = recv["request"]
    raw = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    check(recv["namespace"] == "papersim/euro-soccer-study/v1" and
          recv["request_key"] == recv["namespace"]+"/requests/"+sha256(raw).hexdigest(), "request identity")
    check(recv["body_sha256"] == body_hash and
          stamp(recv["requested_at"]) <= stamp(recv["received_at"]) == stamp(when), "receipt timing and body")
    return request


def final_score(blobs, game, document):
    ref = game["result"]
    request = receipt(blobs, ref["calendar_receipt_sha256"], ref["calendar_response_sha256"], ref["received_utc"])
    check(request["method"] == "GET" and ref["calendar_response_sha256"] == document["calendar_sha256"], "final calendar")
    raw = blobs[document["calendar_sha256"]]
    match, = (r for r in raw["fixtures"]["allMatches"] if str(r["id"]) == game["fixture_id"])
    status = match["status"]
    check(status["finished"] is True and status["reason"]["short"] == "FT" and not status.get("awarded")
          and not status.get("cancelled"), "final status")
    check(stamp(status["utcTime"]) == stamp(game["kickoff"]) < stamp(ref["received_utc"]) <=
          stamp(ref["finalized_document_observation_utc"]), "calendar timing")
    for side in ("home", "away"):
        check(str(match[side]["id"]) == document[side+"_id"] and match[side]["name"] == game[side], "club identity")
    goals = [int(n.strip()) for n in status["scoreStr"].split("-")]
    check(len(goals) == 2 and goals == ref["score"] == document["score"], "terminal score")
    return goals


def executable_side(blobs, game, slot, document, side):
    ref = game[slot]
    contract = document["markets"]["families"]["total_2_5"]["contracts"]["total_2_5"]
    token = contract["tokens"][side]
    h = ref["book_response_sha256"]
    req = receipt(blobs, ref["book_receipt_sha256"], h, ref["book_received_at"])
    check(document["markets"]["book_snapshot_sha256"] == h and
          (req["method"], req["url"]) == ("POST", "https://clob.polymarket.com/books"), "book original")
    books = blobs[h]
    expected = [r["token_id"] for r in req["body"]]
    check(sorted(expected) == sorted(r["asset_id"] for r in books) and len(set(expected)) == len(expected), "full batch")
    book, = (r for r in books if r["asset_id"] == token["token_id"])
    check(book["market"] == contract["condition_id"], "contract condition")
    quote = "asks" if slot == "forward" else "bids"
    levels = [Decimal(r["price"]) for r in book[quote] if Decimal(r["size"]) > 0]
    check(levels and all(0 < p < 1 for p in levels), "executable levels")
    price = min(levels) if slot == "forward" else max(levels)
    check(price == Decimal(str(token["ask" if slot == "forward" else "bid"])), "best price")
    observed = datetime(1970, 1, 1, tzinfo=UTC)+timedelta(milliseconds=int(book["timestamp"]))
    check(observed == stamp(token["book_observed_at"]) <= stamp(ref["book_received_at"]), "original price time")
    return price, Decimal(str(contract["fee_rate"])), (contract["market_id"], contract["condition_id"],
                                                       contract["rules_sha256"], token["token_id"])


def verify_game(blobs, game, rows, cutoff):
    docs = {}
    for slot in ("forward", "closing", "result"):
        ref = game[slot]
        doc = blobs[ref["sealed_document_sha256"]]["document"]
        check(doc["fixture_id"] == game["fixture_id"] and doc["league"] == game["league"] and
              stamp(doc["kickoff"]) == stamp(game["kickoff"]) and stamp(doc["observed_at"]) <=
              stamp(ref["archived_at_utc"]) <= cutoff, "sealed fixture binding")
        check(doc["research_only"] is True and doc["amount_cny"] == 0, "research scope")
        docs[slot] = doc
    goals = final_score(blobs, game, docs["result"])
    goal_side = "over" if sum(goals) > 2.5 else "under"
    winner = "home" if goals[0] > goals[1] else "away" if goals[0] < goals[1] else "draw"
    check({(r["variant"], r["market"]) for r in rows} ==
          {(v,m) for v in ("baseline","context") for m in ("match_winner","total_2_5")}, "four group rows")
    moves = {}
    for row in rows:
        if row["market"] == "match_winner":
            check(row["direction"] is None and row["price_pair_gap"] == "multiway_direction_and_tiebreak_unregistered"
                  and row["observed_result"] == winner, "multiway scoring")
            for role in ("market", "model"):
                score = sum((p-int(k == winner))**2 for k,p in row[role+"_distribution"].items())
                check(math.isclose(score, row["multiclass_brier"][role], abs_tol=1e-12), "multiway Brier")
            continue
        prediction = docs["forward"]["forecast"][row["variant"]]
        market = docs["forward"]["markets"]["families"]["total_2_5"]["market_probabilities"]
        gap = prediction["over_2_5"] - market["over"]
        check(gap != 0, "missing directed forecast")
        side = "over" if gap > 0 else "under"
        check(row["direction"] == side and row["observed_result"] == goal_side and
              row["outcome"] == int(side == goal_side), "direction and outcome")
        for role, prob in (("model", prediction[side+"_2_5"]), ("market", market[side])):
            check(prob == row[role+"_probability"] and math.isclose((prob-row["outcome"])**2,
                  row["binary_brier"][role], abs_tol=1e-12), "binary Brier")
        entry, entry_rate, entry_id = executable_side(blobs, game, "forward", docs["forward"], side)
        close, close_rate, close_id = executable_side(blobs, game, "closing", docs["closing"], side)
        check(entry_id == close_id and entry == Decimal(str(row["entry_ask"])) and
              close == Decimal(str(row["close_bid"])), "both ends of the same contract")
        entry_fee = entry_rate*entry*(1-entry)
        close_fee = close_rate*close*(1-close)
        move = close-entry-entry_fee-close_fee
        for value, field in ((entry_fee, "entry_fee"), (close_fee, "close_fee"), (move, "price_move_per_share")):
            check(abs(value - Decimal(str(row[field]))) < Decimal("1e-12"), "per-share fee and move")
        moves[row["variant"]] = str(move)
    return {"fixture_id": game["fixture_id"], "score": goals, "net_move_per_share": moves}


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior-dir", type=Path, default=here)
    args = parser.parse_args()
    root = Path.cwd()
    check((root/"tools/analysis/sports_forward_scores.py").is_file(), "run from the repository root")
    sys.path.insert(0, str(root))
    from tools.analysis.sports_forward_scores import report

    change = json.loads((here/"increment-1517.json").read_bytes())
    meta = change["verification"]
    archive = (here/meta["portable_originals"]).read_bytes()
    check(sha256(archive).hexdigest() == meta["portable_originals_sha256"], "public originals archive")
    raw = json.loads(gzip.decompress(archive))["blobs"]
    check(len(raw) == meta["portable_file_count"] and all(sha256(v.encode()).hexdigest() == h for h,v in raw.items()),
          "retained original byte digest")
    blobs = {h:json.loads(v) for h,v in raw.items()}
    verified = [verify_game(blobs, g, [r for r in change["rows"] if r["fixture_id"] == g["fixture_id"]],
                            stamp(change["as_of_utc"])) for g in change["added"]]
    prior = {}
    for name, digest in change["previous_files_sha256"].items():
        content = (args.prior_dir/name).read_bytes()
        check(sha256(content).hexdigest() == digest, "previous publication")
        prior[name] = json.loads(content)
    check(report(prior["europe-inputs.json"]) == prior["europe-scores.json"], "previous 17-fixture report")
    rows = prior["europe-inputs.json"]["rows"] + prior["increment-1255.json"]["rows"]
    before = report({"rows": rows})
    check(score_hash(before) == change["previous_cumulative_score_sha256"], "previous 18-fixture report")
    current = report({"rows": rows+change["rows"]})
    check([r for r in current["cohorts"] if r not in before["cohorts"]] == change["updated_score_groups"], "changed groups")
    check(score_hash(current) == change["cumulative_completed_europe_score_sha256"], "20-fixture report")
    pairs = {v:sum(r["price_pairs"] for r in current["cohorts"] if r["market"] == "total_2_5" and
                   r["model"].endswith(":"+v)) for v in ("baseline","context")}
    check(pairs == change["current_price_pairs"], "independent price pairs")
    print(json.dumps({"fixtures": verified, "cumulative_score_sha256": score_hash(current), "price_pairs": pairs,
                      "formal_groups_passing": sum(c["meets_two_registered_metrics"] for c in current["cohorts"])}, indent=2))


if __name__ == "__main__":
    main()
