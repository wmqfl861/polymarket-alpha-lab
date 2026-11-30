"""Read-only OPT-14 measurement from registered Scottish schedules, feeds and pre-match originals."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import unicodedata

from polymarket_alpha_lab.papersim import euro_soccer_sources as schedules, euro_soccer_store as archive
from polymarket_alpha_lab.papersim.euro_soccer_team_news import _id, parse_prematch_news
from polymarket_alpha_lab.papersim.news_iteration_sources import ClubFeedStore, PREFIX
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


REGISTRATION = "c0684f14191b267bccebcbd17e8ccc13223481ee"
PUBLICATION_TIME = "2026-11-30T09:27:27.323360527Z"
# The first representable PostgreSQL timestamp at or after the nanosecond readback.
REGISTERED = datetime.fromisoformat("2026-11-30T09:27:27.323361+00:00")
START = datetime(2026, 12, 7, tzinfo=UTC)
END = datetime(2027, 1, 4, tzinfo=UTC)
CLUBS = {"dundee-fc": "8284", "hearts-fc": "9860"}
ROOT = PREFIX + "opt14/"


def utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("explicit UTC offset required")
    return parsed.astimezone(UTC)


def name_key(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def safe_player(value):
    return (isinstance(value, str) and 0 < len(value) <= 100 and value.isprintable()
            and all(c.isalpha() or c in " -’'." for c in value) and bool(name_key(value)))


def ids(players):
    if not isinstance(players, list) or not players:
        return None
    values = [_id(p.get("id")) if isinstance(p, dict) else None for p in players]
    return set(values) if all(values) and len(set(values)) == len(values) else None


@dataclass
class Sheet:
    fixture: str
    club: str
    received: datetime
    raw_hash: str
    receipt_hash: str
    names: dict
    starters: set | None
    bench: set | None
    missing: set | None

    def citation(self):
        return {"received_utc": self.received.isoformat(), "raw_sha256": self.raw_hash,
                "receipt_sha256": self.receipt_hash}


def team_sheet(fixture, club, raw, at, body_hash, receipt_hash):
    news = parse_prematch_news(replace(fixture, status="scheduled", score=None), raw,
                               source_url=schedules.match_url(fixture.fixture_id), fetched_at=at,
                               registered_sha256=body_hash, as_of=at)
    sheet = Sheet(fixture.fixture_id, club, at, body_hash, receipt_hash, {}, None, None, None)
    if news.blockers:
        return sheet
    home = fixture.home_id == CLUBS[club]
    verified = news.home if home else news.away
    lineup = json.loads(raw)["content"]["lineup"]
    team = lineup["homeTeam" if home else "awayTeam"]
    other = lineup["awayTeam" if home else "homeTeam"]
    names = defaultdict(set)
    for field in ("starters", "subs", "unavailable"):
        for player in team.get(field) or []:
            if not isinstance(player, dict) or not (player_id := _id(player.get("id"))):
                continue
            full = " ".join(s for s in (player.get("firstName"), player.get("lastName")) if isinstance(s, str))
            for alias in (player.get("name"), full):
                if alias and isinstance(alias, str):
                    names[name_key(alias)].add(player_id)
    sheet.names = dict(names)
    if verified.absences_known:
        sheet.missing = {pid for pid, _ in (*verified.unavailable, *verified.uncertain)}
    if news.lineup_mode == "confirmed":
        sheet.starters = set(verified.starters)
        subs = ids(team.get("subs"))
        opponents = set()
        for field in ("starters", "subs", "unavailable"):
            for row in other.get(field) or []:
                if isinstance(row, dict):
                    opponents.add(_id(row.get("id")))
        if subs and not subs.intersection(sheet.starters | opponents):
            sheet.bench = subs
    return sheet


def standings(fact, receipt, extracted, fixture, sheets, cutoff):
    club, status = fact["club_id"], fact["status"]
    base = {"accuracy": "unknown", "accuracy_reason": "unbound_fixture", "novelty": "unknown",
            "lineup": None, "availability": None, "in_starters": None, "in_bench": None,
            "player_id": None, "lead_hours": None, "prospective": False}
    if fixture is None or CLUBS[club] not in (fixture.home_id, fixture.away_id):
        return base
    kickoff = fixture.kickoff
    if receipt < kickoff:
        base["lead_hours"] = (kickoff - receipt).total_seconds() / 3600
    base["kickoff_utc"] = kickoff.isoformat()
    club_rows = [s for s in sheets if s.club == club]
    same_match = sorted((s for s in club_rows if s.fixture == fixture.fixture_id and s.received < kickoff),
                        key=lambda s: s.received)
    named = name_key(fact["player"])

    def players_at(moment):
        return {pid for s in club_rows if s.received <= moment for pid in s.names.get(named, ())}

    prior = [s for s in same_match if s.received <= receipt]
    if prior:
        selected = prior[-1]
        base["availability"] = selected.citation()
        known_ids = players_at(receipt)
        if len(known_ids) == 1 and selected.missing is not None:
            base["novelty"] = "known" if next(iter(known_ids)) in selected.missing else "new"
    if receipt >= kickoff or extracted >= kickoff:
        return dict(base, accuracy_reason="article_or_extraction_at_or_after_kickoff")
    base["prospective"] = True
    if cutoff < kickoff:
        return dict(base, accuracy_reason="kickoff_pending")
    confirmed = [s for s in same_match if s.starters is not None]
    if not confirmed:
        return dict(base, accuracy_reason="no_confirmed_prematch_lineup")
    final = confirmed[-1]
    base["lineup"] = dict(final.citation(), completeness="starters_and_bench" if final.bench is not None else "starters_only")
    possible = players_at(kickoff)
    if len(possible) != 1:
        return dict(base, accuracy_reason="ambiguous_player" if possible else "unresolved_player")
    player = next(iter(possible))
    base.update(player_id=player, in_starters=player in final.starters,
                in_bench=player in final.bench if final.bench is not None else None)
    present = base["in_starters"] or base["in_bench"]
    if status == "doubtful":
        return dict(base, accuracy_reason="doubtful_not_binary")
    if not present and final.bench is None:
        return dict(base, accuracy_reason="unlisted_on_starters_only")
    correct = bool(present) == (status == "returning")
    return dict(base, accuracy="correct" if correct else "incorrect", accuracy_reason="roster_comparison")


def metrics(rows):
    decision = Counter(row["accuracy"] for row in rows)
    judged = decision["correct"] + decision["incorrect"]
    early = [r for r in rows if r["lead_hours"] is not None]
    return {"facts": len(rows), "correct": decision["correct"], "judged": judged,
            "accuracy": decision["correct"] / judged if judged else None, "unknown": decision["unknown"],
            "doubtful": sum(r["status"] == "doubtful" for r in rows),
            "new_and_correct": sum(r["accuracy"] == "correct" and r["novelty"] == "new" for r in rows),
            "median_hours_article_to_kickoff": median(r["lead_hours"] for r in early) if early else None,
            "lead_time_facts": len(early), "lead_time_fixtures": len({r["fixture_id"] for r in early}),
            "extracted_in_time": sum(r["prospective"] for r in rows),
            "accuracy_reasons": dict(sorted(Counter(r["accuracy_reason"] for r in rows).items())),
            "novelty_counts": dict(sorted(Counter(r["novelty"] for r in rows).items()))}


def documents(conn, prefix, cutoff):
    rows = conn.execute("""SELECT source, content, content_sha256, fetched_at FROM papersim.snapshots
        WHERE kind = %s AND starts_with(source, %s) AND fetched_at <= %s ORDER BY fetched_at, source""",
        (archive._DOCUMENT, archive._document_source(prefix), cutoff)).fetchall()
    for source, raw, digest, stored in rows:
        key = source.removeprefix(archive._SOURCE_PREFIX)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("archive document digest mismatch")
        yield key, archive._document(key, raw), digest, stored


def match_originals(conn, fixture, cutoff):
    request = archive.StudyStore.validate_request(schedules.match_url(fixture.fixture_id), None)
    key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    retained = conn.execute("""SELECT content, content_sha256, fetched_at FROM papersim.snapshots
          WHERE kind = %s AND source = %s AND fetched_at < %s AND fetched_at <= %s
          ORDER BY fetched_at, content_sha256""", (archive._RECEIPT, key, fixture.kickoff, cutoff)).fetchall()
    for record, receipt_hash, received in retained:
        receipt = json.loads(bytes(record))
        if (sha256(record).hexdigest() != receipt_hash or receipt["namespace"] != archive._NAMESPACE
                or receipt["request"] != request or receipt["request_key"] != key
                or utc(receipt["received_at"]) != received or utc(receipt["requested_at"]) > received):
            raise ValueError("match receipt binding failure")
        body_hash = receipt["body_sha256"]
        row = conn.execute("""SELECT content, fetched_at FROM papersim.snapshots
                           WHERE content_sha256 = %s AND kind = %s""", (body_hash, archive._RAW)).fetchone()
        if not row or sha256(row[0]).hexdigest() != body_hash or row[1] > received:
            raise ValueError("match original binding failure")
        yield bytes(row[0]), received, body_hash, receipt_hash


def load(root, cutoff, *, measurement_details=False):
    with closing(connect_managed(root)) as conn:
        conn.read_only = True
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            store = ClubFeedStore(conn)
            return compile_report(conn, store, cutoff, measurement_details=measurement_details)


def measurement_tables(conn, cutoff, articles, feeds, agenda, stock):
    versions = sorted(articles.values(), key=lambda row: (row["first_received_utc"], row["article_id"]))
    windows = []
    for fixture in sorted(agenda.values(), key=lambda f: (f.kickoff, f.fixture_id)):
        if not REGISTERED - timedelta(days=8) <= fixture.kickoff <= min(cutoff, END):
            continue
        for club, team_id in CLUBS.items():
            if team_id not in (fixture.home_id, fixture.away_id):
                continue
            rows = [row for row in versions if row["club_id"] == club
                    and fixture.kickoff - timedelta(days=1) <= utc(row["published_utc"]) < fixture.kickoff]
            windows.append({"club_id": club, "fixture_id": fixture.fixture_id, "kickoff_utc": fixture.kickoff.isoformat(),
                            "versions_published_in_prior_24h": len(rows),
                            "also_received_before_kickoff": sum(utc(row["first_received_utc"]) < fixture.kickoff for row in rows)})
    cycles = defaultdict(Counter)
    for _, doc, _, _ in documents(conn, PREFIX + "cycles/", cutoff):
        measurement = doc.get("article_measurement")
        if measurement:
            day = utc(doc["source_cutoff_utc"]).date().isoformat()
            cycles[day][measurement["status"]] += 1
    attempts = defaultdict(Counter)
    for key, doc, _, _ in documents(conn, PREFIX + "attempts/", cutoff):
        if doc.get("output_schema") == "scottish-availability-v1":
            attempts[key.rsplit("/", 3)[-3]][doc["status"]] += 1
    packets = {key.rsplit("/", 1)[-1] for key, *_ in documents(conn, ROOT + "packets/", cutoff)}
    successes = {key.rsplit("/", 1)[-1] for key, *_ in documents(conn, ROOT + "success/", cutoff)}
    days = []
    day = REGISTERED.date()
    while day <= cutoff.date() and day < END.date():
        iso = day.isoformat()
        received = [row for row in versions if utc(row["first_received_utc"]).date() == day]
        days.append({"day": iso, "complete_utc_day": day < cutoff.date(),
                     "feeds": {club: next((r["status"] for r in feeds if r["date"] == iso and r["club_id"] == club),
                                          "no_archive_record") for club in CLUBS},
                     "versions_first_received": len(received),
                     "new_after_registration_excluding_stock": sum(row["article_id"] not in stock
                         and utc(row["first_received_utc"]) >= REGISTERED for row in received),
                     "extraction_packet_sealed": iso in packets, "extraction_success_sealed": iso in successes,
                     "classified_failures": dict(attempts[iso]), "worker_status_counts": dict(cycles[iso])})
        day += timedelta(days=1)
    return {"article_versions": versions, "club_match_windows": windows, "utc_days": days}


def compile_report(conn, store, cutoff, *, measurement_details=False):
    feeds = []
    versions = {}
    diagnostics = {}
    for key, feed, digest, _ in documents(conn, PREFIX + "feeds/", cutoff):
        club = feed.get("source")
        if club not in CLUBS:
            continue
        day = key.rsplit("/", 1)[1]
        if not REGISTERED.date().isoformat() <= day < END.date().isoformat():
            continue
        feed_row = {"club_id": club, "date": day, "status": feed["status"], "document_sha256": digest}
        items = store.article_inventory(feed, diagnostics=True) if measurement_details else store.article_inventory(feed)
        feed_row["versions_in_original"] = len(items)
        if feed["status"] == "archived":
            feed_row.update(raw_sha256=feed["raw_sha256"], receipt_sha256=feed["receipt_sha256"])
        for item in items:
            meta = (item["version_received_utc"], item["raw_sha256"], item["receipt_sha256"])
            previous = versions.get(item["id"])
            if previous is None or utc(meta[0]) < utc(previous[0]):
                versions[item["id"]] = meta
                if measurement_details:
                    published = utc(item["published_utc"])
                    diagnostics[item["id"]] = {
                        "article_id": item["id"], "club_id": club, "published_utc": published.isoformat(),
                        "updated_utc": item["updated_utc"], "first_received_utc": meta[0],
                        "publication_to_receipt_hours": (utc(meta[0]) - published).total_seconds() / 3600,
                        "raw_sha256": meta[1], "receipt_sha256": meta[2],
                        **{k: item[k] for k in ("body_keyword_hits", "hits_in_excerpt", "hits_outside_excerpt")},
                    }
        feeds.append(feed_row)
    article_docs = list(documents(conn, ROOT + "articles/", cutoff))
    success_seals = {}
    for _, success, _, saved in documents(conn, ROOT + "success/", cutoff):
        for article in success["articles"]:
            encoded = archive._encode(article)
            success_seals.setdefault((article["article_id"], sha256(encoded).digest()), saved)
    stock = {doc["article_id"] for _, doc, _, _ in documents(conn, ROOT + "seen/", cutoff) if doc["initial_stock"]}
    packet_gaps = {}
    for key, packet, _, _ in documents(conn, ROOT + "packets/", cutoff):
        for entry in packet["gaps"]:
            if re.fullmatch(r"[a-z0-9_]+",entry["reason"]):
                packet_gaps[entry["article_id"]] = entry["reason"]
    errors = [{"date": key.split("/")[-3], "status": doc["status"], "attempt_utc": doc["at_utc"],
               "document_sha256": digest}
              for key, doc, digest, _ in documents(conn, PREFIX + "attempts/", cutoff)
              if doc.get("output_schema") == "scottish-availability-v1" and re.fullmatch(r"[a-z0-9_]+", doc["status"])]
    # Reconstruct the schedule available to the extractor for each timestamp. A current
    # schedule supplies kickoff/club identity and the fixtures to inspect for archived evidence.
    agenda = {f.fixture_id: f for f in store.scottish_fixtures(cutoff)
              if {f.home_id, f.away_id}.intersection(CLUBS.values())}
    needed = {fact.get("fixture_id") for _, doc, _, _ in article_docs for fact in doc["facts"]}
    covered = [f for f in agenda.values() if f.fixture_id in needed or
               REGISTERED - timedelta(days=8) <= f.kickoff <= min(cutoff + timedelta(days=22), END + timedelta(days=22))]
    sheets = []
    for fixture in covered:
        for raw, at, digest, receipt in match_originals(conn, fixture, cutoff):
            for club, team_id in CLUBS.items():
                if team_id in (fixture.home_id, fixture.away_id):
                    sheets.append(team_sheet(fixture, club, raw, at, digest, receipt))
    entries, projected, schedules_at = [], set(), {}
    for key, doc, digest, stored_at in article_docs:
        article, club = doc["article_id"], doc["club_id"]
        received, extracted = map(utc, (doc["received_utc"], doc["extracted_at_utc"]))
        meta = versions.get(article)
        if (club not in CLUBS or not re.fullmatch("club/" + re.escape(club) + "/[a-f0-9]{64}", article)
                or key != ROOT + "articles/" + article.rsplit("/", 1)[1] or article in projected
                or not meta or meta != (doc["received_utc"], doc["raw_sha256"], doc["receipt_sha256"])
                or article in stock or not received <= extracted <= stored_at <= cutoff):
            raise ValueError("unbound article, original or extraction clock")
        projected.add(article)
        seen = set()
        saved = success_seals.get((article, sha256(archive._encode(doc)).digest()), stored_at)
        first_seal = min(saved, stored_at)
        if received not in schedules_at:
            schedules_at[received] = {f.fixture_id: f for f in store.scottish_fixtures(received)}
        for fact in doc["facts"]:
            if (fact["club_id"] != club or fact["article_id"] != article or fact["status"] not in ("absent", "doubtful", "returning")
                    or not safe_player(fact["player"]) or (fact["fixture_id"] is not None and not _id(fact["fixture_id"]))):
                raise ValueError("invalid extracted fact")
            unique = (name_key(fact["player"]), fact["status"], fact["fixture_id"])
            if unique in seen:
                continue
            seen.add(unique)
            target = agenda.get(fact["fixture_id"])
            announced = schedules_at[received].get(fact["fixture_id"])
            if not target or not announced or (target.home_id, target.away_id, target.kickoff) != (
                    announced.home_id, announced.away_id, announced.kickoff):
                target = None
            measured = standings(fact, received, max(extracted, first_seal), target, sheets, cutoff)
            if measurement_details:
                published = utc(diagnostics[article]["published_utc"])
                measured.update(published_utc=published.isoformat(), publication_to_kickoff_hours=(
                    (target.kickoff - published).total_seconds() / 3600 if target else None))
            entries.append({**{field: fact[field] for field in ("player","fixture_id","status","club_id","article_id")},
                            "received_utc": received.isoformat(), "extracted_at_utc": extracted.isoformat(),
                            "first_extraction_seal_utc": first_seal.isoformat(), "article_document_sha256": digest,
                            "raw_sha256": doc["raw_sha256"], "receipt_sha256": doc["receipt_sha256"], **measured})
    pilot = [r for r in entries if REGISTERED <= utc(r["received_utc"]) < START]
    four = [r for r in entries if START <= utc(r["received_utc"]) < END]
    actual = {}
    for sheet in sorted(sheets, key=lambda s: s.received):
        if sheet.starters is not None:
            actual[(sheet.fixture, sheet.club)] = dict(fixture_id=sheet.fixture, club_id=sheet.club,
                    starters=len(sheet.starters), bench=len(sheet.bench) if sheet.bench is not None else None,
                    **sheet.citation())
    pending = [{"article_id": article, "received_utc": meta[0],
                "reason": packet_gaps.get(article, "no_successful_extraction_by_cutoff")} for article, meta in sorted(versions.items())
               if article not in stock and article not in projected and utc(meta[0]) >= REGISTERED]
    seen_days = {(r["date"], r["club_id"]) for r in feeds}
    missing_days = []
    day = REGISTERED.date()
    while day < min(cutoff.date(), END.date()):
        missing_days.extend({"club_id": club, "date": day.isoformat()} for club in CLUBS if (day.isoformat(),club) not in seen_days)
        day += timedelta(days=1)
    extra = {"measurement_details": measurement_tables(conn, cutoff, diagnostics, feeds, agenda, stock)} if measurement_details else {}
    return {**extra, "registration_commit": REGISTRATION, "remote_main_verified_at_utc": PUBLICATION_TIME, "as_of_utc": cutoff.isoformat(),
            "four_week_start": START.isoformat(), "four_week_end_exclusive": END.isoformat(),
            "four_week_status": "complete_time_window" if cutoff >= END else "collecting" if cutoff >= START else "not_started",
            "feed_days": feeds, "missing_completed_feed_days": missing_days,
            "missing_scottish_schedule_at_cutoff": not bool(agenda), "extraction_failures": errors,
            "archived_article_versions": len(versions), "initial_stock_marked_by_worker": sorted(stock),
            "extracted_article_versions": len(projected), "articles_pending_or_unread": pending,
            "pre_registration_versions": sum(utc(m[0]) < REGISTERED for m in versions.values()),
            "confirmed_sheets_with_real_originals": list(actual.values()), "pilot": metrics(pilot),
            "four_complete_weeks": metrics(four), "facts_by_article": sorted(entries, key=lambda r: (
                r["received_utc"], r["article_id"], name_key(r["player"]), r["status"], r["fixture_id"] or ""))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True, help="Registered European research study root")
    parser.add_argument("--as-of", type=utc, required=True)
    parser.add_argument("--measurement-details", action="store_true",
                        help="Include publication lead times, excerpt coverage and daily extraction receipts")
    args = parser.parse_args()
    if not REGISTERED <= args.as_of <= datetime.now(UTC):
        parser.error("Select a completed evidence cutoff on or after registration")
    print(json.dumps(load(args.study, args.as_of, measurement_details=args.measurement_details),
                     ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
