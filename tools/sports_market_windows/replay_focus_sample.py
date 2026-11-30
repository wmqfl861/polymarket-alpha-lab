"""Replay the pinned W48 FX-63 examples without acquiring new source data."""

import argparse
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture, sports_focus_archive
from polymarket_alpha_lab.papersim.sports_capture_windows import NAMESPACE, week_records
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def read_sealed_inputs(root, week):
    """Verify the focus schedules and each old table's contributing window digests, offline."""
    a = sports_focus_archive
    result = {}
    with closing(connect_managed(root)) as conn:
        store = operating_sports_capture.MarketStore(conn)
        originals = a.Originals(conn)
        weekly_key = a.WEEKLY_PREFIX + week.isoformat()
        [(week_source, legacy, week_digest)] = store.records(weekly_key, with_sha256=True)
        if week_source != weekly_key or legacy["week_start_utc"] != week.isoformat():
            raise ValueError("Unexpected legacy week")
        for league in a.focus.registration()[0]["focus_leagues"]:
            key = a.LEAGUE_WEEK_PREFIX + week.isoformat() + "/" + league
            [(source, report, digest)] = store.records(key, with_sha256=True)
            if (source != key or digest != legacy["league_report_sha256"][league]
                    or report != legacy["leagues"][league]):
                raise ValueError("Legacy league part disagrees with sealed week")
            row = report["leagues"][league]
            fixtures = row["fixture_receipts"]
            refs = report["calendars"][league]
            scheduled = a.independent_schedule(originals, league, week, refs)
            index = {tuple(f[k] for k in ("fixture_id", "home_id", "away_id", "kickoff")): f["windows"]
                     for f in fixtures}
            if len(index) != len(fixtures) or scheduled.keys() != index.keys():
                raise ValueError("Sealed fixture schedule differs from archived calendars")
            namespace = NAMESPACE if league in euro_soccer_sources.LEAGUES else operating_sports_capture.NAMESPACE
            seen = set()
            for doc in week_records(store, namespace, [league], week, include_receipts=True):
                identity = tuple(doc[k] for k in ("fixture_id", "home_id", "away_id", "kickoff"))
                slot = doc["slot"]
                if identity in index and slot in index[identity]:
                    if (identity, slot) in seen or doc["slot_record_sha256"] != index[identity][slot]["slot_record_sha256"]:
                        raise ValueError("Sealed window digest mismatch")
                    seen.add((identity, slot))
            if len(seen) != sum(len(slots) for slots in index.values()):
                raise ValueError("Sealed fixture windows missing from originals")
            result[league] = {"league_report_sha256": digest, "calendar_receipts": len(refs),
                              "scheduled": len(fixtures), "windows_verified": len(seen)}
    return {"week_start_utc": week.isoformat(), "week_sha256": week_digest,
            "all_legacy_leagues": len(legacy["leagues"]), "focus": result}


def replay(root):
    evidence = Path(__file__).resolve().parents[2] / "docs/paper-sim/research"
    sample = json.loads((evidence / "fx63-20261130/w48-originals-sample.json").read_bytes())
    legacy = (evidence / "market-windows-20261128" / sample["calendar_report"]).read_bytes()
    if sha256(legacy).hexdigest() != sample["calendar_report_sha256"]:
        raise ValueError("registered W48 calendar list has changed")
    previous = json.loads(legacy)
    week = date.fromisoformat(previous["week_start_utc"])
    with closing(connect_managed(root)) as conn:
        originals = sports_focus_archive.Originals(conn)
        store = operating_sports_capture.MarketStore(conn)
        for league, expected in sample["fixtures"].items():
            calendars = sports_focus_archive.independent_schedule(
                originals, league, week, previous["calendar_references_by_league"][league]
            )
            identity = tuple(expected["identity"][s] for s in ("fixture_id", "home_id", "away_id", "kickoff"))
            namespace = NAMESPACE if league in euro_soccer_sources.LEAGUES else operating_sports_capture.NAMESPACE
            hashes = {v["slot_receipt"] for v in expected["windows"].values() if v.get("slot_receipt")}
            slots = {
                d["slot"]: d
                for d in week_records(store, namespace, [league], week, include_receipts=True)
                if d["slot_record_sha256"] in hashes
            }
            if (
                len(slots) != len(hashes)
                or sports_focus_archive.evaluate_fixture(league, calendars[identity], slots, originals) != expected
            ):
                raise ValueError("FX-63 historical sample no longer reproduces: " + league)
    return len(sample["fixtures"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo-root", required=True, type=Path)
    cli.add_argument("--verify-sealed-week", type=date.fromisoformat)
    args = cli.parse_args()
    if args.verify_sealed_week:
        print(json.dumps(read_sealed_inputs(args.repo_root, args.verify_sealed_week), sort_keys=True, indent=2))
    else:
        print(f"{replay(args.repo_root)} FX-63 fixture originals reproduced")
