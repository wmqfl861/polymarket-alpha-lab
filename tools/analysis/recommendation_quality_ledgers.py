"""Read the booked CNY and one-share research positions separately at the review cutoff."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_store as archive, store_psycopg
from tools.analysis import recommendation_quality, sports_research_outcome, sports_research_positions as positions


def cny_positions(connection, start, end):
    rows = connection.execute("""
        SELECT p.sport, p.fixture_key, p.market_id, p.token_id, p.model_probability,
               f.info->>'league' AS league, p.settlement_evidence->'signal'->>'market_kind' AS kind,
               p.opened_at, p.kickoff, p.result, p.resolved_at, p.stake_fen, p.fee_fen, p.payout_fen
        FROM football_notify.sports_portfolio_position p
        LEFT JOIN football_notify.fixture f ON f.id=p.fixture_key AND f.revision=p.fixture_revision
        WHERE p.opened_at >= %s AND p.opened_at < %s ORDER BY p.opened_at,p.round_order
    """, (start, end))
    found = []
    for row in rows:
        closed = row["resolved_at"] is not None and row["resolved_at"] < end
        if (not row["opened_at"] < row["kickoff"] or (closed and (row["resolved_at"] < row["opened_at"]
                or row["payout_fen"] is None or row["result"] not in {"win", "loss", "refund", "split"}))):
            raise ValueError("booked CNY clocks or payout disagree")
        found.append({"sport": row["sport"], "league": row["league"], "kind": row["kind"],
                      "fixture_key": row["fixture_key"], "market_id": row["market_id"], "token_id": row["token_id"],
                      "entered_at": row["opened_at"].isoformat(), "kickoff": row["kickoff"].isoformat(),
                      "model_probability": float(row["model_probability"]), "stake_fen": row["stake_fen"],
                      "fee_fen": row["fee_fen"], "payout_fen": row["payout_fen"] if closed else None,
                      "settled_at": row["resolved_at"].isoformat() if closed else None,
                      "settlement": row["result"] if closed else "pending",
                      "net_fen": row["payout_fen"] - row["stake_fen"] if closed else None})
    return found


def documents(connection, prefix, end, *, suffix=""):
    rows = connection.execute("""
        SELECT source,content,content_sha256,fetched_at FROM papersim.snapshots
        WHERE kind=%s AND starts_with(source,%s) AND source LIKE %s AND fetched_at < %s
        ORDER BY fetched_at, source
    """, (archive._DOCUMENT, archive._document_source(prefix, prefix=True), "%" + suffix, end))
    for source, wire, digest, received_at in rows:
        if sha256(wire).hexdigest() != digest:
            raise ValueError("research document digest mismatch")
        key = source.removeprefix(archive._SOURCE_PREFIX)
        yield key, archive._document(key, wire), digest, received_at


def winner_positions(connection, start, end):
    outcomes = {key.removeprefix(positions.OUTCOMES): (doc, sha, at)
                for key, doc, sha, at in documents(connection, positions.OUTCOMES, end)}
    found = []
    for key, pos, digest, recorded in documents(connection, positions.POSITIONS, end):
        suffix = positions.position_suffix(pos)
        if key != positions.POSITIONS + suffix or pos["position_id"] != suffix:
            raise ValueError("research position binding mismatch")
        ent, fixture, market = pos["entry"], pos["fixture"], pos["market"]
        opened = datetime.fromisoformat(ent["entered_at"])
        if not start <= opened < end:
            continue
        if (ent["quantity_shares"] != 1 or ent["amount_cny"] != 0 or not positions.REGISTERED <= opened <= recorded
                or opened >= datetime.fromisoformat(fixture["kickoff"])):
            raise ValueError("invalid one-share position")
        sealed = outcomes.get(suffix)
        result, net, result_digest = "pending", None, None
        if sealed:
            saved, result_digest, at = sealed
            graded = sports_research_outcome.grade(pos, official=saved.get("independent_result"),
                                                  terminal=saved.get("contract_result"), as_of=end)
            if (at < recorded or graded["status"] != saved["status"] or graded["status"] not in {"WIN", "LOSS", "SPLIT"}
                    or not isclose(graded["net_pnl_per_share"], saved["net_pnl_per_share"], abs_tol=1e-12, rel_tol=0)):
                raise ValueError("sealed winner settlement did not reproduce")
            result, net = saved["status"].lower(), saved["net_pnl_per_share"]
        found.append({"sport": fixture["sport"], "league": fixture["league"], "kind": market["kind"],
                      "fixture_key": fixture["fixture_key"], "market_id": market["market_id"], "token_id": market["token_id"],
                      "entered_at": ent["entered_at"], "kickoff": fixture["kickoff"],
                      "quantity_shares": 1, "amount_cny": 0, "price": ent["price"], "fee_per_share": ent["fee_per_share"],
                      "model_probability": pos["evidence"]["price_screen"]["model_probability"],
                      "position_sha256": digest, "outcome_sha256": result_digest,
                      "settlement": result, "net_per_share": net})
    return found


def spread_positions(connection, start, end):
    prefix = "spread-research-outcomes/v1/"
    outcomes = {key.removeprefix(prefix): (doc, sha, at) for key, doc, sha, at in documents(connection, prefix, end)
                if doc.get("status") == "settled"}
    observations = []
    for _, review, digest, recorded in documents(connection, "spread-research/v1/", end, suffix="/review"):
        if not review["one_share_scenarios"]:
            continue
        for market in review["markets"]:
            for side in market["sides"]:
                fill = side.get("hypothetical_fill")
                if not fill:
                    continue
                opened = datetime.fromisoformat(fill["entry_as_of"])
                if (fill["quantity_shares"] != 1 or fill["amount_cny"] != 0 or opened > recorded
                        or opened >= datetime.fromisoformat(fill["kickoff"])):
                    raise ValueError("invalid spread research fill")
                key = (fill["fixture_id"], fill["condition_id"], fill["token_id"])
                observations.append((opened, key, digest, fill))
    first = {}
    for opened, key, digest, fill in sorted(observations, key=lambda row: (row[0], row[2])):
        first.setdefault(key, (opened, digest, fill))
    found = []
    for opened, digest, fill in first.values():
        if not start <= opened < end:
            continue
        sealed = outcomes.get("/".join((digest, fill["market_id"], fill["side"])))
        result, net, result_digest = "pending", None, None
        if sealed:
            saved, result_digest, settled_at = sealed
            expected = saved["payout_per_share"] - fill["entry_price"] - fill["fee_per_share"]
            payouts = {"win": 1.0, "loss": 0.0, "split": 0.5}
            if (not opened <= datetime.fromisoformat(saved["as_of"]) <= settled_at or saved.get("fill") != fill
                    or saved.get("market_id") != fill["market_id"] or saved.get("side") != fill["side"]
                    or saved.get("outcome") not in payouts or payouts[saved["outcome"]] != saved["payout_per_share"]
                    or not saved.get("official_receipt_sha256") or not saved.get("gamma_receipt_sha256")
                    or not isclose(saved["net_pnl_per_share"], expected, abs_tol=1e-12, rel_tol=0)):
                raise ValueError("sealed spread settlement or fee mismatch")
            result, net = saved["outcome"], saved["net_pnl_per_share"]
        found.append({"sport": fill["sport"], "league": fill["fixture_id"].split(":")[-2], "kind": "spread",
                      "fixture_key": fill["fixture_id"], "market_id": fill["market_id"], "token_id": fill["token_id"],
                      "entered_at": fill["entry_as_of"], "kickoff": fill["kickoff"], "quantity_shares": 1,
                      "amount_cny": 0, "price": fill["entry_price"], "fee_per_share": fill["fee_per_share"],
                      "position_sha256": digest, "outcome_sha256": result_digest,
                      "settlement": result, "net_per_share": net})
    return found, sum(start <= row[0] < end for row in observations)


def summarize(rows, layer):
    known = [r for r in rows if r["settlement"] in ("win", "loss")]
    wins = sum(r["settlement"] == "win" for r in known)
    report = {"entries": len(rows), "wins": wins, "losses": len(known) - wins,
              "hit_rate": wins / len(known) if known else None, "wilson_95": recommendation_quality.interval(wins, len(known)),
              "coverage": len(known) / len(rows) if rows else None,
              "pending": sum(r["settlement"] == "pending" for r in rows),
              "splits": sum(r["settlement"] == "split" for r in rows), "refunds": sum(r["settlement"] == "refund" for r in rows)}
    closed = [r for r in rows if r["settlement"] != "pending"]
    if layer == "cny":
        report.update(stake_fen=sum(r["stake_fen"] for r in rows), fee_fen=sum(r["fee_fen"] for r in rows),
                      settled_payout_fen=sum(r["payout_fen"] for r in closed), settled_net_fen=sum(r["net_fen"] for r in closed))
    else:
        report.update(amount_cny=0, settled_return_sum_per_one_share_entries=sum(r["net_per_share"] for r in closed) if closed else None)
    return report


def report(runtime, study, end):
    middle, start = end - timedelta(days=7), end - timedelta(days=14)
    cash = cny_positions(runtime, start, end)
    winners = winner_positions(study, start, end)
    spreads, observations = spread_positions(study, start, end)
    research = sorted(winners + spreads, key=lambda r: r["entered_at"])
    periods = {}
    for name, left, right in (("previous", start, middle), ("recent", middle, end)):
        periods[name] = {}
        for layer, rows in (("cny", cash), ("one_share_research", research)):
            sample = [r for r in rows if left <= datetime.fromisoformat(r["entered_at"]) < right]
            periods[name][layer] = summarize(sample, layer)
    return {"as_of_utc": end.isoformat(), "grouped_by": "opened_at_or_first_one_share_entry",
            "research_winner_position_registration": positions.REGISTERED.isoformat(),
            "spread_eligible_observations_in_both_weeks": observations, "periods": periods,
            "cny_positions": cash, "one_share_research_positions": research}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True, type=recommendation_quality.instant)
    parser.add_argument("--study-root", type=Path, required=True)
    args = parser.parse_args()
    with store_psycopg.connect_sports_paper_peer(read_only=True) as runtime, runtime.transaction(), \
            closing(store_psycopg.connect_managed(args.study_root)) as study, study.transaction():
        for connection in (runtime, study):
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        print(json.dumps(report(runtime, study, args.as_of), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
