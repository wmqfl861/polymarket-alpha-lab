"""Fixed pregame market windows and UTC league-week coverage, independent of model signals."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta

WINDOWS = ("lineup", "forward", "closing")
LEAD_MINUTES = {"lineup": (30, 75), "forward": (20, 30), "closing": (0, 3)}
NAMESPACE = "sports-market-windows-v1/"


def capture_window(kickoff, received):
    if kickoff.utcoffset() is None or received.utcoffset() is None:
        raise ValueError("aware timestamps required")
    lead = (kickoff - received).total_seconds()
    return next((slot for slot, (end, start) in LEAD_MINUTES.items() if end * 60 < lead <= start * 60), None)


def week_start(stamp):
    day = stamp.astimezone(UTC).date()
    return day - timedelta(days=day.weekday())


def fixture_identity(fixture):
    return (fixture["league"], fixture["fixture_id"], fixture["home_id"], fixture["away_id"],
            datetime.fromisoformat(fixture["kickoff"]))


def week_records(store, prefix, leagues, week, *, include_receipts=False):
    result = []
    for league in sorted(leagues):
        key = prefix + league + "/"
        entries = store.records(key, with_sha256=True) if include_receipts else store.records(key)
        for entry in entries:
            document = entry[1]
            if week_start(datetime.fromisoformat(document["kickoff"])) == week:
                if include_receipts:
                    teams = (document["home_id"], document["away_id"])
                    if prefix == NAMESPACE:
                        teams = ("-".join(teams),)
                    binding = "/".join((document["league"], document["fixture_id"], *teams,
                                        document["kickoff"], document["slot"]))
                    if entry[0] != prefix + binding:
                        raise ValueError("archived window key does not match fixture evidence")
                    document = document | {"slot_record_sha256": entry[2]}
                result.append(document)
    return result


def _fixture_receipt(identity, slots):
    _, fixture, home, away, kickoff = identity
    windows = {}
    for slot, doc in slots.items():
        if "references" in doc:
            sources = {item["sha256"] for item in doc["references"]}
        else:
            sources = set(doc["gamma_and_book_sha256s"])
        if doc["book_sha256"] is not None and doc["book_sha256"] not in sources:
            raise ValueError("archived book is missing from the window's source references")
        if doc["complete"] and (doc["gaps"] or not doc["book_sha256"]
                                or (slot == "lineup" and not doc["lineup_sha256"])):
            raise ValueError("complete window lacks its original evidence")
        item = {key: doc[key] for key in ("slot_record_sha256", "received_at", "book_sha256", "complete")}
        if slot == "lineup":
            item["lineup_sha256"] = doc["lineup_sha256"]
        windows[slot] = item
    return {"fixture_id": fixture, "home_id": home, "away_id": away, "kickoff": kickoff.isoformat(), "windows": windows}


def coverage(fixtures, records, week, as_of, leagues, *, include_receipts=False):
    """Count known scheduled fixtures, completed windows and simultaneous complete books separately."""
    if not isinstance(week, date) or week.weekday() != 0 or as_of.utcoffset() is None:
        raise ValueError("expected a UTC Monday and an aware cutoff")
    by_id = {}
    for fixture in fixtures:
        identity = fixture_identity(fixture)
        if week_start(identity[-1]) != week:
            continue
        if identity[0] not in leagues:
            raise ValueError("unregistered league")
        by_id[identity] = fixture
    covered = defaultdict(dict)
    for doc in records:
        identity = fixture_identity(doc)
        if identity not in by_id or doc["slot"] not in WINDOWS:
            continue
        received = datetime.fromisoformat(doc["received_at"])
        if received > as_of or capture_window(identity[-1], received) != doc["slot"]:
            continue
        slots = covered[identity]
        if doc["slot"] in slots:
            raise ValueError("duplicate fixture-window receipt")
        slots[doc["slot"]] = doc
    rows = {}
    for league in sorted(leagues):
        games = [key for key in by_id if key[0] == league]
        elapsed = {slot: sum(as_of >= key[-1] - timedelta(minutes=LEAD_MINUTES[slot][0]) for key in games)
                   for slot in WINDOWS}
        snapshots = {slot: sum(bool(covered[key].get(slot, {}).get("book_sha256")) for key in games)
                     for slot in WINDOWS}
        complete = {slot: sum(covered[key].get(slot, {}).get("complete") is True for key in games)
                    for slot in WINDOWS}
        all_windows = sum(all(covered[key].get(slot, {}).get("complete") is True for slot in WINDOWS)
                          for key in games)
        gaps = Counter()
        for key in games:
            for slot in WINDOWS:
                if slot in covered[key]:
                    gaps.update(covered[key][slot].get("gaps", []))
                elif as_of >= key[-1] - timedelta(minutes=LEAD_MINUTES[slot][0]):
                    gaps["elapsed_without_qualifying_capture/" + slot] += 1
        rows[league] = {"scheduled": len(games), "window_elapsed": elapsed, "books_received": snapshots,
                        "same_batch_complete": complete, "all_three_complete": all_windows,
                        "three_window_rate": all_windows / len(games) if games else None,
                        "gaps": dict(sorted(gaps.items()))}
        if include_receipts:
            rows[league]["fixture_receipts"] = [_fixture_receipt(key, covered[key]) for key in sorted(games)]
    return {"week_start_utc": week.isoformat(), "as_of_utc": as_of.isoformat(), "leagues": rows}
