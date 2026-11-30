"""Recompute the November 30 incident from the local unit journal and archived study originals."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from polymarket_alpha_lab.papersim import euro_soccer_sources as schedules, euro_soccer_store as archive
from polymarket_alpha_lab.papersim import euro_soccer_capture as captures, euro_soccer_study as research
from polymarket_alpha_lab.papersim.sports_capture_windows import LEAD_MINUTES
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

UNIT = "pal-euro-soccer-study.service"


def journal():
    data = subprocess.check_output(["journalctl", "--user", "-u", UNIT, "--no-pager", "-o", "json",
                                    "--since", "2026-11-30 11:52:00 UTC", "--until", "2026-11-30 13:52:59 UTC",
                                    "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID"])
    ticks = {}
    for line in data.splitlines():
        row = json.loads(line)
        invocation = row.get("_SYSTEMD_INVOCATION_ID")
        if not invocation:
            continue
        at = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1e6, UTC)
        if row.get("MESSAGE") == "news_iteration_dispatch=queued":
            ticks.setdefault(invocation, {})["news_dispatch"] = "queued"
            continue
        try:
            event = json.loads(row["MESSAGE"])
        except (KeyError, ValueError):
            continue
        if not isinstance(event, dict):
            continue
        tick = ticks.setdefault(invocation, {})
        if "scan" in event:
            tick[event["scan"]] = (at, event["returncode"])
        elif "leagues" in event:
            tick["gaps"] = {r["league"]: r["gaps"] for r in event["leagues"]}
        elif all(isinstance(n, int) for n in event.values()):
            tick["operating_counts"] = event
    ordered = sorted((t for t in ticks.values() if "european_research" in t), key=lambda t: t["european_research"][0])
    if (len(ordered) != 121 or [t["european_research"][1] for t in ordered] != [0] + [1]*119 + [0]
            or any("operating_market_windows" not in t or "gaps" not in t for t in ordered)):
        raise ValueError("incomplete incident journal")
    return ordered


def bracket(conn, league, at):
    store = archive.StudyStore(conn)
    season = schedules.seasons_for(league, at)[1]
    request = store.validate_request(schedules.calendar_url(league, season), None)
    key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    raw, received, digest, receipt = store._cached(key, at, timedelta(minutes=11))
    fixtures = schedules.parse_calendar(league, season, raw, observed_at=received)
    return fixtures, {"received_utc": received.isoformat(), "raw_sha256": digest, "receipt_sha256": receipt}


def readback(root):
    ticks = journal()
    before = ticks[0]["european_research"][0]
    after = ticks[-1]["european_research"][0]
    failures = ticks[1:-1]
    leagues = {}
    with closing(connect_managed(root)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for league in schedules.LEAGUES:
            failed = [t["european_research"][0] for t in failures if "current_calendar_unavailable" in t["gaps"][league]]
            if not failed:
                raise ValueError("missing per-league failure")
            start = failed[0].replace(second=0, microsecond=0)
            evidence, relevant = [], {}
            for at in (before, after):
                fixtures, ref = bracket(conn, league, at)
                evidence.append(ref)
                for f in fixtures:
                    if f.phase != "regular":
                        continue
                    for slot in ("forward", "closing"):
                        end_lead, start_lead = LEAD_MINUTES[slot]
                        if f.kickoff-timedelta(minutes=start_lead) < after and f.kickoff-timedelta(minutes=end_lead) > start:
                            relevant[(slot, f.fixture_id, f.home_id, f.away_id, f.kickoff)] = f
            due, missing_study, missing_fixed = Counter(), Counter(), Counter()
            for (slot, *_), game in relevant.items():
                due[slot] += 1
                for key, missing in ((research._key(game) + slot, missing_study),
                                     (captures._slot_key(game, slot), missing_fixed)):
                    present = conn.execute(
                        "SELECT 1 FROM papersim.snapshots WHERE kind = %s AND source = %s AND fetched_at <= %s",
                        (archive._DOCUMENT, archive._document_source(key), datetime(2026, 11, 30, 22, 42, tzinfo=UTC)),
                    ).fetchone()
                    missing[slot] += present is None
            leagues[league] = {"first_failure_utc": failed[0].isoformat(), "failed_ticks": len(failed),
                               "overlapping_forward_windows": due["forward"], "overlapping_closing_windows": due["closing"],
                               "missed_forward": missing_study["forward"], "missed_closing": missing_study["closing"],
                               "missed_fixed_forward": missing_fixed["forward"], "missed_fixed_closing": missing_fixed["closing"],
                               "bracketing_calendars": evidence}
    codes = Counter(t["operating_market_windows"][1] for t in failures)
    return {"last_success_utc": before.isoformat(), "first_failure_utc": failures[0]["european_research"][0].isoformat(),
            "last_failure_utc": failures[-1]["european_research"][0].isoformat(), "recovered_utc": after.isoformat(),
            "recovery_exit_codes": {job: ticks[-1][job][1] for job in ("european_research", "operating_market_windows")},
            "recovery_gaps": ticks[-1]["gaps"], "recovery_news_dispatch": ticks[-1].get("news_dispatch"),
            "failed_european_ticks": len(failures),
            "operating_exit_counts": dict(codes), "operating_empty_inventories": sum(t.get("operating_counts") == {} for t in failures),
            "upstream_failure_category": None, "upstream_http_status": None, "leagues": leagues}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    print(json.dumps(readback(parser.parse_args().study), sort_keys=True, indent=2))
