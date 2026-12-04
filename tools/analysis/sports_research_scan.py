"""Evaluate the registered sports fixture inventory using public originals and prospective database clocks."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_store as study, operating_sports_capture as capture
from polymarket_alpha_lab.papersim import prediction_market_reference
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_scan.prediction_report import basketball_predictions, college_forecasts
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.euro_soccer_store import PublicFetchError
from polymarket_alpha_lab.papersim.football_evidence.database import FIXTURE_FRESHNESS
from polymarket_alpha_lab.papersim.football_scan.prediction_report import football_predictions
from polymarket_alpha_lab.papersim.sports_settlement import college
from polymarket_alpha_lab.papersim.source_pauses import CacheEvents
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed, connect_sports_paper_peer

from .handicap_discovery import check_fixture_event
from .sports_research_europe import league_status
from .sports_research_fill import evaluate_market
from . import sports_research_positions as positions


def fixture_rows(runtime, at, hours, keys=None, leagues=None):
    # Keep cancellations and model gaps in the denominator. Discovery-only fixtures have decisions too.
    return runtime.execute("""
        SELECT f.id,f.revision,f.kickoff,f.fixture_state,f.last_seen,f.missing_scans,f.info,
               a.source_id AS registered_source_id
          FROM football_notify.fixture f LEFT JOIN football_notify.fixture_alias a
            ON a.source_id=f.info->>'id' AND a.fixture_key=f.id
         WHERE f.first_seen<=%s AND f.kickoff> %s AND f.kickoff<=%s
           AND coalesce(f.info->>'sport','football') IN ('football','basketball')
           AND (%s::text[] IS NULL OR f.id=ANY(%s)) AND (%s::text[] IS NULL OR f.info->>'league'=ANY(%s))
         ORDER BY f.kickoff,f.id
    """, (at, at, at + timedelta(hours=hours), keys, keys, leagues, leagues)).fetchall()


def _serial(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError("non_public_model_field")


def prepare(row, college_row, at):
    info = row["info"]
    fixture = {"fixture_key": row["id"], "revision": row["revision"], "league": info.get("league"),
               "sport": info.get("sport", "football"), "home": info.get("home"), "away": info.get("away"),
               "kickoff": common.utc_iso(row["kickoff"]), "registered_source_id": row["registered_source_id"],
               "fixture_last_seen": common.utc_iso(row["last_seen"]),
               "info": info}
    if row["fixture_state"] != "scheduled" or info.get("state") != "scheduled":
        return fixture, None, "fixture_not_scheduled"
    if (not at - FIXTURE_FRESHNESS <= row["last_seen"] <= at or row["missing_scans"] >= 2
            or common.stamp(info.get("kickoff")) != row["kickoff"] or row["kickoff"] <= at):
        return fixture, None, "fixture_stale_or_changed"
    if info.get("id") != row["id"] and info.get("id") != row["registered_source_id"]:
        return fixture, None, "fixture_source_alias_unverified"
    forecast = None
    if fixture["sport"] == "football":
        projection = football_predictions(info, as_of=at)
        forecast = {"fixture_key": row["id"], "revision": row["revision"], "kickoff": fixture["kickoff"], **projection}
    elif fixture["league"] in college.LEAGUES:
        projection = basketball_predictions(dict(info, id=row["id"]), college_forecast=college_row, as_of=at)
        if college_row:
            forecast = {"college_forecast": json.loads(json.dumps(college_row, default=_serial))}
    else:
        projection = basketball_predictions(info, as_of=at)
    gap = None if projection["probabilities"] else projection.get("reason_code") or projection["reason"]
    return fixture, forecast, gap


def _entry_result(store, runtime, fixture, forecast, event, market_id, batch):
    result = evaluate_market(fixture, {**event, "event": event["payload"], "market_id": market_id},
                             batch, forecast, as_of=datetime.now(UTC))
    model_ref = positions.retain_input(store, fixture, forecast)
    input_ref = {"model": model_ref, "event_receipt": event["receipt_sha256"],
                 "book_receipt": batch["receipt_sha256"], "market_id": market_id}
    seen = common.stamp(fixture["fixture_last_seen"])
    def still_current(at):
        return runtime.execute("""
            SELECT 1 FROM football_notify.fixture WHERE id=%s AND revision=%s AND kickoff=%s
                AND fixture_state='scheduled' AND missing_scans<2 AND last_seen=%s AND last_seen<=%s
            """, (fixture["fixture_key"], fixture["revision"], fixture["kickoff"], seen, at)).fetchone() is not None
    for position in result["positions"]:
        entry = position["entry"]
        entry["valid_until"] = common.utc_iso(min(common.stamp(entry["valid_until"]), seen + FIXTURE_FRESHNESS))
    bookings = [positions.book_position(store, position, input_ref, still_current=still_current)
                for position in result["positions"]]
    # A retry can use newer inputs; keep each independent decision and point back to the first booking.
    evidence = {"evaluated_at": common.utc_iso(datetime.now(UTC)), "input_reference": input_ref,
                "assessment": result, "bookings": bookings}
    decision = [result["status"], result["reasons"], [[s["direction"], s["reasons"]] for s in result["sides"]]]
    key = positions.PREFIX + "reviews/" + common.document_digest([input_ref, decision])
    saved = store.save(key, evidence)
    return {"market_id": market_id, "review_key": key, "status": saved["assessment"]["status"],
            "reasons": saved["assessment"]["reasons"], "bookings": bookings,
            "sides": saved["assessment"]["sides"]}


def _public_contracts(store, info):
    root = common.numeric_id(info.get("root_event_id"))
    if not root:
        candidates = {common.numeric_id(ref.get("id")) for ref in common.rows(info.get("events"))
                      if ref.get("slug") == info.get("base_slug")} - {None}
        root = candidates.pop() if len(candidates) == 1 else None
    if not root:
        return [], "registered_root_event_missing"
    ref = store.fetch(pm.GAMMA_EVENTS_URL + "/" + root)
    event = ref.payload
    try:
        if common.numeric_id(event.get("id")) != root:
            return [], "gamma_event_identity_unverified"
        check_fixture_event(info, {"id": root, "slug": info["base_slug"]}, event)
    except (KeyError, ValueError, TypeError, AttributeError):
        return [], "gamma_event_identity_unverified"
    markets, tokens = [], []
    for raw in common.rows(event.get("markets")):
        if (raw.get("sportsMarketType") != "moneyline" or not common._open_market(raw)
                or common.stamp(raw.get("gameStartTime")) != common.stamp(info["kickoff"])):
            continue
        try:
            pair = common._contract_pairs(raw)
        except ValueError:
            continue
        mid = common.numeric_id(raw.get("id"))
        if mid and len(pair) == 2:
            markets.append(mid)
            tokens.extend(token for _, token in pair)
    if not tokens:
        return [], "open_match_winner_missing"
    if len(set(tokens)) != len(tokens) or len(tokens) > capture.MAX_BATCH:
        return [], "single_batch_contracts_ambiguous"
    book = store.fetch(pm.CLOB_BASE_URL + "/books", [{"token_id": token} for token in sorted(tokens)])
    return [{"market_id": mid, "event_receipt": ref.receipt_sha256, "book_receipt": book.receipt_sha256}
            for mid in markets], None


def _targets(refs, row, reader):
    info = row["info"]
    event_ids = {common.numeric_id(ref.get("id")) for ref in common.rows(info.get("events"))}
    event_ids.add(common.numeric_id(info.get("root_event_id")))
    for ref in refs:
        if ref.get("fixture_key"):
            if (ref["fixture_key"], ref["revision"]) == (row["id"], row["revision"]):
                yield ref
        elif ref["league"] == info.get("league") and common.stamp(ref["kickoff"]) == row["kickoff"]:
            identity = capture.operating_identity(info)
            if all(ref[k] == identity[k] for k in ("fixture_id", "home_id", "away_id")):
                yield ref
            elif (ref["fixture_id"].startswith("operating/") or identity["fixture_id"].startswith("operating/")) and (
                  ref.get("event_receipt") and common.numeric_id(
                    reader(ref["event_receipt"])["payload"].get("id")) in event_ids - {None}):
                yield ref


def scan(store, runtime, *, hours=24, keys=None, leagues=None, refs=(), capture_now=False, window_only=False):
    beginning = datetime.now(UTC)
    rows = fixture_rows(runtime, beginning, hours, keys, leagues)
    forecasts = college_forecasts(runtime, rows, beginning, pending_only=True)
    reader = lru_cache(maxsize=16)(lambda digest: positions.read_response(store, digest))
    results = []
    refused = None
    for row in rows:
        fixture, forecast, gap = prepare(row, forecasts.get(row["id"]), datetime.now(UTC))
        item = {k: fixture[k] for k in ("fixture_key", "sport", "league", "home", "away", "kickoff", "revision")}
        item.update(reason=gap, markets=[])
        choices = list(_targets(refs, row, reader))
        if window_only and not choices:
            continue
        results.append(item)
        if window_only:
            item["windows"] = sorted({c["window_sha256"] for c in choices})
        if gap:
            continue
        gaps = sorted({c["gap"] for c in choices if c.get("gap")})
        choices = [c for c in choices if not c.get("gap")]
        if capture_now and not choices:
            pause_key, paused, _, _ = study.source_state(store, positions.PUBLIC_PAUSE)
            _, upstream, _, _ = study.source_state(CacheEvents(runtime), prediction_market_reference.PAUSE)
            refused = refused or paused or upstream
            if refused:
                item["reason"] = "public_source_paused"
                continue
            try:
                choices, item["reason"] = _public_contracts(store, fixture["info"])
            except PublicFetchError as exc:
                item["reason"] = exc.category
                refusal = exc.http_status in (401, 403, 429) or exc.category in {"html_instead_of_event","html_instead_of_book"}
                if refusal or exc.category in {"invalid_response", "invalid_media_type"}:
                    refused = {"category": exc.category, "http_status": exc.http_status,
                               "failed_utc": common.utc_iso(datetime.now(UTC))}
                    if refusal:
                        store.save(pause_key, refused)
                continue
            except (json.JSONDecodeError, UnicodeDecodeError):
                item["reason"] = "public_source_returned_invalid_data"
                refused = {"category": item["reason"], "http_status": None}
                continue
        if not choices:
            item["reason"] = item["reason"] or (gaps[0] if gaps else "no_same_batch_winner_receipt")
            continue
        # The database may have issued a new schedule revision while acquiring market evidence.
        current_at = datetime.now(UTC)
        fresh = fixture_rows(runtime, current_at, hours, [row["id"]])
        if len(fresh) != 1 or fresh[0]["revision"] != row["revision"] or fresh[0]["kickoff"] != row["kickoff"]:
            item["reason"] = "fixture_changed_before_decision"
            continue
        fixture, forecast, gap = prepare(fresh[0], forecasts.get(row["id"]), current_at)
        if gap:
            item["reason"] = gap
            continue
        for ref in choices:
            outcome = _entry_result(store, runtime, fixture, forecast, reader(ref["event_receipt"]), ref["market_id"],
                                    reader(ref["book_receipt"]))
            item["markets"].append(outcome)
        bookings = {b["status"] for market in item["markets"] for b in market["bookings"]}
        if "booked" in bookings:
            item["reason"] = "research_position_recorded"
        elif "already_booked" in bookings:
            item["reason"] = "position_already_exists"
        else:
            item["reason"] = "winner_screened_no_entry"
    return {"began_at": common.utc_iso(beginning), "as_of": common.utc_iso(datetime.now(UTC)),
            "research_amount_cny": 0, "counts": dict(Counter(r["reason"] for r in results)),
            "fixtures": results, "source_refusal": refused}


def consume(root):
    with closing(connect_managed(root)) as db, closing(connect_sports_paper_peer(read_only=True)) as runtime:
        store = capture.MarketStore(db)
        now = datetime.now(UTC)
        refs = list(positions.recent_windows(store, now))
        report = scan(store, runtime, hours=2, leagues=sorted({r["league"] for r in refs}),
                      refs=refs, window_only=True) if refs else {"fixtures": [], "counts": {}}
        bound = set()
        for item in report["fixtures"]:
            for digest in item["windows"]:
                bound.add(digest)
                key = positions.PREFIX + "window-decisions/" + digest + "/" + common.document_digest(item["fixture_key"])
                store.save(key, item)
        unmatched = {r["window_sha256"]: r for r in refs if r["window_sha256"] not in bound}
        for digest, ref in unmatched.items():
            key = positions.PREFIX + "window-decisions/" + digest + "/unbound"
            store.save(key, {k: ref[k] for k in ("league","fixture_id","kickoff","slot","window_sha256")}
                       | {"reason": "current_fixture_identity_unmatched"})
        return {"window_contracts": sum("market_id" in r for r in refs), "unmatched_windows": len(unmatched),
                "decisions": report["counts"], "settlement": positions.settle_open(store, runtime, now),
                "european_research": league_status(store, now)}


def _digest(ref):
    return ref["receipt_sha256"] if isinstance(ref, dict) else ref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inventory","capture","receipts","consume","settle"))
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--hours", type=int, choices=range(1, 73), default=24, metavar="1..72")
    parser.add_argument("--fixture", action="append")
    parser.add_argument("--league", action="append")
    parser.add_argument("--packet", type=Path)
    args = parser.parse_args()
    refs = []
    if args.action == "receipts":
        if not args.packet:
            parser.error("receipts requires a packet containing registered receipt keys")
        packet = json.loads(args.packet.read_bytes())
        refs = [{"fixture_key": row["fixture_id"], "revision": row["revision"], "market_id": row["market_id"],
                 "event_receipt": _digest(row["event_receipt"]), "book_receipt": _digest(packet["book_receipt"])}
                for row in packet["fixtures"] if row.get("event_receipt") and packet.get("book_receipt")]
        args.fixture = sorted({r["fixture_key"] for r in refs})
    if args.action == "consume":
        report = consume(args.study_root)
    else:
        with closing(connect_managed(args.study_root)) as db, closing(connect_sports_paper_peer(read_only=True)) as runtime:
            store = capture.MarketStore(db)
            if args.action == "settle":
                report = positions.settle_open(store, runtime, datetime.now(UTC))
            else:
                report = scan(store, runtime, hours=args.hours, keys=args.fixture, leagues=args.league,
                              refs=refs, capture_now=args.action == "capture")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
