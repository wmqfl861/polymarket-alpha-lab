"""Capture specified pregame handicap contracts into the study store and export their review."""

import argparse
from contextlib import closing
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from polymarket_alpha_lab.papersim import operating_sports_capture, snapshots
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.euro_soccer_store import document_bytes
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

from .handicap_discovery import ROOT_EVENT_METHOD, check_fixture_event, discover, fixture_event_view
from .handicap_review import preview
from .sports_handicap_quotes import DEPTH_METHOD, handicap, registered


def read_fixtures(ids):
    # The operating store supplies a read-only, project-validated session.
    import football_store

    with football_store.connect(read_only=True) as db:
        rows = db.execute("""
            SELECT f.id, f.info, a.source_id AS registered_source_id FROM fixture f
              LEFT JOIN fixture_alias a ON a.source_id=f.info->>'id' AND a.fixture_key=f.id
             WHERE f.id=ANY(%s) AND f.fixture_state='scheduled' AND f.kickoff > clock_timestamp()
        """, (sorted(ids),)).fetchall()
        observed = common.utc_iso(football_store.db_now(db))
    if {row["id"] for row in rows} != ids:
        raise ValueError("requested fixture missing or already started")
    result = {}
    for row in rows:
        info = row["info"]
        source_id = info.get("id")
        fields = {"fixture": info, "observed_at": observed}
        if source_id != row["id"]:
            if not source_id or row["registered_source_id"] != source_id:
                raise ValueError("scheduled row and fixture revision disagree")
            # Leave the signed model input intact and bind the confirmed alias in the export.
            fields["registered_fixture_id"] = row["id"]
        result[row["id"]] = {**fields, "sha256": common.document_digest(fields)}
    return result


def _export_response(store, directory, name, response):
    receipt = snapshots.read_snapshot(store.conn, response.receipt_sha256)
    if receipt is None:
        raise ValueError("missing archived request receipt")
    raw = bytes(receipt["content"])
    if sha256(response.raw).hexdigest() != response.sha256 or sha256(raw).hexdigest() != response.receipt_sha256:
        raise ValueError("registered response or receipt digest mismatch")
    (directory / f"{name}.json.gz").write_bytes(gzip.compress(response.raw, mtime=0))
    (directory / f"{name}-receipt.json").write_bytes(raw)
    return {"source": name, "body_sha256": response.sha256, "receipt_sha256": response.receipt_sha256}


def _seal(store, key, value):
    if store.save(key, value) != value or store.latest(key) != value:
        raise ValueError("study document conflicts with the sealed observation")
    return {"key": key, "sha256": sha256(document_bytes(key, value)).hexdigest()}


def _registered_event(store, staging, event_id):
    url = pm.GAMMA_EVENTS_URL + "/" + event_id
    response = store.fetch(url)
    archive = _export_response(store, staging, "gamma-" + event_id, response)
    event, receipt = registered(staging, archive)
    if (not isinstance(event, dict) or common.numeric_id(event.get("id")) != event_id
            or receipt["request"] != {"method": "GET", "body": None, "url": url}):
        raise ValueError("registered Gamma response does not match the requested event")
    return event, archive


def capture(store, fixture_rows, selections, directory, *, fixture_ids=()):
    """Capture explicit contracts or discover the spreads of registered fixtures in one CLOB batch."""
    if directory.exists():
        raise ValueError("export directory already exists")
    if not (selections or fixture_ids) or len(selections) > operating_sports_capture.MAX_BATCH // 2:
        raise ValueError("selection outside registered public book batch limit")
    if selections and fixture_ids:
        raise ValueError("choose explicit selections or fixture-level discovery for this batch")
    if len({market for _, _, market in selections}) != len(selections):
        raise ValueError("duplicate selected market")
    for fixture_id, event_id, market_id in selections:
        fixture = fixture_event_view(fixture_rows[fixture_id]["fixture"], ROOT_EVENT_METHOD)
        if (not common.numeric_id(event_id) or not common.numeric_id(market_id)
                or not any(common.numeric_id(ref.get("id")) == event_id for ref in common.rows(fixture["events"]))):
            raise ValueError("requested event is not bound to the selected fixture")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as temp:
        staging = Path(temp) / "capture"
        staging.mkdir()
        selected, tokens, events = [], [], {}

        def get_event(event_id):
            if event_id not in events:
                events[event_id] = _registered_event(store, staging, event_id)
            return events[event_id]

        discovered, coverage = discover(fixture_rows, fixture_ids, get_event, event_method=ROOT_EVENT_METHOD)
        picks = list(dict.fromkeys(tuple(pick) for pick in [*selections, *discovered]))
        if len(picks) > operating_sports_capture.MAX_BATCH // 2:
            raise ValueError("fixture spreads exceed one registered book batch; request fewer fixtures or select markets")
        explicit = {tuple(s) for s in selections}
        conditions = set()
        for fixture_id, event_id, market_id in picks:
            event, archive = get_event(event_id)
            original = fixture_rows[fixture_id]["fixture"]
            fixture = fixture_event_view(original, ROOT_EVENT_METHOD)
            if (fixture_id, event_id, market_id) in explicit:
                refs = [ref for ref in common.rows(fixture.get("events")) if common.numeric_id(ref.get("id")) == event_id]
                if len(refs) != 1:
                    raise ValueError("ambiguous registered event for the explicit fixture selection")
                inferred_root = fixture is not original and event_id == common.numeric_id(fixture.get("root_event_id"))
                check_fixture_event(fixture, refs[0], event, legacy_selection=not inferred_root)
            market, = (m for m in event["markets"] if m.get("id") == market_id)
            if common.stamp(market.get("gameStartTime")) != common.stamp(event.get("startTime")):
                raise ValueError("selected market and registered event kickoff disagree")
            sport = fixture.get("sport", "football")
            _, _, sides, _, _ = handicap(event, market, sport)
            condition = market["conditionId"].casefold()
            if condition in conditions:
                raise ValueError("repeated condition across selected contracts")
            conditions.add(condition)
            tokens.extend(sides.values())
            selected.append({**archive, "market_id": market_id, "sport": sport})
        if len(set(tokens)) != len(tokens):
            raise ValueError("repeated outcome token across selected contracts")
        manifest = {"markets": selected, "fixture_event_method": ROOT_EVENT_METHOD}
        if tokens:
            manifest["ask_depth_method"] = DEPTH_METHOD
            response = store.fetch(pm.CLOB_BASE_URL + "/books", [{"token_id": t} for t in tokens])
            manifest["books"] = _export_response(store, staging, "clob-books", response)
        if coverage:
            manifest["fixture_discovery"] = coverage
        input_rows = [fixture_rows[key] for key in sorted(fixture_rows)]
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        (staging / "fixtures.json").write_text(json.dumps(input_rows, ensure_ascii=False, indent=2) + "\n")
        review = preview(staging, input_rows)
        if tokens:
            key = "spread-research/v1/" + response.receipt_sha256
        else:
            key = "spread-research/v1/discovery/" + common.document_digest([manifest, input_rows])
        inputs = _seal(store, key + "/inputs", {"fixtures": input_rows, "manifest": manifest})
        decision = _seal(store, key + "/review", review)
        receipt = {"inputs": inputs, "review": decision, "recorded_at": common.utc_iso(datetime.now(UTC))}
        (staging / "research-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        (staging / "review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n")
        staging.rename(directory)
    return review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True, help="operator's managed study checkout")
    parser.add_argument("--runtime-scripts", type=Path, required=True, help="installed sports fixture reader directory")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--select", nargs=3, action="append", default=[],
                        metavar=("FIXTURE_ID", "GAMMA_EVENT_ID", "MARKET_ID"))
    selection.add_argument("--fixture", action="append", default=[], metavar="FIXTURE_ID",
                           help="discover all supported open spreads in the fixture's registered events; repeatable")
    parser.add_argument("--output", type=Path, required=True, help="new export directory")
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime_scripts.resolve(strict=True)))
    fixtures = read_fixtures({row[0] for row in args.select} | set(args.fixture))
    with closing(connect_managed(args.study_root)) as connection:
        result = capture(operating_sports_capture.MarketStore(connection), fixtures, args.select, args.output,
                         fixture_ids=args.fixture)
    summary = {k: result[k] for k in ("received_at", "batch_sha256", "one_share_scenarios", "formal_entries")}
    if args.fixture:
        discovery = json.loads((args.output / "manifest.json").read_bytes())["fixture_discovery"]
        summary["fixture_discovery"] = {k: {"status": v["status"], "markets": len(v["market_ids"])}
                                        for k, v in discovery.items()}
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
