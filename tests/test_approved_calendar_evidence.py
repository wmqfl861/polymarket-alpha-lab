import copy
from hashlib import sha256
import json

import pytest

from tools.historical_replay import approved_calendar_evidence as cal


AS_OF = "2026-12-05T10:30:00Z"
FIXTURE = {"registered_fixture": "gamma:epl:test", "league": "epl", "sport": "football", "home": "Chelsea FC",
           "away": "Liverpool FC", "kickoff_beijing": "2026-12-05T20:30:00+08:00"}
KICK = "2026-12-05T12:30:00Z"


def encoded(doc):
    return json.dumps(doc, sort_keys=True).encode()


def game(**changes):
    return {"matchID": 12, "leagueSeason": 2026, "leagueShortcut": "pl", "group": {"groupOrderID": 14},
            "team1": {"teamName": "Chelsea"}, "team2": {"teamName": "Liverpool"}, "matchIsFinished": False,
            "matchDateTimeUTC": KICK, "goals": [], "matchResults": [], **changes}


class Reader:
    def __init__(self):
        self.releases = {}
        self.reads = []

    def add(self, tag, original, received, published, *, source="openligadb", proof=True, event_changes=None,
            league="epl", round_number=None):
        digest = sha256(tag.encode()).hexdigest()
        path, receipt_path = "original.json", "receipt.json" if proof else None
        a = cal.Anchor(source, league, "public-fixtures", tag, digest, path, published, receipt_path, round_number)
        raw = encoded(original)
        url = ("https://api.openligadb.de/getmatchdata/pl/2026" + (f"/{round_number}" if round_number else "")
               if source == "openligadb" else "https://openfootball.github.io/football.json/2026-27/en.1.json")
        event = {"url": url, "requested_at": received, "received_at": received, "status": 200,
                 "bytes": len(raw), "sha256": sha256(raw).hexdigest(), **(event_changes or {})}
        values = {path: raw}
        if proof:
            values[receipt_path] = encoded(event)
        files = [{"path": p, "bytes": len(b), "sha256": sha256(b).hexdigest(), "receipt_id": tag + p,
                  "publisher_received_at": received, "source_published_at": None} for p, b in values.items()]
        self.releases[a.pin] = (a, {"files": files, "version": tag}, values)
        return a

    def request(self, operation, as_of):
        assert operation == "list"
        return {"entries": [{"dataset_id": a.dataset, "version": a.version, "manifest_sha256": a.manifest_sha256,
                             "published_at": a.center_published_at, "batch_id": i + 1}
                            for i, (a, _, _) in enumerate(self.releases.values())
                            if cal.instant(a.center_published_at) <= cal.instant(as_of)]}

    def manifest(self, *pin, as_of):
        base, manifest, _ = self.releases[pin]
        assert cal.instant(base.center_published_at) <= cal.instant(as_of)
        return manifest

    def read(self, manifest, members, as_of):
        selected, = [(a, fs) for a, _, fs in self.releases.values() if a.version == manifest["version"]]
        anchor, body = selected
        self.reads.append(anchor)
        return {f["path"]: body[f["path"]] for f in members}


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(cal, "BASE", ())
    monkeypatch.setattr(cal, "DELTA_TIME", "2030-01-01T00:00:00Z")
    monkeypatch.setattr(cal, "DIRECT_FIRST", {**cal.DIRECT_FIRST, "published_at": "2030-01-01T00:00:00Z"})
    return Reader()


def decision(reader, *anchors, source="openligadb", cutoff=AS_OF):
    report = cal.calendar_evidence([FIXTURE], cutoff, reader=reader, anchors=anchors)
    row, = report["fixtures"]
    assert row["registered_fixture"] == FIXTURE["registered_fixture"]
    return row["sources"][source]


def versions(reader, *, current=None, prior=None, proof=True, event_changes=None, now="10:21:00"):
    earlier = reader.add("first", [game()] if prior is None else prior, "2026-12-05T09:00:00Z",
                         "2026-12-05T09:01:00Z", proof=proof)
    later = reader.add("next", [game()] if current is None else current, "2026-12-05T" + now + "Z",
                       "2026-12-05T10:29:59Z", event_changes=event_changes)
    return earlier, later


def test_identical_source_body_separate_actual_receipts_and_deduplicated_publication(reader):
    first, later = versions(reader)
    evidence = decision(reader, later, first, later)
    assert (evidence["state"], evidence["freshness"], evidence["reschedule"]) == ("fresh", "fresh", "unchanged")
    assert evidence["receipt"]["sha256"] == evidence["previous_receipt"]["sha256"]
    assert evidence["receipt"]["http_received_at"] != evidence["previous_receipt"]["http_received_at"]
    assert reader.reads.count(later) == 1 and evidence["age_seconds"] == 540
    assert evidence["kickoff_utc"] == "2026-12-05T12:30:00+00:00" and evidence["unplayed"] is True


def test_observed_change_requires_same_identity_explicit_utc_and_both_raw_http_events(reader):
    a, b = versions(reader, prior=[game(matchDateTimeUTC="2026-12-05T14:30:00Z")])
    assert decision(reader, a, b)["reschedule"] == "changed"
    assert decision(reader, b)["reschedule"] == "unverified"
    a, b = versions(reader, proof=False)
    assert decision(reader, a, b)["reschedule"] == "unverified"
    a, b = versions(reader, prior=[game(matchID=13)])
    assert decision(reader, a, b)["reschedule"] == "unverified"


@pytest.mark.parametrize(("now", "freshness", "state"), [
    ("10:05:00", "fresh", "fresh"), ("10:04:59", "expired", "historical"),
])
def test_freshness_uses_real_http_inclusive_25_minutes(reader, now, freshness, state):
    a, b = versions(reader, now=now)
    result = decision(reader, a, b)
    assert (result["state"], result["freshness"]) == (state, freshness)


@pytest.mark.parametrize("update", [
    "2026-12-05T10:25:00Z", "2026-12-05T11:30:00", "2026-12-06T12:00:00",
])
def test_future_or_uncertain_update_cannot_certify_latest(reader, update):
    a, b = versions(reader, current=[game(lastUpdateDateTime=update)])
    result = decision(reader, a, b)
    assert result["state"] == "unchecked"
    assert "modification_after_observation_or_zone_uncertain" in result["reasons"]


@pytest.mark.parametrize(("current", "reason"), [
    ([game(team1={"teamName": "Liverpool"}, team2={"teamName": "Chelsea"})], "reversed_pair"),
    ([game(), game(matchID=18)], "ambiguous_pair"),
    ([game(matchDateTimeUTC=None)], "unmatched_pair"),
    ([game(goals=[{}])], "unplayed_unverified"),
    ([game(matchIsFinished=True)], "unplayed_unverified"),
    ([game(leagueShortcut="bl1")], "invalid_pinned_calendar"),
    ([game(matchIsFinished="false")], "invalid_pinned_calendar"),
])
def test_newest_version_never_promotes_earlier_usable_material(reader, current, reason):
    a, b = versions(reader, current=current)
    result = decision(reader, a, b)
    assert result["state"] != "fresh" and reason in result["reasons"]
    assert result["receipt"]["version"] == b.version


@pytest.mark.parametrize("changes", [
    {"status": 403}, {"bytes": 0}, {"sha256": "a" * 64}, {"url": "https://example.com/fixture"},
    {"requested_at": "2026-12-06T10:30:01Z"}, {"received_at": "2026-12-05T10:31:00Z"},
])
def test_invalid_new_http_receipt_does_not_fall_back_to_an_older_entry(reader, changes):
    a, b = versions(reader, event_changes=changes)
    result = decision(reader, a, b)
    assert result["state"] == "unchecked" and result["receipt"]["version"] == b.version


def test_a_future_publication_is_not_queried_and_conflicting_same_second_blocks(reader):
    a, b = versions(reader)
    future = reader.add("tomorrow", [game()], AS_OF, "2026-12-06T10:30:00Z")
    assert decision(reader, a, b, future)["state"] == "fresh" and future not in reader.reads
    conflict = reader.add("conflict", [game(matchID=15)], "2026-12-05T10:21:00Z", "2026-12-05T10:29:58Z")
    result = decision(reader, a, b, conflict)
    assert result["state"] == "unchecked" and "conflicting_source_version_at_same_time" in result["reasons"]


@pytest.mark.parametrize(("clock", "reason"), [(None, "missing_time"), ("12:30", "unspecified_timezone")])
def test_openfootball_name_and_day_only_remain_diagnostic(reader, clock, reason):
    g = {"date": "2026-12-05", "time": clock, "team1": "Chelsea", "team2": "Liverpool", "round": "Matchday 14"}
    f = reader.add("openfootball", {"matches": [g]}, "2026-12-05T10:21:00Z", "2026-12-05T10:29:00Z",
                   source="openfootball")
    result = decision(reader, f, source="openfootball")
    assert result["kickoff_utc"] is None and reason in result["reasons"]
    assert result["unplayed"] is None and result["reschedule"] == "unverified"


def test_irrelevant_round_and_invalid_league_and_duplicate_market_fixtures(reader):
    a, b = versions(reader)
    wrong_round = reader.add("round13", [game(group={"groupOrderID": 13}, team1={"teamName": "Brentford"})],
                             "2026-12-05T10:25:00Z", "2026-12-05T10:30:00Z", round_number=13)
    assert decision(reader, a, b, wrong_round)["state"] == "fresh"
    with pytest.raises(ValueError, match="unregistered"):
        reader.add("unregistered", [], AS_OF, AS_OF, league="fl1")
    with pytest.raises(ValueError, match="duplicate"):
        cal.calendar_evidence([FIXTURE, copy.copy(FIXTURE)], AS_OF, reader=reader)
