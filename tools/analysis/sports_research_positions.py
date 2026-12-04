"""Prospective one-share positions and their originals in the existing managed study store."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

from polymarket_alpha_lab.papersim import euro_soccer_store as study
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.sports_focus_archive import Originals


REGISTERED = datetime(2026, 12, 4, 16, 52, 11, tzinfo=UTC)
PREFIX = "sports-research-winner-v1/"
POSITIONS = PREFIX + "positions/"
OUTCOMES = PREFIX + "outcomes/"
PUBLIC_PAUSE = PREFIX + "public-market-source"


def read_response(store, receipt_digest):
    """Load the original body and its separate request clock, including reused body digests."""
    with store.conn.transaction():
        record = snapshots.read_snapshot(store.conn, receipt_digest)
        if not record or record["kind"] != study._RECEIPT:
            raise ValueError("registered_public_receipt_missing")
        raw_receipt = record["content"]
        receipt = json.loads(raw_receipt)
        if (sha256(raw_receipt).hexdigest() != receipt_digest or receipt["namespace"] != study._NAMESPACE
                or receipt["request_key"] != record["source"]
                or common.stamp(receipt["received_at"]) != record["fetched_at"]):
            raise ValueError("public_receipt_identity_mismatch")
        digest = receipt["body_sha256"]
        body = snapshots.read_snapshot(store.conn, digest)
        if not body or sha256(body["content"]).hexdigest() != digest:
            raise ValueError("registered_public_body_mismatch")
    requested, received = common.stamp(receipt["requested_at"]), common.stamp(receipt["received_at"])
    if not requested or not received or not REGISTERED <= requested <= received:
        raise ValueError("public_receipt_predates_registration_or_invalid")
    return {"payload": json.loads(body["content"]), "raw": body["content"], "sha256": digest,
            "received_at": receipt["received_at"], "receipt_raw": raw_receipt, "receipt_sha256": receipt_digest}


def position_suffix(position):
    # The same exchange token keeps its original cost across price batches, fixture aliases and revisions.
    market = position["market"]
    return common.document_digest([market["condition_id"].lower(), market["token_id"]])


def book_position(store, position, input_reference, *, still_current=None):
    suffix = position_suffix(position)
    entry = position["entry"]
    proposed, expiry = common.stamp(entry["entered_at"]), common.stamp(entry["valid_until"])
    kickoff = common.stamp(position["fixture"]["kickoff"])
    if (not proposed or not expiry or not kickoff or proposed < REGISTERED or entry["quantity_shares"] != 1
            or entry["amount_cny"] != 0):
        raise ValueError("invalid_sports_research_position")
    created = False
    blocked = "expired_before_booking"
    def decide(at):
        nonlocal created, blocked
        if not proposed <= at < min(expiry, kickoff):
            return None
        if still_current is not None and not still_current(at):
            blocked = "fixture_changed_before_booking"
            return None
        created = True
        return {**position, "entry": dict(entry, entered_at=common.utc_iso(at)),
                "input_reference": input_reference, "position_id": suffix}
    booked = store.save_at_decision(POSITIONS + suffix, decide)
    if booked is None:
        return {"status": blocked, "position_id": None}
    return {"status": "booked" if created else "already_booked",
            "position_id": suffix, "entered_at": booked["entry"]["entered_at"]}


def retain_input(store, fixture, forecast):
    source = {"fixture": fixture, "forecast": forecast}
    key = PREFIX + "inputs/" + common.document_digest(source)
    if store.save(key, source) != source:
        raise ValueError("registered_model_input_mismatch")
    return {"key": key, "sha256": sha256(study.document_bytes(key, source)).hexdigest()}


def recent_windows(store, at):
    source = study._document_source(capture.NAMESPACE, prefix=True)
    since = max(REGISTERED, at - timedelta(minutes=5))
    with store.conn.transaction():
        rows = store.conn.execute(
            "SELECT source, content, content_sha256 FROM papersim.snapshots WHERE kind=%s "
            "AND fetched_at BETWEEN %s AND %s AND starts_with(source,%s) ORDER BY fetched_at,source",
            (study._DOCUMENT, since, at, source)).fetchall()
    for source, content, digest in rows:
        if sha256(content).hexdigest() != digest:
            raise ValueError("window_digest_mismatch")
        key = source.removeprefix(study._SOURCE_PREFIX)
        window = study._document(key, content)
        identity = (window[k] for k in ("league","fixture_id","home_id","away_id","kickoff","slot"))
        if key != capture.NAMESPACE + "/".join(identity):
            raise ValueError("window_fixture_key_mismatch")
        by_body = {r["sha256"]: r["receipt_sha256"] for r in window["references"]}
        context = {k: window[k] for k in ("league","kickoff","fixture_id","home_id","away_id","slot")}
        context["window_sha256"] = digest
        winners = [c for c in window["contracts"] if c["kind"] in {"match_winner","moneyline"}]
        if not winners or not window.get("book_sha256"):
            yield {**context, "gap": "window_missing_same_batch_book" if winners else "window_has_no_winner_contract"}
        else:
            for contract in winners:
                yield {**context, "market_id": contract["market_id"], "event_receipt": by_body[contract["gamma_sha256"]],
                       "book_receipt": by_body[window["book_sha256"]]}


def open_positions(store):
    """Read the immutable originals for positions without a verified terminal settlement."""
    source = study._document_source(POSITIONS, prefix=True)
    outcomes = study._document_source(OUTCOMES, prefix=True)
    with store.conn.transaction():
        rows = store.conn.execute("""
            SELECT p.source,p.content,p.content_sha256 FROM papersim.snapshots p WHERE p.kind=%s
               AND starts_with(p.source,%s) AND NOT EXISTS (
                    SELECT 1 FROM papersim.snapshots o WHERE o.kind=p.kind
                    AND o.source=%s || substr(p.source,length(%s)+1)) ORDER BY p.source
            """, (study._DOCUMENT, source, outcomes, source)).fetchall()
    opened = []
    for name, raw, digest in rows:
        if sha256(raw).hexdigest() != digest:
            raise ValueError("position_digest_mismatch")
        position = study._document(name.removeprefix(study._SOURCE_PREFIX), raw)
        if name != source + position_suffix(position):
            raise ValueError("position_identity_mismatch")
        opened.append(position)
    return opened


def settle_open(store, runtime, at):
    from .sports_research_outcome import settle_positions
    due = [p for p in open_positions(store) if common.stamp(p["fixture"]["kickoff"]) <= at]
    counts = {}
    if due:
        with store.conn.transaction():
            results = settle_positions(runtime, due, as_of=at, originals=Originals(store.conn))
        for position, outcome in zip(due, results, strict=True):
            status = outcome["status"]
            counts[status] = counts.get(status, 0) + 1
            if status in {"WIN", "LOSS", "SPLIT", "VOID"}:
                store.save(OUTCOMES + position_suffix(position), outcome)
    return counts
