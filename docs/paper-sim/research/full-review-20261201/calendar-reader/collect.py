"""Export dated reports from already sealed PostgreSQL records and real disk readings."""
import ast
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

BASE = Path(__file__).resolve().parent
STUDY = BASE.parent / "euro-soccer"
READER = BASE / "reader"
OUTPUT = BASE / "exports"
RECEIPTS = BASE / "receipts"
SOURCE = "653e998cfb41d1d66fd45e1b6a7596cff40f28b0"
NOW = datetime.now(UTC)
MONDAYS = (date(2026, 11, 30), date(2026, 12, 7))
OPEN = datetime(2026, 12, 7, tzinfo=UTC)
SECOND_CLOSE = datetime(2026, 12, 14, tzinfo=UTC)
END = datetime(2027, 1, 4, tzinfo=UTC)
sys.path[:0] = [str(READER), str(READER / "src")]

from polymarket_alpha_lab.papersim import euro_soccer_store, operating_sports_capture, sports_focus_archive, sports_market_coverage_assessment
from polymarket_alpha_lab.papersim import store_psycopg
from tools.analysis import scottish_news_facts, sports_retention_capacity
from tools.sports_market_windows import weekly_table


class Pending(ValueError):
    pass


def encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()


def atomic(path, content):
    with TemporaryDirectory(dir=path.parent) as td:
        tmp = Path(td) / "data"
        tmp.write_bytes(content)
        os.link(tmp, path)


def jsonfile(path, value):
    atomic(path, encoded(value))


def as_json(module, *args):
    run = subprocess.run([sys.executable, "-B", "-m", module, *map(str, args)], cwd=READER,
                         check=False, capture_output=True, timeout=360)
    if run.returncode:
        raise Pending(module.split(".")[-1] + "_reader_failed")
    return json.loads(run.stdout)


def excerpt_size():
    source = Path("src/polymarket_alpha_lab/papersim/news_iteration_sources.py")
    body = (STUDY / source).read_bytes()
    revision = subprocess.check_output(["git", "-C", STUDY, "rev-parse", "HEAD"], text=True).strip()
    if subprocess.check_output(["git", "-C", STUDY, "show", f"{revision}:{source}"]) != body:
        raise Pending("runtime_excerpt_file_modified")
    parse = next(item for item in ast.parse(body).body if isinstance(item, ast.FunctionDef) and item.name == "articles")
    exprs = [ast.unparse(item.value) for item in ast.walk(parse) if isinstance(item, ast.Assign)
             and any(isinstance(name, ast.Name) and name.id == "excerpt" for name in item.targets)]
    if exprs != ["text[start:start + 360]"]:
        raise Pending("actual_runtime_excerpt_requires_inspection")
    return {"excerpt_characters": 360, "checked_expression": exprs[0], "runtime_commit": revision,
            "runtime_excerpt_file_sha256": sha256(body).hexdigest(), "observed_at_utc": NOW.isoformat()}


def weekly_capacity(week):
    day = week + timedelta(days=7)
    path = OUTPUT / ("capacity-" + day.isoformat() + ".json")
    if path.exists():
        return json.loads(path.read_bytes())
    o = sports_retention_capacity.measure(STUDY)
    shadow_disk = sports_retention_capacity.volume(Path("/data/pal-m2-d1-shadow"))
    o.update(week_ended_exclusive_utc=day.isoformat(), engineering_shadow_disk=shadow_disk)
    jsonfile(path, o)
    return o


def fx67(week):
    day = week + timedelta(days=7)
    path = OUTPUT / ("fx67-" + day.isoformat() + ".json")
    if path.exists():
        return json.loads(path.read_bytes())
    cutoff = datetime.combine(day, time(), UTC) - timedelta(microseconds=1)
    report = as_json("tools.analysis.news_forward_fx67", "report", "--study", STUDY, "--as-of", cutoff.isoformat())
    weekly_table.fx67_line(week, report=report)
    jsonfile(path, report)
    return report


def news():
    scope = OUTPUT / "opening-scope-2026-12-07.json"
    if not scope.exists():
        jsonfile(scope, {**excerpt_size(), "start_inclusive_utc": OPEN.isoformat(), "end_exclusive_utc": END.isoformat(),
                         "registered_clubs": sorted(scottish_news_facts.CLUBS)})
    if NOW < OPEN + timedelta(minutes=3):
        raise Pending("waiting_for_first_natural_news_cycle")
    path = OUTPUT / "opening-news-2026-12-07.json"
    if path.exists():
        return
    cutoff = min(NOW, OPEN + timedelta(days=1) - timedelta(microseconds=1))
    report = scottish_news_facts.load(STUDY, cutoff, measurement_details=True)
    first_day = next(row for row in report["measurement_details"]["utc_days"] if row["day"] == OPEN.date().isoformat())
    reported = all(s != "no_archive_record" for s in first_day["feeds"].values()) and bool(first_day["worker_status_counts"])
    if not reported and NOW < OPEN + timedelta(days=1):
        raise Pending("waiting_for_first_natural_news_cycle")
    jsonfile(path, {"as_of_utc": report["as_of_utc"], "four_week_start": report["four_week_start"],
                    "four_week_end_exclusive": report["four_week_end_exclusive"], "four_week_status": report["four_week_status"],
                    "scope": json.loads(scope.read_bytes()), "first_day": first_day,
                    "both_feeds_and_a_worker_record_observed": reported,
                    "feed_days": [r for r in report["feed_days"] if r["date"] == OPEN.date().isoformat()]})


def seals():
    out = []
    with closing(store_psycopg.connect_managed(STUDY)) as conn:
        conn.read_only = True
        archive = operating_sports_capture.MarketStore(conn)
        for week in MONDAYS:
            pair = []
            for prefix in (sports_market_coverage_assessment.WEEKLY_PREFIX, sports_focus_archive.WEEK_PREFIX):
                key = prefix + week.isoformat()
                item = [(d, h) for k, d, h in archive.records(key, with_sha256=True) if k == key]
                if len(item) != 1:
                    raise Pending("waiting_for_" + key)
                doc, digest = item[0]
                ended = datetime.combine(week + timedelta(days=7), time(), UTC)
                if (doc["week_start_utc"] != week.isoformat() or not ended <= datetime.fromisoformat(doc["sealed_at_utc"]) <= NOW
                        or sha256(euro_soccer_store.document_bytes(key, doc)).hexdigest() != digest):
                    raise Pending("weekly_seal_identity_or_time_invalid")
                pair.append((doc, digest))
            if pair[1][0].get("legacy_week_sha256") != pair[0][1]:
                raise Pending("focus_to_legacy_binding_invalid")
            out.append(pair)
    return out


def notes(week, cap, fx):
    def disk(name):
        current = cap["engineering_shadow_disk"] if name == "engineering_shadow_disk" else cap[name]["disk"]
        return f"{current['available_bytes']:,}/{current['capacity_bytes']:,}"
    return (weekly_table.fx67_line(week, report=fx) + "\n\n" +
            f"卷读数（{cap['as_of_utc']}，可用/总量，字节）：研究卷 {disk('research_snapshots')}，"
            f"运行卷 {disk('paper_books')}，影子库所在卷 {disk('engineering_shadow_disk')}。")


def weeklies():
    dest = OUTPUT / "two-weeks-2026-12-14"
    if dest.exists():
        return
    rows = seals()
    legacy = [pair[0][0] for pair in rows]
    assessment = sports_market_coverage_assessment.assess(MONDAYS[0], legacy, as_of=NOW)
    focused = [pair[1][0] for pair in rows]
    paired = focused[1].get("two_complete_weeks") or {}
    if (paired.get("weeks") != [w.isoformat() for w in MONDAYS]
            or paired.get("first_week_sha256") != rows[0][1][1]):
        raise Pending("second_focus_report_needs_paired_history")
    footers = [notes(w, weekly_capacity(w), fx67(w)) for w in MONDAYS]
    with TemporaryDirectory(dir=OUTPUT) as parent:
        tmp = Path(parent) / "verified"
        tmp.mkdir()
        (tmp / "legacy.md").write_text(weekly_table.render(assessment, legacy) + "\n\n" + "\n\n".join(footers) + "\n")
        (tmp / "focus.md").write_text("\n\n".join(sports_focus_archive.render(d).rstrip() + "\n\n" + note
                                                 for d, note in zip(focused, footers, strict=True)) + "\n")
        for week, pair in zip(MONDAYS, rows, strict=True):
            for label, (doc, digest) in zip(("legacy", "focus"), pair, strict=True):
                (tmp / f"{label}-{week.isoformat()}.json").write_bytes(encoded(doc))
        result = {"reader_commit": SOURCE, "read_at_utc": NOW.isoformat(), "weeks": [w.isoformat() for w in MONDAYS],
                  "archive_envelope_sha256": [[item[1] for item in pair] for pair in rows],
                  "export_sha256": {f.name:sha256(f.read_bytes()).hexdigest() for f in sorted(tmp.iterdir())}}
        (tmp / "receipt.json").write_bytes(encoded(result))
        os.rename(tmp, dest)


def run(preflight=False):
    if NOW < OPEN:
        if preflight and not (RECEIPTS / "cron-preflight.json").exists():
            with closing(store_psycopg.connect_managed(STUDY)) as conn:
                conn.read_only = True
                store = operating_sports_capture.MarketStore(conn)
                present = {prefix + w.isoformat(): store.latest(prefix + w.isoformat()) is not None
                           for w in MONDAYS for prefix in (sports_market_coverage_assessment.WEEKLY_PREFIX, sports_focus_archive.WEEK_PREFIX)}
            cal = sports_retention_capacity.measure(STUDY)
            report = scottish_news_facts.load(STUDY, NOW, measurement_details=True)
            for_required_source = {r["club_id"]:r["status"] for r in report["feed_days"] if r["date"] == NOW.date().isoformat()}
            fx = as_json("tools.analysis.news_forward_fx67", "report", "--study", STUDY, "--as-of", NOW.isoformat())
            jsonfile(RECEIPTS / "cron-preflight.json",
                     {"at_utc":NOW.isoformat(), "source":SOURCE, "future_product_files": sorted(x.name for x in OUTPUT.iterdir()),
                      "natural_week_archives_present":present, "actual_excerpt":excerpt_size(),
                      "news_status":report["four_week_status"], "current_feed_day_status":for_required_source,
                      "latest_eligible_fx67":fx["eligible_at_cutoff"], "capacity_read_at_utc":cal["as_of_utc"]})
        return
    actions = [("news-opening",news)]
    for week in MONDAYS:
        if NOW.date() >= week + timedelta(days=7):
            actions += [("capacity-"+week.isoformat(), lambda w=week: weekly_capacity(w)),
                        ("fx67-"+week.isoformat(), lambda w=week: fx67(w))]
    if NOW >= SECOND_CLOSE:
        actions.append(("two-week-tables",weeklies))
    status = {}
    for name, action in actions:
        try:
            action()
            status[name] = "ready"
        except Pending as error:
            status[name] = str(error)
        except Exception as error:
            status[name] = "readback_error:" + type(error).__name__
    ready = NOW >= SECOND_CLOSE and all(v == "ready" for v in status.values())
    if ready and (RECEIPTS / "delivery-complete.json").exists():
        return
    record = {"at_utc":NOW.isoformat(), "actions":status, "complete":ready}
    jsonfile(RECEIPTS / (NOW.strftime("%Y%m%dT%H%M%S%fZ") + ".json"), record)
    if ready:
        jsonfile(RECEIPTS / "delivery-complete.json", record)
    elif NOW >= datetime(2026, 12, 20, 23, 42, tzinfo=UTC) and not (RECEIPTS / "schedule-gaps.json").exists():
        jsonfile(RECEIPTS / "schedule-gaps.json", record)


if __name__ == "__main__":
    try:
        run(sys.argv[1:] == ["--preflight"])
    except Exception as err:
        name = NOW.strftime("%Y%m%dT%H%M%S%fZ") + "-reader-failure.json"
        jsonfile(RECEIPTS / name, {"at_utc": NOW.isoformat(), "operation": "preflight" if "--preflight" in sys.argv else "delivery",
                                   "reader_error": type(err).__name__})
        raise
