"""Weekly per-queue strategy diagnostics on the B1 candidates and CNY paper entries."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from . import evaluation, fees, ledger, settle, sports_paper_pricing, store_psycopg
from . import strategy_diagnostics as stats
from .adapters import polymarket


def queue_tables(records):
    counts, bases = Counter(), Counter()
    information, realization, wire_asks = {}, [], []
    seen = set()
    for row in records:
        counts["source_rows"] += 1
        if not row["kickoff"]:
            counts["missing_kickoff"] += 1
            continue
        if row["market"] is None or row["side"] is None:
            counts["missing_market_or_side"] += 1
            continue
        if row["model"] is None or row["payout"] is None:
            counts["missing_model_or_natural_payout"] += 1
            continue
        # The same fixture can have multiple contracts, sides and model queues.
        key = (row["queue"], row["fixture"], row["market"])
        direction = (*key, row["side"])
        if direction in seen:
            counts["repeated_side"] += 1
            continue
        seen.add(direction)
        model, payout = float(row["model"]), float(row["payout"])
        base = {"model": [model, 1 - model], "outcome": 0 if payout == 1 else 1,
                "block": stats.kickoff_week(row["kickoff"])}
        if row["mid"] is not None and 0 < float(row["mid"]) < 1 and payout in (0, 1):
            mid = float(row["mid"])
            information.setdefault(key, {**base, "market": [mid, 1 - mid]})
        else:
            counts["missing_mid_or_binary_outcome"] += 1
        if row["price"] is None or row["rate"] is None:
            counts["missing_price_or_fee"] += 1
            continue
        basis = row["price_basis"]
        bases[basis] += 1
        priced = {**base, "payouts": [payout, 1 - payout], "entry": [float(row["price"]), None],
                  "fee_rates": [float(row["rate"])] * 2}
        realization.append(priced)
        if basis == "wire_verified_best_ask":
            wire_asks.append(priced)
    return {"coverage": dict(counts), "price_basis_rows": dict(bases),
            "information": stats.information(list(information.values())),
            "realization": stats.realization(realization),
            "wire_verified_best_ask_realization": stats.realization(wire_asks)}


def _layers(records):
    grouped = {"repository_scan": defaultdict(list), "small_cny": defaultdict(list)}
    for row in records:
        grouped[row["layer"]][row["queue"]].append(row)
    return {
        layer: {"queues": {name: queue_tables(rows) for name, rows in sorted(queues.items())},
                "all": queue_tables([r for rows in queues.values() for r in rows])}
        for layer, queues in grouped.items()}


def weekly_report(records, start, until, *, cumulative_since=None):
    if start.weekday() or start.tzinfo != UTC or start.time() != time.min:
        raise ValueError("week must begin at Monday 00:00 UTC")
    if not start < until <= start + timedelta(days=7):
        raise ValueError("end must fall within the selected UTC week")
    if cumulative_since is not None and (cumulative_since.tzinfo != UTC or cumulative_since > start):
        raise ValueError("cumulative start must be UTC and no later than the selected week")
    cumulative, current = [], []
    for row in records:
        at = row["kickoff"] or row.get("evaluated_at")
        if at is None or at >= until or (cumulative_since is not None and at < cumulative_since):
            continue
        cumulative.append(row)
        if at >= start:
            current.append(row)
    layers = _layers(current)
    return {"week_start_utc": start.isoformat(), "as_of_utc": until.isoformat(), "layers": layers,
            "cumulative": {"since_utc": cumulative_since.isoformat() if cumulative_since else None,
                           "as_of_utc": until.isoformat(),
                           "layers": layers if len(current) == len(cumulative) else _layers(cumulative)}}


def _entry_quote(conn, position, signal):
    """Use the exact response, array index, token, clock and price saved on this position."""
    digest = signal.get("book_response_sha256")
    if digest is None:
        basis = ("reported_best_ask_without_wire" if signal.get("price_basis") == "best_ask"
                 else "legacy_booked_price")
        return None, basis
    receipt = conn.execute("""
        SELECT raw_body, first_received_at FROM football_notify.paper_book_response
        WHERE response_sha256 = %s
    """, (digest,)).fetchone()
    if receipt is None or receipt["first_received_at"] > position["opened_at"]:
        raise ValueError("weekly position book receipt missing at entry time")
    raw = bytes(receipt["raw_body"])
    if sha256(raw).hexdigest() != digest:
        raise ValueError("weekly position book response digest mismatch")
    body = json.loads(raw)
    index = signal["book_response_index"]
    if type(index) is int and index == -1 and isinstance(body, dict):
        book = body
    elif type(index) is int and isinstance(body, list) and 0 <= index < len(body):
        book = body[index]
    else:
        raise ValueError("weekly position book array index mismatch")
    token, condition = position["token_id"], position["condition_id"]
    parsed = polymarket._parse_order_book(token, book)
    evidence = sports_paper_pricing.book_evidence(book, token_id=token, condition_id=condition,
                                                  observed_at=parsed.book_observed_at)
    fields = ("book_snapshot_sha256", "book_token_id", "book_condition_id",
              "book_observed_at", "best_ask_price", "best_ask_size")
    if (not evidence or any(evidence[k] != signal.get(k) for k in fields)
            or Decimal(evidence["best_ask_price"]) != position["price"]):
        raise ValueError("weekly position book, side or recorded ask disagrees")
    bid, ask = parsed.best_bid, parsed.best_ask
    mid = (bid.price + ask.price) / 2 if bid and ask and 0 < bid.price < ask.price < 1 else None
    return mid, "wire_verified_best_ask"


def small_cny(conn, start, until):
    positions = conn.execute("""
        SELECT sport, fixture_key, model_version, market_id, outcome, kickoff, price, fee_rate,
               model_probability, result, resolved_at, opened_at, token_id, condition_id,
               settlement_evidence->'signal' AS signal
        FROM football_notify.sports_portfolio_position
        WHERE kickoff >= %s AND kickoff < %s AND opened_at < %s AND opened_at < kickoff
        ORDER BY opened_at, round_order
    """, (start, until, until))
    for p in positions:
        signal = p["signal"] or {}
        mid, basis = _entry_quote(conn, p, signal)
        valid_result = p["resolved_at"] and p["resolved_at"] <= until
        yield {"layer": "small_cny", "queue": "/".join((p["sport"], p["model_version"],
                                                        signal.get("market_kind") or "unknown")),
               "fixture": p["fixture_key"], "market": p["market_id"], "side": p["outcome"],
               "kickoff": p["kickoff"], "model": p["model_probability"], "mid": mid,
               "price": p["price"], "price_basis": basis, "rate": p["fee_rate"],
               "payout": {"win": 1, "loss": 0, "split": 0.5}.get(p["result"]) if valid_result else None}


def repository_scan(conn, start, until):
    from .cli import _decision_mid, _result_dicts

    with conn.cursor() as cur:
        cur.execute("""
            SELECT c.candidate_id,c.condition_id,c.market_id,c.market_slug,c.event_key,c.event_start_at,c.side,
                   c.model_name,c.model_version,c.market_type,c.market_kind,c.median_probability,c.input_payload,
                   p.mid,p.bid,p.ask,p.model_probability,e.price,e.fee_rate,c.evaluated_at
            FROM papersim.candidates c LEFT JOIN papersim.entries e
              ON c.candidate_id=e.candidate_id AND e.entered_at<=%s
            LEFT JOIN LATERAL (SELECT mid,bid,ask,model_probability FROM papersim.candidate_price_evidence
              WHERE candidate_id=c.candidate_id AND evidence_role='DECISION' AND side=c.side
                AND observed_at<=c.evaluated_at
              ORDER BY evidence_id LIMIT 1) p ON true
            WHERE coalesce(c.event_start_at,c.evaluated_at) >= %s AND coalesce(c.event_start_at,c.evaluated_at)<%s
            AND c.evaluated_at<%s AND (c.event_start_at IS NULL OR c.evaluated_at<c.event_start_at)
            ORDER BY c.evaluated_at,c.candidate_id""", (until, start, until, until))
        candidates = _result_dicts(cur)
        cur.execute("""
            SELECT condition_id,market_id,market_slug,outcome,outcome_id,source_kind,observed_at,confirmed_at
            FROM papersim.market_outcomes WHERE observed_at<=%s AND (confirmed_at IS NULL OR confirmed_at<=%s)
        """, (until, until))
        outcomes = settle.index_captured_outcomes(_result_dicts(cur))
    for c in candidates:
        identity = settle.MarketIdentity.from_row(c)
        selected = settle.select_entry_outcome(c["candidate_id"], c["evaluated_at"], identity,
                                               settle.captured_for_identity(outcomes, identity))
        payout = None
        if selected and selected.outcome in ledger.NATURAL_OUTCOMES and c["side"]:
            payout = int(evaluation.natural_hit(c["side"], selected.outcome))
        elif selected and selected.outcome == "SPLIT":
            payout = 0.5
        rate = c["fee_rate"]
        if rate is None:
            category = (c["input_payload"] or {}).get("fee_category")
            if category:
                rate = fees.taker_fee_rate(category)
        queue = "/".join(str(k or "unknown") for k in (c["model_name"], c["model_version"],
                                                        c["market_type"] or c["market_kind"]))
        yield {"layer": "repository_scan", "queue": queue, "fixture": c["event_key"],
               "market": c["condition_id"] or c["market_id"] or c["market_slug"], "side": c["side"],
               "kickoff": c["event_start_at"], "evaluated_at": c["evaluated_at"],
               "model": (c["model_probability"] if c["model_probability"] is not None
                                                        else c["median_probability"]),
               "mid": _decision_mid(c), "price": c["price"] if c["price"] is not None else c["ask"],
               "price_basis": "recorded_entry" if c["price"] is not None else "decision_ask",
               "rate": rate, "payout": payout}


def managed_week(root, start, until, *, cumulative_since=None):
    rows = []
    for opener, read in ((lambda: store_psycopg.connect_managed(root), repository_scan),
                         (lambda: store_psycopg.connect_sports_paper_peer(read_only=True), small_cny)):
        with closing(opener()) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows.extend(read(conn, cumulative_since or datetime.min.replace(tzinfo=UTC), until))
    return weekly_report(rows, start, until, cumulative_since=cumulative_since)
