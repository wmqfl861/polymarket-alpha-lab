from collections import defaultdict
import copy
from hashlib import sha256
import json
from threading import Barrier

import pytest

from tools.historical_replay import approved_calendar_evidence as cal
from tools.historical_replay import calendar_snapshot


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
            league="epl", round_number=None, status_key="status"):
        digest = sha256(tag.encode()).hexdigest()
        path, receipt_path = "original.json", "receipt.json" if proof else None
        a = cal.Anchor(source, league, "public-fixtures", tag, digest, path, published, receipt_path, round_number)
        raw = encoded(original)
        url = ("https://api.openligadb.de/" + cal.OPENLIGADB_SEASONS[league].source_path + (f"/{round_number}" if round_number else "")
               if source == "openligadb" else "https://openfootball.github.io/football.json/2026-27/en.1.json")
        event = {"url": url, "requested_at": received, "received_at": received, status_key: 200,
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
    monkeypatch.setattr(cal, "DIRECT_SECOND", {**cal.DIRECT_SECOND, "published_at": "2030-01-01T00:00:00Z"})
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


@pytest.mark.parametrize("break_latest_receipt", [False, True])
def test_independent_center_versions_load_concurrently_with_the_same_cutoff_and_result(reader, break_latest_receipt):
    first, later = versions(reader, event_changes={"status": 429} if break_latest_receipt else None)
    serial = cal.calendar_evidence([FIXTURE], AS_OF, reader=reader, anchors=[later, first])
    simultaneous_manifests = Barrier(2, timeout=5)

    class OrdinaryReader(Reader, cal.HistoryReader):
        def manifest(self, *pin, as_of):
            assert as_of == AS_OF
            simultaneous_manifests.wait()
            return super().manifest(*pin, as_of=as_of)

    ordinary = OrdinaryReader()
    ordinary.releases = reader.releases
    assert cal.calendar_evidence([FIXTURE], AS_OF, reader=ordinary, anchors=[later, first]) == serial
    assert sorted(a.version for a in ordinary.reads) == ["first", "next"]


def test_approved_competitions_without_a_verified_original_do_not_affect_other_fixtures(reader, monkeypatch):
    monkeypatch.setattr(calendar_snapshot, "OPENLIGADB_LEAGUES", frozenset({"epl"}))
    first, later = versions(reader)
    independent = {"por", "scop", "bel1", "nor", "tur"}
    missing = [{**FIXTURE, "league": league, "registered_fixture": "gamma:" + league + ":test"}
               for league in sorted(independent)]
    assert cal.CALENDAR_LEAGUES == set(cal.LEAGUES) | independent
    assert all("openfootball" not in cal.calendar_sources(league) for league in independent)
    results = cal.calendar_evidence([FIXTURE, *missing], AS_OF, reader=reader, anchors=(first, later))
    england, *other = results["fixtures"]
    assert england["sources"]["openligadb"]["state"] == "fresh"
    assert [row["league"] for row in other] == [row["league"] for row in missing]
    assert all(row["sources"] == {} and row["reason"] == "no_verified_calendar_source" for row in other)
    assert set(reader.reads) == {first, later}


@pytest.mark.parametrize(("changes", "reason"), [
    ({}, None), ({"leagueId": 5996}, "invalid_pinned_calendar"), ({"leagueSeason": 2025}, "invalid_pinned_calendar"),
    ({"leagueShortcut": "pl"}, "invalid_pinned_calendar"), ({"matchIsFinished": True}, "unplayed_unverified"),
    ({"matchID": 83259}, "reschedule_not_verified"),
])
def test_registered_bundesliga_receipts_bind_the_exact_league_status_and_match(reader, changes, reason):
    # Fields from the retained Bundesliga season response 575235cc…; the second GET below is a test clock.
    observed = {"matchID": 83258, "leagueId": 4937, "leagueShortcut": "bl1", "leagueSeason": 2026,
                "group": {"groupOrderID": 12}, "team1": {"teamName": "SC Freiburg"},
                "team2": {"teamName": "TSG Hoffenheim"}, "lastUpdateDateTime": "2026-11-20T12:05:20.56",
                "matchDateTimeUTC": "2026-12-05T14:30:00Z", "matchIsFinished": False, "goals": [], "matchResults": []}
    fixture = {**FIXTURE, "registered_fixture": "gamma:bun:90118402", "league": "bun", "home": "SC Freiburg",
               "away": "TSG 1899 Hoffenheim", "kickoff_beijing": "2026-12-05T22:30:00+08:00"}
    first = reader.add("previous", [observed], "2026-12-03T13:27:25.361009Z", "2026-12-05T10:00:00Z",
                       league="bun", status_key="http_status", event_changes={"requested_at": "2026-12-03T13:27:21.957550Z"})
    second = reader.add("next", [{**observed, **changes}], "2026-12-05T10:21:00Z", "2026-12-05T10:25:00Z", league="bun")
    data, = cal.calendar_evidence([fixture], AS_OF, reader=reader, anchors=[first, second])["fixtures"]
    result = data["sources"]["openligadb"]
    if reason:
        assert result["state"] != "fresh" and reason in result["reasons"]
    else:
        assert (result["state"], result["round"], result["reschedule"]) == ("fresh", 12, "unchanged")
        for receipt in (result["receipt"], result["previous_receipt"]):
            assert receipt["source_competition"] == {"league": "bun", "league_id": 4937, "shortcut": "bl1", "season": 2026}
            assert receipt["source_url"] == "https://api.openligadb.de/getmatchdata/bl1/2026"
            assert receipt["http_status"] == 200
        assert result["previous_receipt"]["http_requested_at"] != result["previous_receipt"]["http_received_at"]
    first_only, = cal.calendar_evidence([fixture], AS_OF, reader=reader, anchors=[first])["fixtures"]
    assert set(first_only["sources"]["openligadb"]["reasons"]) == {"expired_source_http_receipt", "reschedule_not_verified"}


def test_eredivisie_native_http_receipt_binds_the_official_route_clock_and_competition():
    source_path = "getmatchdata/ere/2026"
    sha = "4802adf25979cc2134958d04b8c27a3abf7cc0a46610adad8af4fc2dc028aa6a"
    original = {"sha256": sha, "bytes": 353124}
    anchor = cal.Anchor("openligadb", "ere", "test", "test", "a" * 64, "original", "2026-12-05T13:00:00Z", "http")
    receipt = {"receipt_kind": "producer_direct_http_capture", "source": "openligadb", "source_family": "openligadb",
               "method": "GET", "http_status": 200, "state": "ok", "source_path": source_path,
               "source_url": "https://api.openligadb.de/" + source_path, "upstream_revision": None,
               "source_requested_at": "2026-12-05T12:51:18.938956Z", "request_started_at": "2026-12-05T12:51:18.938956Z",
               "headers_received_at": "2026-12-05T12:51:19.738410Z", "publisher_received_at": "2026-12-05T12:51:20.740725Z",
               "response_body_bytes": 353124, "sha256": sha, "license": "ODbL-1.0",
               "attribution": "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0.",
               "publisher_receipt_id": "pm861-http-observation-v1:c07ad939255f553693aae5bc71d2f3e5a3306250e9b8866f4dc7c3f5eb3126ae"}
    cutoff = cal.instant(anchor.center_published_at)
    checked = cal._http_receipt(encoded(receipt), anchor, original, cutoff)
    assert checked["http_headers_received_at"] == "2026-12-05T12:51:19.738410+00:00"
    assert checked["http_event_receipt_id"] == receipt["publisher_receipt_id"]
    for changes in ({"source_url": "https://api.openligadb.de/getmatchdata/bl1/2026"}, {"response_body_bytes": 7},
                    {"headers_received_at": "2026-12-05T12:51:20.8Z"}, {"status": 429}, {"license": "CC0-1.0"}):
        with pytest.raises(ValueError):
            cal._http_receipt(encoded({**receipt, **changes}), anchor, original, cutoff)
    row = game(matchID=88944, leagueShortcut="ERE", leagueId=6027, group={"groupOrderID": 15},
               team1={"teamName": "Willem II"}, team2={"teamName": "Feyenoord Rotterdam"}, matchDateTimeUTC="2026-12-05T15:30:00Z")
    data = cal._records(encoded([row]), anchor)
    assert data[(cal.club_name("Willem II Tilburg"), cal.club_name("Feyenoord Rotterdam"))][0][1:4] == (("openligadb", 88944), 15, True)
    with pytest.raises(ValueError, match="calendar_competition"):
        cal._records(encoded([{**row, "leagueId": 4937}]), anchor)


@pytest.mark.parametrize(("league", "league_id", "match_id", "home_name", "home_id",
                          "away_name", "away_short", "away_id", "market_home", "market_away",
                          "kickoff", "market_clock", "route"),
                         [("bun", 4937, 83262, "FC Schalke 04", 9, "Borussia Dortmund", "Dortmund", 7,
                           "FC Schalke 04", "BV Borussia 09 Dortmund", "2026-12-06T14:30:00Z", "2026-12-06T22:30:00+08:00",
                           "getmatchdata/bl1/2026"),
                          ("ere", 6027, 89317, "ADO Den Haag", 8979, "Excelsior Rotterdam", "Excelsior", 1769,
                           "ADO Den Haag", "SBV Excelsior", "2026-12-06T15:45:00Z", "2026-12-06T23:45:00+08:00",
                           "getmatchdata/ere/2026")])
def test_full_season_pair_lookup_binds_the_german_and_dutch_official_fixtures(
        league, league_id, match_id, home_name, home_id, away_name, away_short, away_id,
        market_home, market_away, kickoff, market_clock, route):
    competition = calendar_snapshot.OPENLIGADB_SEASONS[league]
    assert competition.league_id == league_id
    original = game(matchID=match_id, leagueId=league_id, leagueSeason=competition.year,
                    leagueShortcut=competition.shortcut, group={"groupOrderID": 15},
                    team1={"teamId": home_id, "teamName": home_name, "shortName": home_name},
                    team2={"teamId": away_id, "teamName": away_name, "shortName": away_short},
                    matchDateTimeUTC=kickoff)
    anchor = cal.Anchor("openligadb", league, "season", "current", "a" * 64, "original.json",
                        "2026-12-05T14:00:00Z")
    records = cal._records(encoded([original]), anchor)
    key = cal.club_name(market_home), cal.club_name(market_away)
    assert len(records[key]) == 1
    row, fixture_key, round_id, unplayed, _ = records[key][0]
    assert (row[0], row[1], fixture_key, round_id, unplayed) == (
        home_name, away_name, ("openligadb", match_id), 15, True)
    fixture = {"registered_fixture": "gamma:" + league + ":fixture", "league": league,
               "home": market_home, "away": market_away, "kickoff_beijing": market_clock}
    receipt = {"http_received_at": "2026-12-05T13:59:00Z",
               "source_url": "https://api.openligadb.de/" + route, "sha256": "b" * 64}
    match = cal._match(fixture, (anchor, receipt, records))
    assert (match["identity"], match["clock"], match["kickoff_utc"], match["fixture_key"]) == (
        "same_home_away", "exact", kickoff.replace("Z", "+00:00"), ("openligadb", match_id))
    unrelated = cal._records(encoded([{**original, "matchID": match_id + 1}]), anchor)
    assert key not in unrelated
    assert cal._match(fixture, (anchor, receipt, unrelated))["identity"] == "unmatched_pair"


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


def direct_round_bundle():
    source_path = "getmatchdata/pl/2026/14"
    content = encoded([game()])
    h = sha256(content).hexdigest()
    clock = "2026-12-05T10:25:00Z"
    origin = cal.Anchor("openligadb", "epl", *cal.OPENLIGADB, f"versions/{h}/{source_path}.json",
                        cal.BASE_PUBLICATIONS[11], round_number=14)
    linked = {"dataset_id": origin.dataset, "version": origin.version, "manifest_sha256": origin.manifest_sha256,
              "sha256": h, "bytes": len(content), "path": origin.path, "batch_id": 11, "receipt_id": "registered",
              "publisher_received_at": "2026-12-02T00:00:00Z", "source_published_at": None,
              "published_at": origin.center_published_at}
    body_receipt = {**linked, "dataset": origin.dataset, "center_published_at": origin.center_published_at,
                    "http_received_at": None}
    fields = {"source_family": "openligadb", "source_path": source_path, "upstream_revision": None,
              "request_started_at": "2026-12-05T10:24:00Z", "publisher_received_at": clock, "sha256": h}
    event_id = "pm861-http-observation-v1:" + sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    event = {**fields, "source_requested_at": fields["request_started_at"], "headers_received_at": clock,
             "receipt_kind": "producer_direct_http_capture", "method": "GET", "sport": "football",
             "season": "2026-27", "league": "epl", "source_url": "https://api.openligadb.de/" + source_path,
             "http_status": 200, "bytes": len(content), "publisher_receipt_id": event_id, "existing_center_member": linked}
    listing = {"dataset_id": cal.DIRECT_DATASET, "version": "delta-20261205-f00d00000001", "manifest_sha256": "e" * 64,
               "batch_id": 200, "published_at": "2026-12-05T10:26:00Z"}
    return origin, body_receipt, cal._records(content, origin), event, listing


@pytest.mark.parametrize("broken", [
    None, "source_host", "http_status", "request_order", "body", "count", "league", "publisher", "missing",
])
def test_subsequent_center_version_binds_source_http_and_body_or_blocks_older_version(monkeypatch, broken):
    a, body, index, event, listing = direct_round_bundle()
    old = (a, {**body, "http_received_at": "2026-12-02T01:00:00Z", "http_event_receipt_id": "previous"}, index)
    catalog = defaultdict(list)
    catalog[a.manifest_sha256].append({"dataset_id": a.dataset, "version": a.version, "batch_id": 11,
                                      "manifest_sha256": a.manifest_sha256, "published_at": a.center_published_at})
    catalog[listing["manifest_sha256"]].append(listing)
    changes = {"source_host": {"source_url": "https://example.com/" + event["source_path"]},
               "http_status": {"http_status": 429}, "request_order": {"headers_received_at": "2026-12-05T11:00:00Z"},
               "body": {"bytes": event["bytes"] + 1}, "league": {"league": "elc"}}
    doc = {"format": "pm861-source-observation-delta-v1", "event_schema": "pm861-direct-http-event-v1",
           "source_family": "openligadb", "publisher": "unknown" if broken == "publisher" else "polymarket861",
           "license": "ODbL-1.0", "attribution": "OpenLigaDB community contributors, https://www.openligadb.de/",
           "license_evidence": {"dataset_id": cal.OPENLIGADB[0], "version": cal.OPENLIGADB[1],
                                "manifest_sha256": cal.OPENLIGADB[2], "batch_id": 11,
                                "member_path": "_provenance/NOTICE.txt", "notice_sha256": cal.NOTICE_SHA},
           "delta_events": 2 if broken == "count" else 1, "events": [{**event, **changes.get(broken, {})}]}
    raw = encoded(doc)
    file = {"path": "observations/openligadb/calendar-20261205T100000Z.json", "sha256": sha256(raw).hexdigest(), "bytes": len(raw)}

    class Center:
        def manifest(self, *pin, as_of):
            assert pin == (cal.DIRECT_DATASET, listing["version"], listing["manifest_sha256"]) and as_of == AS_OF
            return {"files": [] if broken == "missing" else [file]}

        def read(self, manifest, members, as_of):
            return {f["path"]: raw for f in members}

    records = defaultdict(list, {("openligadb", "epl"): [(a, body, index), old]})
    for _ in range(2):
        cal._direct_events(Center(), listing, records, catalog, AS_OF, {"epl"})
    series = records[("openligadb", "epl")]
    result = cal._source_result(FIXTURE, series, cal.instant(AS_OF))
    if broken:
        assert result["state"] == "unchecked" and result["receipt"]["version"] == listing["version"]
    else:
        assert len(series) == 3 and result["state"] == "fresh"
        assert result["receipt"]["http_event_receipt_id"] == event["publisher_receipt_id"]
        assert result["receipt"]["http_evidence_batch_id"] == listing["batch_id"]


def recheck_event(event, **changes):
    event = {**event, **changes}
    keys = ("source_family", "source_path", "upstream_revision", "request_started_at", "publisher_received_at", "sha256")
    identity = json.dumps({k: event[k] for k in keys}, sort_keys=True, separators=(",", ":")).encode()
    event["publisher_receipt_id"] = "pm861-http-observation-v1:" + sha256(identity).hexdigest()
    return event


def recheck_objects():
    a, body, index, event, listing = direct_round_bundle()
    event["response_body_bytes"] = event.pop("bytes")
    event = recheck_event(event, source="openligadb", request_started_at="2026-12-05T18:24:00+08:00",
                          publisher_received_at="2026-12-05T10:25:00.000000Z")
    rights = {"source_license": "ODbL-1.0", "reference_batch_id": 11, "reference_dataset_id": cal.OPENLIGADB[0],
              "reference_manifest_sha256": cal.OPENLIGADB[2], "source_license_notice_path": "_provenance/NOTICE.txt",
              "source_license_notice_sha256": cal.NOTICE_SHA}
    doc = {"license": "ODbL-1.0", "license_basis": rights, "attribution": "OpenLigaDB contributors https://www.openligadb.de/",
           "publisher": "polymarket861", "source_family": "openligadb", "format": "pm861-source-observation-delta-v1",
           "event_schema": "pm861-direct-http-event-v1", "delta_events": 1, "events": [event]}
    old = (a, {**body, "http_received_at": "2026-12-02T01:00:00Z", "http_event_receipt_id": "earlier"}, index)
    records = defaultdict(list, {("openligadb", "epl"): [(a, body, index), old]})
    catalog = defaultdict(list, {a.manifest_sha256: [{"dataset_id": a.dataset, "version": a.version, "batch_id": 11,
                               "manifest_sha256": a.manifest_sha256, "published_at": a.center_published_at}]})
    listing["version"] = "delta-20261205-second-observation-corrected-a123456789ab"
    return doc, listing, records, catalog


class SealedCalendarIndex:
    def __init__(self, path, doc):
        self.raw = encoded(doc)
        self.member = {"path": path, "bytes": len(self.raw), "sha256": sha256(self.raw).hexdigest()}
        self.files = [self.member]
        self.metadata = {}

    def manifest(self, *pin, as_of):
        return {"files": self.files, **self.metadata}

    def read(self, manifest, members, as_of):
        return {m["path"]: self.raw for m in members}


def consume_recheck(center, listing, records, catalog):
    catalog[listing["manifest_sha256"]] = [listing]
    cal._direct_events(center, listing, records, catalog, AS_OF, {"epl"})
    return cal._source_result(FIXTURE, records["openligadb", "epl"], cal.instant(AS_OF))


@pytest.mark.parametrize("bad", [None, "bad_rights_pin", "bad_notice", "bad_license", "bad_source", "bool_size",
                                  "size_alias_conflict", "duplicate_member", "bad_time", "changed_events",
                                  "wrong_predecessor", "wrong_correction_manifest"])
def test_second_observation_corrected_member_provenance_and_immutable_events(monkeypatch, bad):
    doc, listing, records, catalog = recheck_objects()
    rights = doc["license_basis"]
    old_sha = cal.SUPERSEDED_MEMBER_SHA
    source_path = "observations/openligadb/calendar-recheck-20261205T1034Z.json"
    doc["correction"] = {"format": "pm861-observation-index-correction-v1", "source_requests_added": 0,
                         "source_event_fields_changed": False, "accepted_reference_manifest_sha256": cal.OPENLIGADB[2],
                         "supersedes": {"index_sha256": old_sha, "index_source_path": source_path,
                                        "original_manifest_sha256": cal.ORIGINAL_PRODUCER_MANIFEST}}
    if bad == "bad_rights_pin":
        rights["reference_manifest_sha256"] = "77782a4113a8d07c864593a22f6655c55c"
    elif bad == "bad_notice":
        rights["source_license_notice_sha256"] = "0" * 64
    elif bad == "bad_license":
        doc["license"] = "CC0-1.0"
    elif bad == "bad_source":
        doc["events"][0]["source"] = "openfootball"
    elif bad == "size_alias_conflict":
        doc["events"][0]["bytes"] = doc["events"][0]["response_body_bytes"] + 1
    elif bad == "bool_size":
        doc["events"][0]["response_body_bytes"] = True
    elif bad == "changed_events":
        doc["correction"]["source_event_fields_changed"] = True
    elif bad == "wrong_predecessor":
        doc["correction"]["supersedes"]["index_sha256"] = "a" * 64
    center = SealedCalendarIndex(source_path.removesuffix(".json") + "-corrected.json", doc)
    monkeypatch.setattr(cal, "CORRECTED_MEMBER_SHA", center.member["sha256"])
    center.metadata = {"producer_manifests": {"openfootball": cal.ORIGINAL_PRODUCER_MANIFEST,
                                              "openligadb_correction": cal.CORRECTED_PRODUCER_MANIFEST},
                       "index_correction": {"original_index_is_withheld_from_center_publication": True,
                                            "corrected_openligadb_index_sha256": center.member["sha256"],
                                            "original_openligadb_index_sha256": old_sha,
                                            "original_second_observation_manifest_sha256": cal.ORIGINAL_PRODUCER_MANIFEST,
                                            "correction_manifest_sha256": cal.CORRECTED_PRODUCER_MANIFEST}}
    if bad == "wrong_correction_manifest":
        center.metadata["index_correction"]["correction_manifest_sha256"] = "0" * 64
    if bad == "duplicate_member":
        center.files.append(center.member.copy())
    if bad == "bad_time":
        center.member["path"] = center.member["path"].replace("1034Z", "2461Z")
    result = consume_recheck(center, listing, records, catalog)
    if bad:
        assert result["state"] == "unchecked" and "invalid_pinned_calendar" in result["reasons"]
    else:
        assert result["state"] == "fresh" and result["reschedule"] == "unchanged"
        assert result["receipt"]["source_license"] == "ODbL-1.0"
        assert result["receipt"]["http_received_at"] == "2026-12-05T10:25:00+00:00"
        assert result["receipt"]["http_requested_at"] == "2026-12-05T10:24:00+00:00"


def test_republication_with_aliases_does_not_count_a_second_http_observation():
    doc, listing, records, catalog = recheck_objects()
    path = "observations/openligadb/calendar-recheck-20261205T102500Z.json"
    listing["version"] = "delta-20261205-c123456789ab"
    event = doc["events"][0]
    event["bytes"] = event["response_body_bytes"]
    result = consume_recheck(SealedCalendarIndex(path, doc), listing, records, catalog)
    assert result["state"] == "fresh" and len(records["openligadb", "epl"]) == 3
    release = {**listing, "batch_id": 201, "version": "delta-20261205-third-observation-d123456789ab",
               "manifest_sha256": "d" * 64}
    result = consume_recheck(SealedCalendarIndex(path, doc), release, records, catalog)
    assert len(records["openligadb", "epl"]) == 3 and result["receipt"]["http_evidence_batch_id"] == 200
    event["headers_received_at"] = "2026-12-05T10:24:15Z"
    result = consume_recheck(SealedCalendarIndex(path, doc), release, records, catalog)
    assert result["state"] == "unchecked" and "invalid_pinned_calendar" in result["reasons"]


def test_immutable_openfootball_season_body_needs_contemporaneous_verified_current_revision(reader):
    revision = "e0819dc1af0f2e38c95e7c402529725d16316b71"
    season = {"matches": [{"date": "2026-12-05", "time": "12:30Z", "status": "scheduled",
                           "team1": "Chelsea", "team2": "Liverpool", "round": "Matchday 14"}]}
    url = f"https://raw.githubusercontent.com/openfootball/football.json/{revision}/2026-27/en.1.json"
    originals = []
    for tag, minute in (("first", "15"), ("again", "23")):
        stamp = "2026-12-05T10:" + minute + ":00Z"
        a = reader.add(tag, season, stamp, stamp, source="openfootball", event_changes={"url": url})
        catalog = reader.request("list", AS_OF)["entries"]
        listing = [row for row in catalog if row["version"] == tag]
        item, = cal._materialize(reader, listing, [a], AS_OF)
        originals.append(item)
    result = cal._source_result(FIXTURE, originals, cal.instant(AS_OF))
    assert result["identity"] == "same_home_away" and result["clock"] == "exact" and result["unplayed"] is True
    assert (result["state"], result["freshness"], result["reschedule"]) == ("historical", "fresh", "unverified")
    assert "missing_current_revision_evidence" in result["reasons"]
    head_raw = [{"sha": revision}]
    center = SealedCalendarIndex("source-observations/openfootball/head.json", head_raw)
    head = {"repository": "openfootball/football.json", "method": "GET", "http_status": 200,
            "public_query": "https://api.github.com/repos/openfootball/football.json/commits?per_page=1",
            "response_body_received_at": "2026-12-05T10:14:55Z", "request_started_at": "2026-12-05T10:14:50Z",
            "response_body_sha256": center.member["sha256"], "response_body_bytes": len(center.raw), "revision": revision}
    doc = {"version_evidence": head}
    assert cal._head_observation(doc, {"files": []}, center, AS_OF) is None
    for i, (a, receipt, index) in enumerate(originals):
        rev, observed, path, digest = cal._head_observation(doc, {"files": [center.member]}, center, AS_OF)
        originals[i] = (a, {**receipt, "upstream_revision": rev, "upstream_revision_verified_at": observed.isoformat(),
                            "upstream_head_path": path, "upstream_head_sha256": digest}, index)
        head.update(response_body_received_at="2026-12-05T10:22:57Z", request_started_at="2026-12-05T10:22:50Z")
    result = cal._source_result(FIXTURE, originals, cal.instant(AS_OF))
    assert result["state"] == "fresh" and result["reschedule"] == "unchanged"
    result = cal._source_result(FIXTURE, originals, cal.instant("2026-12-05T10:47:58Z"))
    assert result["freshness"] == "fresh" and "current_revision_evidence_expired" in result["reasons"]
    with pytest.raises(ValueError, match="head_observation_mismatch"):
        cal._head_observation({"version_evidence": {**head, "revision": "b" * 40}}, {"files": [center.member]}, center, AS_OF)
