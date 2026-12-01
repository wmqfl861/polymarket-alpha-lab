"""Read the registered fixed-window CLOB, Gamma, forecast and result records without network access."""

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from math import isclose
import re
from statistics import median

from polymarket_alpha_lab.papersim import euro_soccer_model, euro_soccer_store as store, operating_sports_capture
from polymarket_alpha_lab.papersim import sports_capture_windows as windows, sports_focus_archive as archive
from polymarket_alpha_lab.papersim import sports_focus_coverage as focus
from polymarket_alpha_lab.papersim.adapters import polymarket
from polymarket_alpha_lab.papersim.football_evidence import public_data as football
from polymarket_alpha_lab.papersim.football_evidence.collect import RULE
from polymarket_alpha_lab.papersim.pipeline import MODEL_VERSION_SOCCER

START = datetime.fromisoformat("2026-11-30T00:41:30+00:00")
END = datetime.fromisoformat("2026-12-01T11:37:00+00:00")
IDENTITY = ("league", "fixture_id", "home_id", "away_id", "kickoff")


def documents(conn, prefix, *, results=False):
    with conn.transaction():
        rows = conn.execute(
            "SELECT source, content_sha256, content, fetched_at FROM papersim.snapshots "
            "WHERE kind=%s AND starts_with(source,%s) AND fetched_at BETWEEN %s AND %s "
            "AND (NOT %s OR right(source,7)='/result') ORDER BY fetched_at, content_sha256",
            (store._DOCUMENT, store._document_source(prefix), START, END, results),
        ).fetchall()
    for source, digest, raw, sealed_at in rows:
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Study document digest mismatch")
        key = source.removeprefix(store._SOURCE_PREFIX)
        yield key, store._document(key, raw), digest, sealed_at


def window_documents(conn):
    games, excluded = defaultdict(list), defaultdict(set)
    for prefix in (windows.NAMESPACE, operating_sports_capture.NAMESPACE):
        for key, doc, digest, sealed_at in documents(conn, prefix):
            league, fixture, home, away, kickoff = identity = tuple(doc[k] for k in IDENTITY)
            teams = (home + "-" + away,) if prefix == windows.NAMESPACE else (home, away)
            if key != prefix + "/".join((league, fixture, *teams, kickoff, doc["slot"])):
                raise ValueError("Unbound fixture or slot")
            received = archive.stamp(doc["received_at"])
            if not START <= received <= sealed_at:
                continue
            if league in operating_sports_capture.BASKETBALL:
                excluded[league].add((fixture, kickoff, doc["slot"]))
            else:
                games[identity].append(doc | {"slot_sha256": digest, "sealed_at": sealed_at.isoformat()})
    excluded_counts = {league: {"fixtures": len({r[:2] for r in rows}), "windows": len(rows)}
                       for league, rows in sorted(excluded.items())}
    return games, excluded_counts


def study_results(conn, originals, games):
    results = defaultdict(list)
    version = euro_soccer_model.MODEL_VERSION
    for key, doc, digest, sealed_at in documents(conn, version + "/", results=True):
        identity = tuple(doc[k] for k in IDENTITY)
        if identity not in games:
            continue
        league, fixture, home, away, kickoff = identity
        start = archive.stamp(kickoff)
        season = doc["season"].replace("/", "-")
        binding = f"{version}/{league}/{fixture}/{season}/regular/{home}-{away}/{start:%Y%m%dT%H%M%SZ}/result"
        if (key != binding or doc["kind"] != "result" or doc["model_version"] != version
                or not start < archive.stamp(doc["observed_at"]) <= sealed_at):
            raise ValueError("Study result identity or clock mismatch")
        originals.raw(doc["calendar_sha256"])
        results[identity].append({"score": doc["score"], "observed_at": doc["observed_at"],
                                  "slot_sha256": digest, "calendar_sha256": doc["calendar_sha256"]})
    return results


def operating_observations(conn, games, results):
    """Preserve the original joint identity and separate resolved scores from ten-variant forecasts."""
    models = defaultdict(list)
    rows = conn.execute("""
        SELECT c.fixture_id, c.league, c.team_ids, c.kickoff, c.market_id, c.condition_id, c.token_id,
               c.side, c.rule, c.market_kind, c.line, o.fixture_key, o.fixture_revision, o.observed_at,
               o.model_observed_at, o.model_probability, o.evidence, r.state, r.won, r.home_goals,
               r.away_goals, r.observed_at AS result_at, r.evidence AS result_evidence
          FROM football_notify.football_forward_observation o
          JOIN football_notify.football_forward_contract c
            USING (fixture_key, fixture_revision, market_id, outcome, kickoff)
          LEFT JOIN football_notify.football_forward_result r
            USING (fixture_key, fixture_revision, market_id, outcome, kickoff, model_version)
         WHERE o.model_version=%s AND c.fixture_id=ANY(%s) AND o.observed_at<=%s
           AND ((c.market_kind='match_winner' AND c.side IN ('home','draw','away'))
             OR (c.market_kind='total' AND c.line=2.5 AND c.side IN ('over','under')))
         ORDER BY c.kickoff, o.observed_at, c.market_id, c.side
        """, (MODEL_VERSION_SOCCER, sorted({g[1] for g in games}), END)).fetchall()
    identities = {(g[0], g[1], g[2], g[3], archive.stamp(g[4])): g for g in games}
    for r in rows:
        identity = identities.get((r["league"], r["fixture_id"], *r["team_ids"], r["kickoff"]))
        if identity is None or r["rule"] != RULE:
            continue
        match = {k: r[k] for k in ("fixture_id", "condition_id", "token_id", "rule")}
        if r["state"] == "resolved" and r["kickoff"] < r["result_at"] <= END:
            evidence = r["result_evidence"]
            if not (all(evidence.get(k) == v for k, v in match.items())
                    and evidence["team_ids"] == r["team_ids"] and evidence["source_status"] == "FT"):
                raise ValueError("Unbound operating result")
            h, a = r["home_goals"], r["away_goals"]
            won = {"home": h > a, "draw": h == a, "away": a > h, "over": h+a > 2.5, "under": h+a < 2.5}
            if r["won"] != won[r["side"]]:
                raise ValueError("Direction result contradicts the final score")
            item = {"score": [h,a], "observed_at": r["result_at"].isoformat(), "fixture_key": r["fixture_key"],
                    "fixture_revision": r["fixture_revision"], "model_version": MODEL_VERSION_SOCCER}
            if item not in results[identity]:
                results[identity].append(item)
        evidence = r["evidence"]
        variants = evidence.get("variants", [])
        if not (all(evidence.get(k) == v for k, v in match.items()) and evidence.get("direct_contract_verified")
                and re.fullmatch(r"[a-f0-9]{64}", evidence.get("model_digest") or "")
                and r["model_observed_at"] is not None and r["model_observed_at"] <= r["observed_at"] < r["kickoff"]
                and len(variants) == 10 and all(isinstance(v, (int,float)) and 0 <= v <= 1 for v in variants)
                and r["model_probability"] is not None and isclose(median(variants), r["model_probability"], abs_tol=1e-12)):
            continue
        models[identity].append({
            "side": r["side"], "market_id": r["market_id"], "condition": r["condition_id"], "token": r["token_id"],
            "kind": r["market_kind"], "line": r["line"], "probability": r["model_probability"], "variants": variants,
            "model_version": MODEL_VERSION_SOCCER, "model_sha256": evidence["model_digest"],
            "model_at": r["model_observed_at"].isoformat(), "observed_at": r["observed_at"].isoformat(),
            "fixture_key": r["fixture_key"], "fixture_revision": r["fixture_revision"],
        })
    return models


def labels(originals, doc, contract, operating_items):
    """Derive the side-token mapping and fee from the sealed exchange contract itself."""
    market_id = contract["id"]
    if "markets" in doc:
        payload = originals.body(contract["gamma_body"])
    else:
        payload = originals.body(operating_items[market_id]["gamma_sha256"])["markets"]
    raw, = (r for r in payload if str(r.get("id")) == market_id)
    pairs = football._contract_pairs(raw)
    if (archive.stamp(raw.get("gameStartTime")) != archive.stamp(doc["kickoff"])
            or archive.stamp(contract["gamma_at"]) > archive.stamp(doc["received_at"])
            or {t for _, t in pairs} != set(contract["tokens"]) or raw["conditionId"] != contract["condition"]
            or len(pairs) != len(contract["tokens"])):
        raise ValueError("Market outcomes do not bind the captured tokens")
    raw_side = {name.lower(): token for name, token in pairs}
    if contract["kind"] == "match_winner":
        winning, = (s for s in contract["directions"] if s in ("home","draw","away"))
        sides = {winning: raw_side["yes"]}
    else:
        sides = {s: raw_side[s] for s in contract["directions"] if s in raw_side}
    rate = football._fee_rate(raw)
    if rate is None or ("markets" not in doc and operating_items[market_id]["fee_rate"] != rate):
        raise ValueError("Market fee does not match the sealed contract")
    return sides, rate


def extract_window(doc, originals, history):
    kickoff, received = (archive.stamp(doc[k]) for k in ("kickoff", "received_at"))
    if windows.capture_window(kickoff, received) != doc["slot"]:
        raise ValueError("Fixed window has an inconsistent receipt clock")
    ref, raw = originals.book(doc)
    result = {k: doc[k] for k in ("slot", "slot_sha256", "book_sha256", "received_at", "sealed_at")}
    result.update(book_receipt_sha256=None, gamma_receipts=[], quotes=[], unsupported_contracts=[])
    if not ref:
        return result
    result["book_receipt_sha256"] = ref["receipt_sha256"]
    contracts, result["gamma_receipts"] = archive.contract_set(doc, originals)
    counts = Counter(token for c in contracts for token in c["tokens"])
    by_token = defaultdict(list)
    for row in raw:
        by_token[row["asset_id"]].append(row)
    operating_items = {c["market_id"]: c for c in doc.get("contracts", [])}
    next_history = []
    for contract in contracts:
        if not contract["terms_valid"] or not contract["directions"]:
            result["unsupported_contracts"].append({"market_id": contract["id"], "reason": "terms_or_direction"})
            continue
        sides, rate = labels(originals, doc, contract, operating_items)
        if not sides:
            result["unsupported_contracts"].append({"market_id": contract["id"], "reason": "unbound_direction"})
        for side, token in sides.items():
            item = {k: contract[k] for k in ("kind", "team_side", "line", "condition", "gamma_receipt")}
            item.update(market_id=contract["id"], side=side, token=token, fee_rate=rate,
                        bid=None, ask=None, bid_size=None, ask_size=None, exchange_at=None)
            selected = by_token[token]
            quality = focus.assess_window(kickoff, doc["slot"], received, [contract | {"tokens": [token]}],
                                          selected, history)
            gaps = set(quality["gaps"])
            if counts[token] != 1:
                gaps.add("invalid")
            if len(selected) == 1 and selected[0].get("market") == contract["condition"] and "invalid" not in gaps:
                raw_quote = selected[0]
                book = polymarket._parse_order_book(token, raw_quote)
                item.update(bid=book.best_bid.price if book.best_bid else None,
                            bid_size=book.best_bid.size if book.best_bid else None,
                            ask=book.best_ask.price if book.best_ask else None,
                            ask_size=book.best_ask.size if book.best_ask else None,
                            exchange_at=book.book_observed_at.isoformat())
                next_history.append({"token": token, "condition": contract["condition"], "quote_at": item["exchange_at"],
                                     "signature": focus.quote_signature(raw_quote), "received_at": received.isoformat(),
                                     "receipt": ref["receipt_sha256"]})
            item.update(gaps=sorted(gaps), old_quotes=quality["old_quotes"], two_sided=not gaps,
                        usable_ask=bool(item["ask_size"] and item["ask_size"] > 0 and not gaps-{"missing_edge"}))
            result["quotes"].append(item)
    history.extend(next_history)
    return result
