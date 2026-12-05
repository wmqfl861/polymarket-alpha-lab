"""Prepare and record a B1 paper scan from a single scheduled fixture and one CLOB /books batch."""

import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab import replay
from polymarket_alpha_lab.papersim import (
    cli, euro_soccer_store as archive, gates, named_soccer_total, operating_sports_capture as operating,
    pipeline, scan, snapshots, sports_focus_archive, store_psycopg as pg,
)
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.football_admission.calendar import MODEL_AGE
from polymarket_alpha_lab.papersim.football_evidence import public_data as feed
from polymarket_alpha_lab.papersim.football_scan import clubs
from polymarket_alpha_lab.papersim.optimize.provider import RegistryProvider
from polymarket_alpha_lab.papersim.optimize.shadow import SnapshotShadowSource


def require(value, reason):
    if not value:
        raise ValueError(reason)


def ref(response):
    return {"sha256": response.sha256, "receipt_sha256": response.receipt_sha256,
            "received_at": response.received_at.isoformat(), "byte_length": len(response.raw)}


def latest_lineup_capture(connection, fixture_key, revision):
    # A later rejection or unfinished collection must not fall back to an older success.
    rows = connection.execute("""
        SELECT j.fixture_key, j.revision, a.key AS minute, a.value AS attempt
          FROM job j CROSS JOIN LATERAL jsonb_each(j.detail->'confirmed_lineup_attempts') a
         WHERE j.fixture_key=%s AND j.revision=%s AND j.stage='t30'
         ORDER BY a.key DESC LIMIT 2
    """, (fixture_key, revision)).fetchall()
    if not rows or (len(rows) == 2 and rows[0]["minute"] == rows[1]["minute"]):
        return None
    return dict(rows[0])


def latest_forward_lineup(connection, fixture_key, revision):
    # The two sides and other total lines can share one official match-details capture.
    rows = connection.execute("""
        SELECT DISTINCT fixture_key,fixture_revision AS revision,league,kickoff,observed_at,
               evidence->>'fixture_id' AS fixture_id, evidence->>'fixture_source_url' AS source,
               evidence->>'fixture_observed_at' AS fetched_at, evidence->'lineup_sources' AS sources,
               evidence->'lineup_review' AS review
          FROM football_forward_observation
         WHERE fixture_key=%s AND fixture_revision=%s AND model_version=%s AND market_kind='total'
         ORDER BY observed_at DESC LIMIT 2
    """, (fixture_key, revision, pipeline.MODEL_VERSION_SOCCER)).fetchall()
    if not rows or (len(rows) == 2 and rows[0]["observed_at"] == rows[1]["observed_at"]):
        return None
    return dict(rows[0], kickoff=rows[0]["kickoff"].isoformat(), observed_at=rows[0]["observed_at"].isoformat())


def lineup_news(source, cutoff):
    """Rebuild the existing domestic lineup check from the sealed, revision-bound official capture."""
    info = source["fixture"]
    capture = feed.record(source.get("lineup_capture"))
    revision = source.get("fixture_revision")
    if (type(revision) is not int or capture.get("revision") != revision
            or capture.get("fixture_key") != info["id"] or info.get("league") not in feed.MODELED_LEAGUES):
        return None, {"basis": "lineup_capture_missing_or_revision_changed"}
    attempt = capture.get("attempt")
    if not isinstance(attempt, dict) or attempt.get("status") != "captured" or attempt.get("reason") != "lineups_confirmed":
        return None, {"basis": "latest_lineup_attempt_unconfirmed"}
    current = feed.record(attempt.get("evidence"))
    fixture_id = info.get("fixture_id")
    league_id = str(clubs.COMPETITIONS[info["league"]].fotmob_id)
    if (not fixture_id or info.get("fotmob_league_id") != league_id or attempt.get("league_id") != league_id
            or attempt.get("fixture_id") != fixture_id
            or attempt.get("team_ids") != [info.get("fotmob_home_id"), info.get("fotmob_away_id")]
            or not feed._same_lineup_fixture(info, current) or current.get("source") != clubs.details_url(fixture_id)):
        return None, {"basis": "lineup_identity_unverified"}
    kickoff = feed.stamp(info["kickoff"])
    at = feed.published_lineup_time(info, current)
    started = feed.stamp(attempt.get("attempted_at"))
    recorded = feed.stamp(attempt.get("recorded_at"))
    observed = feed.stamp(source.get("read_at"))
    if (not all((kickoff, at, started, recorded, observed))
            or feed.stamp(capture.get("minute")) != started.replace(second=0, microsecond=0)
            or feed.stamp(attempt.get("kickoff")) != kickoff
            or not started <= at <= recorded <= observed <= cutoff < kickoff):
        return None, {"basis": "lineup_clock_or_digest_unverified"}
    # Bind the clocked capture to the fixture's published XI and its original opening.
    first = info.get(feed.INITIAL_CONFIRMED_LINEUP)
    opening = feed.confirmed_review_opening(info)
    if (current != info.get(feed.CONFIRMED_BASELINE) or not opening or opening > at
            or (first is not None and feed.published_lineup_time(info, first) != opening)):
        return None, {"basis": "confirmed_lineup_reference_unverified"}
    review = None
    if cutoff >= kickoff - feed.LINEUP_BASELINE_CUTOFF:
        # T-30 stores a hash of the independently downloaded *current* XI. Recover
        # unchanged lineup contents from the original capture only if the complete
        # signed payload reproduces that hash with the recorded observation clock.
        opening = kickoff - feed.LINEUP_BASELINE_CUTOFF
        report = feed.record(source.get("forward_lineup"))
        review = feed.record(report.get("review"))
        fetched = feed.stamp(report.get("fetched_at"))
        evaluated = feed.stamp(report.get("observed_at"))
        if (report.get("fixture_key") != info["id"] or report.get("revision") != revision
                or report.get("league") != info["league"] or report.get("fixture_id") != fixture_id
                or feed.stamp(report.get("kickoff")) != kickoff or report.get("source") != current["source"]
                or report.get("sources") != [current["source"]] or fetched != feed.stamp(review.get("current_at"))
                or not fetched or not evaluated or not at < opening <= fetched <= evaluated <= observed):
            return None, {"basis": "forward_lineup_observation_unverified"}
        payload = {k: v for k, v in current.items() if k != "sha256"}
        payload["observed_at"] = review["current_at"]
        current = dict(payload, sha256=feed.document_digest(payload))
        if current["sha256"] != review.get("current_digest"):
            return None, {"basis": "forward_lineup_digest_unverified"}
        at = fetched
    if cutoff - at > feed.BOOK_AGE:
        return None, {"basis": "lineup_expired"}
    audit = {}
    check, _ = feed._news(info, current, opening, lambda: cutoff, audit=audit)
    if review is not None and audit != review:
        return None, {"basis": "forward_lineup_review_mismatch"}
    return check, audit


def recheck_positive_lineup(inputs):
    previous = inputs.get("lineup_review", {})
    if previous.get("basis") not in {"verified", "verified_team_history"}:
        return
    # A retry can see a reschedule, a newer failed check, or evidence expiry even
    # while its original book is still fresh. Only replay a still-current claim.
    revision = inputs["fixture_revision"]
    with pg.connect_sports_paper_peer(read_only=True) as peer, peer.transaction():
        peer.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        row = peer.execute("""
            SELECT info FROM fixture WHERE id=%s AND revision=%s AND kickoff=%s
                AND fixture_state='scheduled' AND missing_scans<2
        """, (inputs["fixture_key"], revision, inputs["kickoff"])).fetchone()
        require(row is not None, "fixture_revision_changed_use_new_operation")
        capture = latest_lineup_capture(peer, inputs["fixture_key"], revision)
        forward = latest_forward_lineup(peer, inputs["fixture_key"], revision)
        now = peer.execute("SELECT clock_timestamp() AS observed").fetchone()["observed"]
        current, audit = lineup_news({"fixture": row["info"], "fixture_revision": revision,
                                      "lineup_capture": capture, "forward_lineup": forward, "read_at": now.isoformat()}, now)
    require(current and current.concordant and audit == previous, "lineup_evidence_changed_use_new_operation")


def require_current_quote(inputs, at):
    quote = datetime.fromisoformat(inputs["originals"]["clob_batch"]["received_at"])
    require(at < datetime.fromisoformat(inputs["kickoff"])
            and 0 <= (at - quote).total_seconds() <= inputs["book_age_policy"]["max_receipt_age_seconds"],
            "archived_quote_too_old_for_new_scan_use_new_operation")


def directed_scan_clock(connection, inputs):
    audit = inputs.get("lineup_review", {})
    check_start = audit.get("basis") in {"verified", "verified_team_history"}

    def clock():
        nonlocal check_start
        if not check_start:
            return datetime.now(UTC)
        # run_scan's first clock value is the timestamp assigned to new managed entries.
        # Its later clock reads also date terminal receipts, which can arrive after expiry.
        recheck_positive_lineup(inputs)
        at = pg.d1_database_time(connection)
        checked = feed.stamp(audit.get("current_at"))
        cutoff = datetime.fromisoformat(inputs["cutoff"])
        require(checked and checked <= cutoff <= at and at - checked <= feed.BOOK_AGE,
                "lineup_evidence_expired_at_entry_use_new_operation")
        require_current_quote(inputs, at)
        check_start = False
        return at

    return clock


def model_inputs(connection, fixture_key, kickoff, as_of):
    row = connection.execute(
        """SELECT info,revision FROM fixture WHERE id=%s AND kickoff=%s AND fixture_state='scheduled'
           AND missing_scans<2""", (fixture_key, kickoff)).fetchall()
    require(len(row) == 1 and kickoff > as_of, "scheduled_fixture_missing_or_ambiguous")
    info = dict(row[0]["info"])
    code = info["league"]
    require(code in clubs.COMPETITIONS, "unsupported_domestic_league")
    year = kickoff.year - (kickoff.month < 7)
    blocks = connection.execute(
        """SELECT payload->'seasons'->%s AS current, payload->'seasons'->%s AS prior
           FROM source_cache WHERE cache_key='feed/1'""", (f"{code}:{year}", f"{code}:{year-1}")).fetchone()
    require(blocks and blocks["current"] and blocks["prior"], "cached_fixture_history_missing")
    current, prior = blocks["current"], blocks["prior"]
    for block in (current, prior):
        require(feed.stamp(block["calendar_at"]) <= as_of, "cached_fixture_history_after_read")
    match = clubs._match_fixture(info, current["calendar"])
    require(match and match[1]["state"] == "scheduled", "independent_fixture_unverified")
    fixture_id, game = match
    info.update(fixture_id=fixture_id, fotmob_home_id=game["home_id"], fotmob_away_id=game["away_id"])
    model = clubs._fixture_model(info, game, (year, clubs.COMPETITIONS[code]), current, prior, as_of)
    if model:
        info["model"] = model
    else:
        info.pop("model", None)
    # Seal precisely the non-secret data used to reproduce the cached model; no upstream call.
    fields = ("calendar", "results", "calendar_at", "calendar_sha256", "source", "seed_sha256")
    inputs = {name: {key: block.get(key) for key in fields}
              for name, block in (("current", current), ("prior", prior))}
    revision = row[0]["revision"]
    capture = latest_lineup_capture(connection, fixture_key, revision)
    forward = latest_forward_lineup(connection, fixture_key, revision)
    return info, {"fixture": info, "cached_history": inputs, "read_at": as_of.isoformat(),
                  "fixture_revision": revision, "lineup_capture": capture, "forward_lineup": forward}


def contracts_for_fixture(store, info, line):
    matches, originals = [], []
    kickoff = feed.stamp(info["kickoff"])
    for slug, event_id in feed._gamma_event_refs(info, expanded=True):
        if event_id is None:
            continue
        got = store.fetch(pm.GAMMA_EVENTS_URL + "/" + event_id)
        originals.append(ref(got))
        require(operating.event_matches(info, {"slug": slug, "id": event_id}, got.payload, feed, None),
                "gamma_fixture_identity_or_state_changed")
        for market in feed._event_markets(info, got.payload, kickoff):
            if market.kind != "total" or market.line != line:
                continue
            named = named_soccer_total.bind(got.payload, market.raw)
            require(named and named.matches_teams(info["home"], info["away"]), "named_total_terms_unproved")
            matches.append((market, named, str(event_id), got))
    require(len(matches) == 1, "single_fixture_total_missing_or_ambiguous")
    return matches[0], originals


def receipt_inputs(store, key, fixture_key, kickoff, line, policy, config_sha):
    existing = store.latest(key)
    if existing is not None:
        require((existing["fixture_key"], existing["kickoff"], existing["line"]) ==
                (fixture_key, kickoff.isoformat(), line), "operation_key_already_used_for_different_fixture")
        require(existing["config_sha256"] == config_sha, "scan_config_mismatch")
        return existing
    source = store.latest(key + "/model-inputs")
    if source is None:
        with pg.connect_sports_paper_peer(read_only=True) as peer, peer.transaction():
            peer.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            observed = peer.execute("SELECT clock_timestamp() AS observed").fetchone()["observed"]
            _, model_inputs_doc = model_inputs(peer, fixture_key, kickoff, observed)
        source = store.save(key + "/model-inputs", model_inputs_doc)
    info = source["fixture"]
    require(info.get("id") == fixture_key and feed.stamp(info["kickoff"]) == kickoff,
            "archived_model_input_fixture_mismatch")
    model_ref = sha256(archive.document_bytes(key + "/model-inputs", source)).hexdigest()
    (market, named, event_id, response), events = contracts_for_fixture(store, info, line)
    tokens = {named.over, named.under}
    got = store.fetch(pm.CLOB_BASE_URL + "/books", [{"token_id": token} for token in sorted(tokens)])
    require(isinstance(got.payload, list) and len(got.payload) == 2, "same_batch_pair_missing")
    rows = {row.get("asset_id"): row for row in got.payload if isinstance(row, dict)}
    require(rows.keys() == tokens and all(row.get("market") == market.condition_id for row in rows.values()),
            "batch_token_or_condition_mismatch")
    books = {token: pm._parse_order_book(token, row) for token, row in rows.items()}
    asks = {token: book.best_ask.price if book.asks else None for token, book in books.items()}
    cutoff = pg.d1_database_time(store.conn)
    require(response.received_at <= got.received_at <= cutoff < kickoff, "capture_not_before_kickoff")
    projection = feed._model_projection(info, cutoff)
    news, lineup_audit = lineup_news(source, cutoff)
    model = info.get("model", {})
    receipts = {"gamma": events, "selected_gamma": ref(response), "clob_batch": ref(got),
                "cached_model_inputs": model_ref}
    candidates, measured = [], []
    league = clubs.COMPETITIONS[info["league"]].model_league
    rate = feed._fee_rate(market.raw)
    require(rate is not None, "market_fee_schedule_unverified")
    liquidity = feed.number(market.raw.get("liquidityNum"))
    fee_category = "sports"
    sides = (("YES", named.over, "over"), ("NO", named.under, "under"))
    for side, token, direction in sides:
        book = books[token]
        observed_at = book.book_observed_at
        require(observed_at and observed_at <= got.received_at, "book_source_clock_unverified")
        both_quotes = bool(book.bids and book.asks and book.best_bid.price < book.best_ask.price)
        source_age = (cutoff - observed_at).total_seconds()
        receipt_age = (cutoff - got.received_at).total_seconds()
        fresh = source_age <= policy["max_source_age_seconds"] and receipt_age <= policy["max_receipt_age_seconds"]
        eligible_ladder = [(level.price, level.size) for level in book.asks] if both_quotes and fresh else []
        opt, = [opt for opt in market.options if opt.token_id == token and opt.side == direction]
        quote = feed._model_quote(market, opt, projection[1]) if projection else None
        request = pipeline.EntryRequest(
            market_id=market.id, question=market.raw["question"], fixture=f"{named.home} vs. {named.away}",
            market_kind="total", side=direction, line=line, book=eligible_ladder, book_time=got.received_at,
            now=cutoff, max_book_age_seconds=policy["max_receipt_age_seconds"], buy_side=side.lower(),
            yes_token=named.over, no_token=named.under, buy_token=token, market_rate=rate,
            yes_ask=asks[named.over], no_ask=asks[named.under],
            home_league=league, away_league=league, fee_category=fee_category, gamma_liquidity=liquidity,
            model_quote=quote, news=news, o25_hits=model.get("over_2_5_hits") if projection else None,
            lambda_home=projection[2][0] if projection else None, lambda_away=projection[2][1] if projection else None,
        )
        walk = gates.walk_book(request.book)
        evidence = {"side": direction, "side_token": token, "book_source_at": observed_at.isoformat(),
                    "source_age_seconds": source_age, "receipt_age_seconds": receipt_age,
                    "two_sided_book": both_quotes, "book_age_qualified": fresh,
                    "source_time": observed_at.isoformat(), "best_bid": book.best_bid.price if book.bids else None,
                    "best_ask": book.best_ask.price if book.asks else None, "acceptance_walk": asdict(walk),
                    "checks": {"liq>=5k": None if liquidity is None else liquidity >= gates.GATES["liq_min"],
                               "fill_250": walk.filled,
                               "entry_window": walk.vwap is not None and gates.ENTRY_WINDOW[0] <= walk.vwap <= gates.ENTRY_WINDOW[1],
                               "news_concordant": request.news is not None and request.news.concordant}}
        report = pipeline.decide_entry(request)
        if report.gate_report:
            evidence["checks"].update(report.gate_report.checks)
        else:
            evidence["checks"].update({"variant_spread<=6c": None, "worst>=+4c": None, "exec_edge": None})
        measured.append(evidence)
        candidates.append({"side": side, "candidate_key": f"{market.id}|{side.lower()}|total",
                           "request_bundle": replay.replay_bundle_payload(request),
                           "median_probability": quote["model_median"] if quote else None,
                           "variant_quotes": list(quote["qs_variants"]) if quote else []})
    return store.save(key, {
        "fixture_key": fixture_key, "fixture_id": info["fixture_id"], "kickoff": kickoff.isoformat(),
        "line": line, "config_sha256": config_sha, "cutoff": cutoff.isoformat(), "event_id": event_id, "condition_id": market.condition_id,
        "market_id": market.id, "slug": market.raw["slug"], "home": named.home, "away": named.away, "league": league,
        "tokens": {"YES": named.over, "NO": named.under}, "rules_sha256": sha256(market.raw["description"].encode()).hexdigest(),
        "originals": receipts, "book_age_policy": policy, "model_sha256": model.get("sha256"),
        "fixture_revision": source.get("fixture_revision"), "lineup_review": lineup_audit,
        "model_observed_at": model.get("observed_at"), "model_max_age_seconds": MODEL_AGE.total_seconds(),
        "model_eligible": projection is not None, "history_count": model.get("history_count"), "market_rate": rate,
        "liquidity": liquidity, "event_source": "scheduled_fixture_gamma_ids", "market_checks": measured, "candidates": candidates,
    })


def scan_records(inputs, config, provider):
    queue, = [item for item in config.queues if item.lineage == "club-soccer/over_under"
              and item.market_type == "over_under" and item.league_scope == "DOMESTIC"]
    spec = provider.specs_for_lineage(queue.lineage).active
    originals = inputs["originals"]
    book = originals["clob_batch"]
    refs = [originals["cached_model_inputs"]]
    for row in [*originals["gamma"], book]:
        refs.extend([row["sha256"], row["receipt_sha256"]])
    kickoff = datetime.fromisoformat(inputs["kickoff"])
    shared = {
        "queue": queue.queue, "team": config.team, "market_kind": "other", "lineage": queue.lineage,
        "model_name": queue.model_key, "market_type": queue.market_type, "evaluated_at": inputs["cutoff"],
        "condition_id": inputs["condition_id"], "market_id": inputs["market_id"], "market_slug": inputs["slug"],
        "yes_token_id": inputs["tokens"]["YES"], "no_token_id": inputs["tokens"]["NO"],
        "snapshot_refs": list(dict.fromkeys(refs)), "source_kind": "clob_book",
        "source_ref": pm.CLOB_BASE_URL + "/books", "book_snapshot_sha256": book["sha256"],
        "decision_snapshot_sha256": book["sha256"],
        "events": {"market_class": "sports", "gamma_event_id": inputs["event_id"], "league": inputs["league"],
                   "home": inputs["home"], "away": inputs["away"], "kickoff_day": kickoff.date().isoformat(),
                   "event_start_at": inputs["kickoff"], "market_ref": inputs["market_id"]},
        "prepared_provenance": {"model_spec_sha256": spec.spec_sha256(), "model_version": spec.model_version()},
    }
    return scan.records_from_pack([{**shared, **row} for row in inputs["candidates"]], managed_preparation=True)


def readback(connection, operation, inputs, config_sha, receipt):
    originals = sports_focus_archive.Originals(connection)
    for ref in [*inputs["originals"]["gamma"], inputs["originals"]["clob_batch"]]:
        originals.receipt(ref)
        require(len(originals.raw(ref["sha256"])) == ref["byte_length"], "raw_size_mismatch")
    with connection.transaction():
        rows = connection.execute(
            """SELECT c.candidate_id, c.candidate_key, c.side, c.conclusion, c.gate_report,
                      c.rejection_reasons, p.token_ref, p.book_sha256, p.snapshot_sha256,
                      EXISTS (SELECT 1 FROM papersim.entries e WHERE e.candidate_id=c.candidate_id)
               FROM papersim.candidates c JOIN papersim.candidate_price_evidence p
                 ON c.candidate_id=p.candidate_id AND p.evidence_role='DECISION'
               WHERE c.scan_id=%s ORDER BY c.side""", (receipt["scan_id"],)).fetchall()
    require(len(rows) == 2 and {r[2] for r in rows} == {"YES", "NO"}, "scan_candidate_pair_missing")
    candidates = []
    for cid, candidate_key, side, conclusion, gate_report, reasons, token, book, snapshot, has_entry in rows:
        require(token == inputs["tokens"][side] and book == snapshot == inputs["originals"]["clob_batch"]["sha256"],
                "candidate_book_or_buy_token_mismatch")
        candidates.append({"candidate_id": cid, "candidate_key": candidate_key, "side": side,
                           "buy_token": token, "conclusion": conclusion, "gate_report": gate_report,
                           "rejection_reasons": reasons, "book_sha256": book, "paper_entry": has_entry})
    return {
        **{k: v for k, v in inputs.items() if k != "candidates"},
        "operation_key": operation, "config_sha256": config_sha, "code_commit": receipt["code_commit"],
        "scan_id": receipt["scan_id"], "run_event_id": receipt["run_event_id"],
        "run_succeeded_at": receipt["occurred_at"].isoformat(), "candidates": candidates,
        "input_document_sha256": sha256(archive.document_bytes(operation, inputs)).hexdigest(),
        "formal_comparison_days_added": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--fixture-key", required=True)
    parser.add_argument("--kickoff", required=True, type=datetime.fromisoformat)
    parser.add_argument("--line", required=True, type=float)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--operation-key", required=True)
    parser.add_argument("--readback", action="store_true", help="Read the previously successful scan only")
    args = parser.parse_args()
    with closing(pg.connect_managed(args.study_root)) as connection:
        store = operating.MarketStore(connection)
        op = args.operation_key
        # The session lock belongs only to this operation and releases on disconnect.
        # Periodic research collectors use their own lock and run independently.
        with connection.transaction():
            acquired, = connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                           ("papersim/directed-total/" + op,)).fetchone()
        require(acquired, "fixture_scan_in_progress")
        receipts = pg.d1_operation_receipts(connection, op)
        done = next((r for r in receipts if r["phase"] == "SUCCEEDED"), None)
        require(not args.readback or done is not None, "no_successful_scan_to_read")
        config_row = snapshots.read_snapshot(connection, args.config_sha256)
        require(config_row and sha256(config_row["content"]).hexdigest() == args.config_sha256, "config_missing")
        config = scan.config_from_mapping(json.loads(config_row["content"]))
        if done:
            inputs = store.latest(op)
            require(inputs and (inputs["fixture_key"], inputs["kickoff"], inputs["line"]) ==
                    (args.fixture_key, args.kickoff.isoformat(), args.line), "scan_target_mismatch")
            require(inputs["config_sha256"] == args.config_sha256, "scan_config_mismatch")
        else:
            repo_root = Path(__file__).resolve().parents[1]
            scan.require_clean_worktree(repo_root)
            inputs = receipt_inputs(store, op, args.fixture_key, args.kickoff, args.line,
                                    {"max_source_age_seconds": 300, "max_receipt_age_seconds": 60},
                                    args.config_sha256)
            provider = RegistryProvider.from_connection(connection)
            records = scan_records(inputs, config, provider)
            require_current_quote(inputs, pg.d1_database_time(connection))
            attempt = max((r["attempt"] for r in receipts), default=0) + 1
            scan.run_scan(config, records, conn=connection, repo_root=repo_root,
                          provider=provider, now_utc=directed_scan_clock(connection, inputs),
                          evaluation_candidates=cli._evaluation_candidates_from_store(connection),
                          operation_key=op, attempt=attempt,
                          shadow_source=SnapshotShadowSource(lambda digest: snapshots.read_snapshot(connection, digest)))
            done = pg.read_command_run_event(connection, op, attempt, "SUCCEEDED")
        result = readback(connection, op, inputs, args.config_sha256, done)
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
