"""Construct synthetic sealed coverage with the same per-fixture evidence path as the collector."""

from datetime import UTC, datetime, time, timedelta
from hashlib import sha256
import json

from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture
from polymarket_alpha_lab.papersim import sports_capture_windows as windows
from polymarket_alpha_lab.papersim.euro_soccer_store import document_bytes
from polymarket_alpha_lab.papersim.sports_market_coverage_assessment import LEAGUE_WEEK_PREFIX, REGISTERED_LEAGUES


def digest(value):
    return sha256(value.encode()).hexdigest()


def part(week, league, scheduled, complete):
    closed = datetime.combine(week + timedelta(weeks=1), time(), tzinfo=UTC)
    if type(scheduled) is not int or type(complete) is not int or not 0 <= complete <= scheduled:
        return {"week_start_utc": week.isoformat(), "as_of_utc": closed.isoformat(),
                "leagues": {league: {"scheduled": scheduled, "all_three_complete": complete}}}
    kickoff = closed - timedelta(days=2)
    fixtures, records = [], []
    for number in range(scheduled):
        game = {"league": league, "fixture_id": str(number), "home_id": "h" + str(number),
                "away_id": "v" + str(number), "kickoff": kickoff.isoformat()}
        fixtures.append(game)
        for slot, lead in (("lineup", 45), ("forward", 25), ("closing", 2)):
            if slot == "closing" and number >= complete:
                continue
            key = f"synthetic/{week}/{league}/{number}/{slot}"
            book = digest(key + "/book")
            record = dict(game, slot=slot, received_at=(kickoff - timedelta(minutes=lead)).isoformat(),
                          complete=True, gaps=[], lineup_sha256=digest(key + "/lineup") if slot == "lineup" else None,
                          book_sha256=book, references=[{"sha256": book}])
            if league in euro_soccer_sources.LEAGUES:
                window_key = f"{windows.NAMESPACE}{league}/{number}/h{number}-v{number}/{game['kickoff']}/{slot}"
            else:
                window_key = f"{operating_sports_capture.NAMESPACE}{league}/{number}/h{number}/v{number}/{game['kickoff']}/{slot}"
            record["slot_record_sha256"] = sha256(document_bytes(window_key, record)).hexdigest()
            records.append(record)
    result = windows.coverage(fixtures, records, week, closed, {league}, include_receipts=True)
    body = digest(json.dumps({"league": league, "fixtures": fixtures}, sort_keys=True))
    receipt = {"test_source": league, "received_at": closed.isoformat(), "body_sha256": body}
    result["calendars"] = {league: [{"sha256": body, "receipt_sha256": digest(json.dumps(receipt, sort_keys=True)),
                                    "received_at": closed.isoformat()}]}
    return result


def archive(week, *, nba=(10, 9), por=(0, 0)):
    closed = datetime.combine(week + timedelta(weeks=1), time(), tzinfo=UTC)
    counts = {"nba": nba, "por": por}
    doc = {"week_start_utc": week.isoformat(), "sealed_at_utc": (closed + timedelta(minutes=1)).isoformat(),
           "first_collection_week_partial": False,
           "leagues": {league: part(week, league, *counts.get(league, (0, 0))) for league in REGISTERED_LEAGUES}}
    seal_sample(doc)
    return doc


def seal_sample(doc):
    prefix = LEAGUE_WEEK_PREFIX + doc["week_start_utc"] + "/"
    doc["league_report_sha256"] = {league: sha256(document_bytes(prefix + league, payload)).hexdigest()
                                 for league, payload in doc["leagues"].items()}


def sample_records(documents, prefix, *, with_sha256):
    assert with_sha256
    return [(key, value, sha256(document_bytes(key, value)).hexdigest())
            for key, value in documents.items() if key.startswith(prefix)]
