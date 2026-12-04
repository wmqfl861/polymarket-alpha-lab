"""Report the five European fixed-window cohorts using retained evidence only."""

from datetime import timedelta
from hashlib import sha256

from polymarket_alpha_lab.papersim import euro_soccer_store as archive
from polymarket_alpha_lab.papersim.basketball_study.public_data import stamp
from polymarket_alpha_lab.papersim.euro_soccer_model import MODEL_VERSION
from polymarket_alpha_lab.papersim.euro_soccer_sources import LEAGUES
from polymarket_alpha_lab.papersim.sports_capture_windows import NAMESPACE, capture_window

from .sports_research_positions import REGISTERED


def league_status(store, as_of):
    """One shared calendar state, plus each league's fresh registered fixed windows and model gap."""
    if as_of.utcoffset() is None:
        raise ValueError("timezone_required_for_sports_research")
    key, pause, _, _ = archive.source_state(store, archive._CALENDAR_PAUSE, as_of=as_of)
    calendar = {"status": "active"}
    if pause and stamp(pause["failed_utc"]) <= as_of:
        calendar = {"status": "paused", "since_utc": pause["failed_utc"], "category": pause["category"],
                    "http_status": pause["http_status"], "sha256": sha256(archive.document_bytes(key, pause)).hexdigest()}
    leagues = {code: {"model_version": MODEL_VERSION, "winner_simulation_gap": "registered_winner_variants_missing",
                      "fresh_windows": []} for code in sorted(LEAGUES)}
    since = max(REGISTERED, as_of - timedelta(minutes=5))
    with store.conn.transaction():
        rows = store.conn.execute(
            "SELECT source,content,content_sha256 FROM papersim.snapshots WHERE kind=%s "
            "AND fetched_at BETWEEN %s AND %s AND starts_with(source,%s) ORDER BY fetched_at,source",
            (archive._DOCUMENT, since, as_of, archive._document_source(NAMESPACE, prefix=True))).fetchall()
    for source, raw, digest in rows:
        if sha256(raw).hexdigest() != digest:
            raise ValueError("european_window_digest_mismatch")
        key = source.removeprefix(archive._SOURCE_PREFIX)
        doc = archive._document(key, raw)
        league, side = doc["league"], doc["home_id"] + "-" + doc["away_id"]
        expected = "/".join((league, doc["fixture_id"], side, doc["kickoff"], doc["slot"]))
        kickoff, received = stamp(doc["kickoff"]), stamp(doc["received_at"])
        if (league not in leagues or NAMESPACE + expected != key or not received or not kickoff
                or capture_window(kickoff, received) != doc["slot"]):
            raise ValueError("european_window_identity_mismatch")
        if not since <= received <= as_of < min(kickoff, received + timedelta(minutes=5)):
            continue
        if doc["book_sha256"] and doc["book_sha256"] not in doc["gamma_and_book_sha256s"]:
            raise ValueError("european_window_book_reference_mismatch")
        leagues[league]["fresh_windows"].append({
            **{k: doc[k] for k in ("fixture_id", "home_id", "away_id", "kickoff", "slot", "received_at", "book_sha256")},
            "window_sha256": digest,
        })
    return {"calendar": calendar, "leagues": leagues}
