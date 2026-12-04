"""On demand, retrieve missing public Gamma finals for open research winners with a verified final score."""

import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_store as study
from polymarket_alpha_lab.papersim import prediction_market_reference
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.operating_sports_capture import MarketStore
from polymarket_alpha_lab.papersim.source_pauses import CacheEvents
from polymarket_alpha_lab.papersim.sports_focus_archive import Originals
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed, connect_sports_paper_peer

from . import sports_research_outcome as outcome
from . import sports_research_positions as positions


PAUSE = positions.PUBLIC_PAUSE


@contextmanager
def _run_lock(connection):
    # Independent of the existing collection timer. Do not keep a transaction open during a request.
    with connection.transaction():
        acquired, = connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (PAUSE,)).fetchone()
    try:
        yield acquired
    finally:
        if acquired:
            with connection.transaction():
                released, = connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (PAUSE,)).fetchone()
                if not released:
                    raise ValueError("terminal_research_lock_lost")


def _read_results(store, runtime, rows, at):
    with store.conn.transaction():
        return outcome.settle_positions(runtime, rows, as_of=at, originals=Originals(store.conn))


def _missing_final(row, assessed, at):
    result = common.record(assessed.get("independent_result"))
    kickoff = common.stamp(row["fixture"]["kickoff"])
    return (row["market"]["kind"] == "match_winner" and kickoff is not None and kickoff < at
            and assessed["status"] == "PENDING" and assessed["reason"] == "exact_contract_result_pending"
            and assessed["score_outcome"] in ("WIN", "LOSS") and result.get("verified") is True
            and result.get("state") == "final" and "contract_result" not in assessed)


def _decode_event(raw, received):
    if raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        raise study.PublicFetchError("gamma_html", "html_instead_of_event", 200)
    return json.loads(raw)


def refresh(store, runtime, *, clock=lambda: datetime.now(UTC)):
    report = {"state": "complete", "requested_events": 0, "receipts": [], "positions": []}
    with _run_lock(store.conn) as acquired:
        if not acquired:
            return report | {"state": "already_running"}
        rows = positions.open_positions(store)
        if not rows:
            return report
        at = clock()
        assessments = _read_results(store, runtime, rows, at)
        targets = {}
        with store.conn.transaction():
            originals = Originals(store.conn)
            for i, (row, assessed) in enumerate(zip(rows, assessments, strict=True)):
                if not _missing_final(row, assessed, at):
                    continue
                event_id = common.numeric_id(row["market"].get("event_id"))
                # Verify the ID against the retained, exact pregame request and original terms.
                try:
                    bound = event_id and outcome._entry_description(originals, row)
                except (KeyError, TypeError, ValueError):
                    bound = False
                if bound:
                    targets.setdefault(event_id, []).append(i)
                else:
                    assessments[i] = assessed | {"reason": "original_winner_event_unverified"}
        changed = []
        for event_id, indices in targets.items():
            if all(store.latest(positions.OUTCOMES + positions.position_suffix(rows[i])) is not None for i in indices):
                continue
            key, paused, _, _ = study.source_state(store, PAUSE)
            _, operating_pause, _, _ = study.source_state(CacheEvents(runtime), prediction_market_reference.PAUSE)
            if paused or operating_pause:
                report.update(state="source_paused", pause=paused or operating_pause)
                break
            report["requested_events"] += 1
            try:
                event = store.fetch(f"{pm.GAMMA_EVENTS_URL}/{event_id}", decode_calendar=_decode_event)
            except study.PublicFetchError as exc:
                record = {"event_id": event_id, "category": exc.category, "http_status": exc.http_status,
                          "failed_utc": common.utc_iso(clock())}
                if exc.http_status in (401, 403, 429) or exc.category == "html_instead_of_event":
                    report.update(state="source_paused", pause=store.save(key, record))
                else:
                    report.update(state="source_unavailable", error=record)
                break
            except (json.JSONDecodeError, UnicodeDecodeError):
                report.update(state="source_unavailable", error={"event_id": event_id, "category": "invalid_json"})
                break
            report["receipts"].append({"event_id": event_id, "body_sha256": event.sha256,
                                       "receipt_sha256": event.receipt_sha256, "received_at": common.utc_iso(event.received_at)})
            if not isinstance(event.payload, dict) or event.payload.get("id") != event_id:
                report.update(state="source_unavailable", error={"event_id": event_id, "category": "event_identity_mismatch"})
                break
            changed.extend(indices)
        if changed:
            rescored = _read_results(store, runtime, [rows[i] for i in changed], clock())
            for index, assessed in zip(changed, rescored, strict=True):
                assessments[index] = assessed
        for row, assessed in zip(rows, assessments, strict=True):
            suffix = positions.position_suffix(row)
            if assessed["status"] in outcome.PAYOUTS:
                assessed = store.save(positions.OUTCOMES + suffix, assessed)
            else:
                assessed = store.latest(positions.OUTCOMES + suffix) or assessed
            report["positions"].append({"position_id": suffix, "market_id": row["market"]["market_id"],
                                        "event_id": row["market"].get("event_id"), "status": assessed["status"],
                                        "reason": assessed["reason"], "score_outcome": assessed["score_outcome"]})
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    args = parser.parse_args()
    with closing(connect_managed(args.study_root)) as connection, closing(connect_sports_paper_peer(read_only=True)) as runtime:
        report = refresh(MarketStore(connection), runtime)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 1 if report["state"] in ("source_paused", "source_unavailable") else 0


if __name__ == "__main__":
    raise SystemExit(main())
