"""Read the submitted focus selections and independently grade their original market direction."""

import argparse
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import gates, store_psycopg
from polymarket_alpha_lab.papersim.basketball_study.public_data import numeric_id
from polymarket_alpha_lab.papersim.football_evidence.collect import _winning_selection
from polymarket_alpha_lab.papersim.football_scan.public_data import LEAGUE_NAMES
from polymarket_alpha_lab.papersim.sports_settlement.basketball import LEAGUES as BASKETBALL_LEAGUES
from tools.analysis import recommendation_quality_books, sports_research_outcome as outcomes


CUTOFF = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)
FAMILIES = {"胜负": "match_winner", "总分": "total"}
VALID_SIDES = {
    "match_winner": {"home", "away", "draw", "home_no", "draw_no", "away_no"},
    "btts": {"yes", "no"}, "total": {"under", "over"}, "team_total": {"under", "over"},
}
RESULT_NAMES = {"WIN": "won", "LOSS": "lost", "SPLIT": "split"}


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False, default=str).encode()).hexdigest()


def submissions(connection, start, cutoff):
    return connection.execute("""
        SELECT j.key, j.starts_at, a.submitted_at, a.state, a.confirmed_at,
               a.receipt_digest IS NOT NULL AS has_receipt,
               a.reason='verified_native_not_invoked' AS not_invoked, item.e, item.ord
        FROM football_notify.job j JOIN football_notify.attempt a ON a.key=j.attempt_key
        CROSS JOIN LATERAL jsonb_array_elements(j.detail->'evidence') WITH ORDINALITY item(e,ord)
        WHERE j.stage='note' AND j.detail->>'kind'='verified_owner_focus'
          AND a.submitted_at>=%s AND a.submitted_at<%s
        ORDER BY a.submitted_at,j.key,item.ord
    """, (start, cutoff)).fetchall()


def contract(connection, e, row, cutoff):
    """Use the original side or a uniquely bound token from the registered pregame contract."""
    sport = e.get("sport")
    kind = e.get("market_kind_code") or e.get("market_kind")
    kind = FAMILIES.get(kind, kind)
    fields = ("fixture_key", "revision", "kickoff", "market_id", "condition_id", "token_id")
    key = tuple(e.get(k) for k in fields)
    side = e.get("side") or e.get("condition_side")
    team_side = e.get("team_side")
    line = e.get("line")
    market = {"kind": kind, "direction": side, "line": line, "team_side": team_side,
              "market_id": e.get("market_id"), "condition_id": e.get("condition_id"), "token_id": e.get("token_id"),
              "scope": outcomes.RULE.get(sport), "contract_digest": e.get("contract_digest")}
    if (row is None or e.get("fixture_key") != row["id"] or row["revision"] != e.get("revision")
            or outcomes._time(e.get("kickoff")) != row["kickoff"] or row["info"].get("sport", "football") != sport
            or any(e.get(k) != row["info"].get(k) for k in ("home", "away"))
            or not numeric_id(e.get("market_id")) or not numeric_id(e.get("token_id"))
            or not isinstance(e.get("condition_id"), str) or not outcomes.research.CONDITION_ID.fullmatch(e["condition_id"])):
        return market, "fixture_or_market_identity_unverified"
    if sport == "football":
        matches = connection.execute("""
            SELECT c.market_kind, c.side, c.line, c.team_side, c.outcome, c.rule, c.evidence,
                   (SELECT min(o.observed_at) FROM football_notify.football_forward_observation o
                    WHERE (o.fixture_key,o.fixture_revision,o.kickoff,o.market_id,o.outcome)
                        =(c.fixture_key,c.fixture_revision,c.kickoff,c.market_id,c.outcome)
                        AND o.observed_at<c.kickoff) AS pregame_contract_used_at
            FROM football_notify.football_forward_contract c
            WHERE (fixture_key,fixture_revision,kickoff,market_id,condition_id,token_id)=(%s,%s,%s,%s,%s,%s)
        """, key).fetchall()
        if len(matches) != 1:
            return market, "football_contract_not_unique"
        hit = matches[0]
        evidence = hit["evidence"]
        pairs = evidence.get("pairs", [])
        seen = outcomes._time(evidence.get("contract_observed_at")) or hit["pregame_contract_used_at"]
        if (hit["rule"] != market["scope"] or not evidence.get("regulation_verified") or not seen
                or seen >= min(row["kickoff"], cutoff)
                or hit["market_kind"] != kind or outcomes._number(line) != outcomes._number(hit["line"])
                or side and side != hit["side"] or team_side and team_side != hit["team_side"]
                or len(pairs) != 2 or [hit["outcome"], e["token_id"]] not in pairs):
            return market, "football_contract_binding_conflict"
        market.update(direction=hit["side"], team_side=hit["team_side"], outcome=hit["outcome"], options=dict(pairs),
                      event_slug=evidence.get("event_slug"), market_slug=evidence.get("market_slug"))
        source = "registered_football_market_and_token"
    elif sport == "basketball":
        bindings = connection.execute("""
            SELECT s.value AS signal
            FROM football_notify.college_basketball_forecast f
            CROSS JOIN LATERAL jsonb_each(f.market->'sides') s
            WHERE (f.fixture_key,f.revision,f.kickoff)=(%s,%s,%s)
              AND (s.value->>'market_id',s.value->>'condition_id',s.value->>'token_id')=(%s,%s,%s)
              AND f.observed_at < f.kickoff AND (f.market->>'observed_at')::timestamptz<LEAST(f.kickoff,%s)
            UNION ALL
            SELECT s FROM football_notify.basketball_forward_snapshot f
            CROSS JOIN LATERAL jsonb_array_elements(f.observations) s
            WHERE (f.fixture_key,f.fixture_revision,f.kickoff)=(%s,%s,%s)
              AND (s->>'market_id',s->>'condition_id',s->>'token_id')=(%s,%s,%s)
              AND f.captured_at<LEAST(f.kickoff,%s)
        """, (*key, cutoff, *key, cutoff)).fetchall()
        if any(hit["signal"].get("settlement_scope") != market["scope"] or hit["signal"].get("market_kind") != kind
               or outcomes._number(hit["signal"].get("line")) != outcomes._number(line)
               or market.get("contract_digest") and hit["signal"].get("contract_digest") != market["contract_digest"]
               for hit in bindings):
            return market, "basketball_contract_binding_conflict"
        sides = {hit["signal"].get("side") for hit in bindings}
        if side:
            sides.add(side)
        if len(sides) != 1 or not bindings and not (side and e.get("contract_digest")):
            return market, "basketball_token_direction_unverified"
        market["direction"] = sides.pop()
        source = "registered_basketball_market_and_token" if bindings else "frozen_focus_contract_and_side"
        if bindings:
            market.update({k: bindings[0]["signal"].get(k) for k in ("event_id", "event_slug", "outcome", "contract_digest")})
    else:
        return market, "sport_unverified"
    if (market["direction"] not in VALID_SIDES.get(kind, set()) or sport == "basketball" and
            (kind == "match_winner" and market["direction"] not in {"home", "away"} or kind not in {"match_winner", "total"})
            or kind == "team_total" and market["team_side"] not in {"home", "away"}
            or kind in {"total", "team_total"} and (outcomes._number(line) is None or outcomes._number(line) % 1 != outcomes._number("0.5"))
            or kind in {"match_winner", "btts"} and line is not None):
        return market, "market_rule_unverified"
    return market, source


def observed_grade(market, e, score, cutoff):
    if not score:
        return None, "no_matching_final_score"
    if score.get("state") in {"conflict", "cancelled", "postponed"}:
        return score["state"], score["state"]
    if score.get("verified") is not True or score.get("state") != "final":
        return None, score.get("state") or "no_matching_final_score"
    if (score.get("result_scope") != market["scope"] or not score.get("observed_at")
            or not outcomes._time(e["kickoff"]) < outcomes._time(score["observed_at"]) <= cutoff
            or e.get("official_id") and e["official_id"] != score.get("official_id")):
        return None, "official_identity_or_scope_unverified"
    pair = (score["home_score"], score["away_score"])
    fields = {"market_kind": market["kind"], "side": market["direction"], "line": market["line"],
              "team_side": market["team_side"]}
    won = _winning_selection(fields, pair)
    return ("won" if won else "lost"), "verified_official_score"


def ask_evidence(evidence, book, submitted):
    """Separate a contemporaneously declared best ask from a replayed original."""
    quoted = outcomes._time(evidence.get("quoted_at"))
    expires = outcomes._time(evidence.get("valid_until"))
    tip = outcomes._time(evidence.get("kickoff"))
    age = recommendation_quality_books.AGES.get(evidence.get("sport"))
    if not (quoted and expires and tip and age and submitted-age <= quoted <= submitted < min(expires, tip)):
        return "unverified_quote_clock", False
    if evidence.get("price_basis") != "best_ask":
        return "unrecorded" if not evidence.get("price_basis") else "other_price_basis", False
    if not evidence.get("book_response_sha256"):
        return "recorded_best_ask", True
    seen = outcomes._time(evidence.get("book_observed_at"))
    received = outcomes._time(book.get("received_at"))
    if (book.get("response_sha256") == evidence["book_response_sha256"] and seen and received
            and submitted-age <= seen <= received <= submitted):
        return "wire_verified_best_ask", True
    return "best_ask_wire_unverified", False


def records(connection, start, cutoff):
    submitted = submissions(connection, start, cutoff)
    fixtures = outcomes._fixture_rows(connection, {r["e"]["fixture_key"] for r in submitted}, cutoff)
    scores = outcomes._visible_scores(connection, fixtures, cutoff)
    ids = {r["e"]["market_id"] for r in submitted}
    proofs = defaultdict(list)
    for read in (outcomes._college_proofs, outcomes._basketball_proofs, outcomes._football_proofs):
        for p in read(connection, fixtures, ids, cutoff):
            proofs[p["fixture_key"], p["market_id"], p["token_id"]].append(p)
    result = []
    for r in submitted:
        e, at = r["e"], r["submitted_at"]
        row = fixtures.get(e["fixture_key"])
        market, direction_source = contract(connection, e, row, cutoff)
        league, league_basis = e.get("league"), "as_sent"
        if not league:
            league_basis = "missing"
            if row and row["revision"] == e.get("revision") and row["kickoff"] == outcomes._time(e.get("kickoff")):
                code = row["info"].get("league")
                labels = BASKETBALL_LEAGUES if e["sport"] == "basketball" else LEAGUE_NAMES
                league = labels.get(code)
                if league:
                    league_basis = "registered_fixture"
        score = scores.get((e["fixture_key"], e["revision"]))
        kickoff, quote_at = outcomes._time(e.get("kickoff")), outcomes._time(e.get("quoted_at"))
        semantic = direction_source in {"registered_football_market_and_token", "registered_basketball_market_and_token",
                                       "frozen_focus_contract_and_side"}
        observed, why = (observed_grade(market, e, score, cutoff) if semantic else (None, direction_source))
        verified = {}
        if semantic:
            position = {"fixture": outcomes._binding(row), "market": market, "entry": {"entered_at": at.isoformat()}}
            for p in proofs[e["fixture_key"], e["market_id"], e["token_id"]]:
                status = outcomes._terminal_status(position, p, cutoff)
                if status is not None:
                    verified[RESULT_NAMES[status]] = {"source": p["source"], "observed_at": p["observed_at"],
                                                     "resolved_at": p["resolved_at"], "proof_sha256": digest(p)}
        grade, basis = observed or "unresolved", "official_score" if observed in {"won", "lost"} else "none"
        terminal = next(iter(verified)) if len(verified) == 1 else None
        if (len(verified) > 1 or observed == "conflict" or observed in {"won", "lost"} and terminal and terminal != observed
                or observed in {"cancelled", "postponed"} and terminal in {"won", "lost"}):
            grade, basis, why = "conflict", "none", "score_or_payout_conflict"
        elif terminal:
            grade = terminal
            basis = "official_and_exchange" if observed == terminal else "exchange_terminal"
            why = "verified_terminal"
        if not kickoff or not quote_at or not quote_at <= at < kickoff:
            grade, basis, why = "unresolved", "none", "pregame_clock_unverified"
        elif kickoff >= cutoff:
            grade, basis, why = "unplayed", "none", "kickoff_after_cutoff"
        elif grade == "postponed":
            grade = "unresolved"
        elif grade == "unresolved" and observed is None and why == "no_matching_final_score":
            why = "no_matching_final_or_contract_payout"
        money = recommendation_quality_books.market_quote(connection, e, at)
        ask_source, usable_ask = ask_evidence(e, money, at)
        price, rate = e.get("price"), e.get("fee_rate")
        valid_cost = outcomes._number(price) is not None and 0 < outcomes._number(price) < 1 and (
            outcomes._number(rate) is not None and 0 <= outcomes._number(rate) <= 1)
        accepted = bool(r["state"] == "accepted" and r["has_receipt"] and r["confirmed_at"] and r["confirmed_at"] <= cutoff)
        fields = ("sport", "league", "fixture_key", "revision", "kickoff", "home", "away", "direction", "line",
                  "market_id", "condition_id", "token_id", "model_version", "price", "fee_rate", "valid_until",
                  "conservative_probability", "value_tier", "expected_roi", "conservative_roi")
        result.append({**{k: e.get(k) for k in fields}, "selected_at": r["starts_at"], "submitted_at": at,
                       "league": league, "league_as_sent": e.get("league"), "league_basis": league_basis,
                       "accepted": accepted, "confirmed_at": r["confirmed_at"] if accepted else None,
                       "delivery_state": "accepted" if accepted else "verified_not_invoked" if r["not_invoked"] else "unconfirmed",
                       "job_sha256": digest(r["key"]), "selection_ordinal": r["ord"], "evidence_sha256": digest(e),
                       "quote_at": quote_at, "market_kind": market["kind"], "side": market["direction"],
                       "team_side": market["team_side"], "direction_source": direction_source,
                       "outcome": grade, "grade_reason": why, "settlement_basis": basis,
                       "match_id": e.get("official_id") or (score or {}).get("official_id"),
                       "official_score": {k: score[k] for k in ("home_score", "away_score", "basis", "observed_at")}
                       if score and score.get("state") == "final" and score.get("verified") else None,
                       "official_proof_sha256": digest(score) if score else None,
                       "terminal_payout": {"won": 1, "lost": 0, "split": 0.5}.get(terminal),
                       "terminal_proof": verified.get(terminal), "model_probability": e.get("probability"),
                       "market_probability": money["probability"], "market_probability_basis": money["basis"],
                       "price_basis": e.get("price_basis"), "best_ask_verified": usable_ask,
                       "best_ask_evidence": ask_source, "best_ask_wire_verified": ask_source == "wire_verified_best_ask",
                       "market_quote": money, "fee_per_share": gates.fee_cost(float(price), float(rate)) if valid_cost else None})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=datetime.fromisoformat, default=CUTOFF-timedelta(days=14))
    parser.add_argument("--cutoff", type=datetime.fromisoformat, default=CUTOFF)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.cutoff.tzinfo or not args.start.tzinfo or args.start >= args.cutoff:
        parser.error("an ordered timezone-aware UTC interval is required")
    with store_psycopg.connect_sports_paper_peer(read_only=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        result = records(conn, args.start, args.cutoff)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump({"start": args.start.isoformat(), "cutoff": args.cutoff.isoformat(), "submissions": result},
                  output, ensure_ascii=False, indent=2, default=str, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    main()
