from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from contextlib import nullcontext
import json

import pytest

from polymarket_alpha_lab.papersim import fotmob
from polymarket_alpha_lab.papersim.football_scan import clubs, pitchapi, prediction_report
from polymarket_alpha_lab.papersim.football_scan.calendar_access import CalendarAccess
from tests.test_approved_domestic_model import AT, KICK, schedule
from tests.test_sports_football_scan_refusal import MemoryEvents


def fixture_and_cache(monkeypatch):
    prior, _ = schedule(2025)
    original, _ = schedule(2026)
    competition = clubs.COMPETITIONS["bun"]
    monkeypatch.setattr(clubs, "COMPETITIONS", {"bun": competition})
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", ())
    official = str(2026000 + 100)
    target = original["calendar"][official]
    current = {
        "provider": "pitchapi", "provider_league_id": "l_4WFCIZ", "source": "https://api.pitchapi.dev/v1/leagues/l_4WFCIZ/matches",
        "calendar": {"m_" + key: {**v, "home_id": "t_" + v["home_id"], "away_id": "t_" + v["away_id"]}
                     for key, v in original["calendar"].items()},
        "calendar_at": clubs.utc_iso(AT - timedelta(minutes=2)), "calendar_sha256": "a" * 64,
        "calendar_receipt_sha256": "b" * 64,
    }
    clubs._remap_cached_results(original, current)
    fixture = dict(league="bun", sport="football", state="scheduled", home=target["home"], away=target["away"],
                   home_alias="", away_alias="", kickoff=KICK.isoformat())
    touched = next(mid for mid, row in current["calendar"].items() if row["state"] == "finished"
                   and target["home"] in (row["home"], row["away"]))
    source = {
        "provider": "pitchapi", "match_id": touched, "result": list(current["results"][touched]),
        "match_sha256": "1" * 64, "match_receipt_sha256": "2" * 64, "shots_sha256": "3" * 64,
        "shots_receipt_sha256": "4" * 64, "match_received_at": clubs.utc_iso(AT - timedelta(seconds=8)),
        "shots_received_at": clubs.utc_iso(AT - timedelta(seconds=3)),
    }
    source["result"][0] += .4
    states = MemoryEvents()
    access = CalendarAccess(states)
    access.record_refusal("bun", 2026, AT - timedelta(minutes=5), fotmob.FotMobSourceRefusal("http_refused", 401))
    cache = {"version": 1, "seasons": {"bun:2026": current, "bun:2025": prior}}
    return fixture, cache, official, touched, source, CalendarAccess(states, preview=True)


def run(fixture, cache, access):
    _, updated = clubs.refresh_models([fixture], lambda: AT, cache, calendar_access=access)
    return updated["seasons"]["bun:2026"]


@pytest.mark.parametrize("recorded,recovered", [(False, False), (False, True), (True, True)])
def test_forward_scan_clears_cached_pause_only_with_matched_owner_evidence(monkeypatch, recorded, recovered):
    fixture, cache, _, _, _, access = fixture_and_cache(monkeypatch)
    access.preview = False
    pause_id = "7" * 64
    cache["pitchapi_state"] = {"status": "paused", "http_status": 401, "category": "pitchapi_http_refused",
                              "since_utc": clubs.utc_iso(AT - timedelta(minutes=5))}
    if recorded:
        cache["pitchapi_state"]["pause_sha256"] = pause_id
    recovery = {"pause_sha256": pause_id, "recovered_utc": clubs.utc_iso(AT - timedelta(minutes=1))}
    monkeypatch.setattr(pitchapi.PitchAPIClient, "source_status",
                        lambda _: {"status": "active", "last_recovery": recovery if recovered else None})
    monkeypatch.setattr(clubs._PitchAPIRequests, "fetch", lambda *_: pytest.fail("unexpected source request"))
    monkeypatch.setattr(clubs, "HISTORY_REQUEST_LIMIT", 0)
    archive = type("Managed", (), {"_papersim_managed_root": object()})()
    sources, updated = clubs.refresh_models([fixture], lambda: AT, cache, calendar_access=access,
                                            pitchapi_connection=archive)
    assert updated["pitchapi_state"]["status"] == ("active" if recovered else "paused")
    assert sources["pitchapi"]["status"] == updated["pitchapi_state"]["status"]
    assert access.status()["status"] == "paused" and access.status()["http_status"] == 401


def test_provider_calendar_reuses_registered_xg_and_numeric_identity_without_changing_the_formal_model(monkeypatch):
    fixture, cache, official, _, _, access = fixture_and_cache(monkeypatch)
    prior, _ = schedule(2025)
    original, _ = schedule(2026)
    expected = clubs._fixture_model({**fixture, "fixture_id": official}, original["calendar"][official],
                                    (2026, clubs.COMPETITIONS["bun"]), original, prior, AT)
    run(fixture, cache, access)
    assert fixture["fixture_id"] == official and fixture["provider_fixture_id"] == "m_" + official
    assert fixture["model"]["sha256"] == expected["sha256"]
    assert fixture["model"]["lambdas"] == expected["lambdas"]
    assert prediction_report.football_predictions(fixture, as_of=AT)["basis"] == "attached_team_model"
    assert "pitchapi_research_model" not in fixture


def test_new_shot_xg_isolated_from_formal_models_and_cache_on_scan_and_restart(monkeypatch):
    fixture, cache, _, mid, source, access = fixture_and_cache(monkeypatch)
    current = cache["seasons"]["bun:2026"]
    del current["results"][mid]
    current["pitchapi_results"][mid] = source
    for _ in range(2):
        returned = run(fixture, cache, access)
        assert mid not in returned["results"] and returned["pitchapi_results"][mid] == source
        assert "model" not in fixture
        assert fixture["reason_code"] == "team_model_registered_xg_missing"
        shadow = fixture["pitchapi_research_model"]
        assert shadow["research_only"] and shadow["report_only"]
        assert shadow["valid_until"] > shadow["observed_at"] >= shadow["latest_xg_received_at"]
        assert shadow["xg_source_counts"]["registered_history"] >= 306 and shadow["xg_source_counts"]["pitchapi_shots"] == 1
        assert shadow["sha256"] == clubs.document_digest({k: v for k, v in shadow.items() if k != "sha256"})
        assert shadow["xg_provenance_sha256"] == clubs.document_digest({mid: source})
        assert set(shadow["probabilities"]) == {"home", "draw", "away", "over_2_5", "under_2_5"}
        assert all(len(values) == 10 for values in shadow["variant_probabilities"].values())
        assert shadow["probabilities"]["over_2_5"] + shadow["probabilities"]["under_2_5"] == pytest.approx(1)
        cache["seasons"]["bun:2026"] = returned


@pytest.mark.parametrize("failure", ["wrong_primary", "future_receipt", "missing_digest", "wrong_match", "unknown_lane"])
def test_cross_provider_unknown_inputs_never_yield_a_decision_or_a_research_probability(monkeypatch, failure):
    fixture, cache, _, mid, source, access = fixture_and_cache(monkeypatch)
    current = cache["seasons"]["bun:2026"]
    if failure == "wrong_primary":
        fixture.update(home_alias=fixture["home"], home="Entirely different club")
    elif failure == "unknown_lane":
        del current["xg_lanes_version"]
    else:
        del current["results"][mid]
        if failure == "future_receipt":
            source["shots_received_at"] = clubs.utc_iso(AT + timedelta(minutes=1))
        elif failure == "missing_digest":
            del source["match_receipt_sha256"]
        elif failure == "wrong_match":
            source["match_id"] = "m_another"
        current["pitchapi_results"][mid] = source
    run(fixture, cache, access)
    assert "model" not in fixture and "pitchapi_research_model" not in fixture
    assert fixture["reason_code"] in {"independent_fixture_unmatched", "team_model_history_incomplete"}


def test_remapping_rejects_ambiguous_source_matches_and_score_changes(monkeypatch):
    _, cache, _, mid, _, _ = fixture_and_cache(monkeypatch)
    source = cache["seasons"]["bun:2026"]
    duplicate = deepcopy(source)
    duplicate["calendar"]["m_duplicate"] = duplicate["calendar"][mid]
    assert mid in source["results"]
    target = deepcopy(source)
    clubs._remap_cached_results(duplicate, target)
    assert mid not in target["results"] and mid not in target["fotmob_match_ids"]
    target["calendar"][mid]["score"] = [5, 5]
    clubs._remap_cached_results(source, target)
    assert mid not in target["results"]


@pytest.mark.parametrize("league,listed,provider,provider_id,fotmob_id", [
    ("bun", "BV Borussia 09 Dortmund", "Borussia Dortmund", "t_386iz1", "9789"),
    ("sea", "SS Lazio", "Lazio", "t_0KBH0z", "8543"),
    ("ere", "SBV Excelsior", "Excelsior", "t_0YKcf0", "10218"),
])
def test_cached_results_remap_across_verified_pitchapi_team_aliases(
    league, listed, provider, provider_id, fotmob_id,
):
    kickoff = KICK.isoformat()
    previous = {
        "provider": "fotmob",
        "calendar": {
            "7001": {
                "kickoff": kickoff, "home": listed, "away": "Other Club",
                "home_id": fotmob_id, "away_id": "88", "state": "finished", "score": [2, 1],
            },
        },
        "results": {"7001": [2.1, 0.7, 2, 1]},
    }
    fetched = {
        "provider": "pitchapi", "competition_code": league,
        "calendar": {
            "m_7001": {
                "kickoff": kickoff, "home": provider, "away": "Other Club",
                "home_id": provider_id, "away_id": "t_88", "state": "finished", "score": [2, 1],
            },
        },
    }

    clubs._remap_cached_results(previous, fetched)

    assert fetched["results"]["m_7001"] == previous["results"]["7001"]
    assert fetched["fotmob_match_ids"]["m_7001"] == "7001"
    assert fetched["fotmob_team_ids"][provider_id] == fotmob_id
    assert fetched["fotmob_team_ids"]["t_88"] == "88"

    wrong_id = deepcopy(fetched)
    wrong_id["calendar"]["m_7001"]["home_id"] = "t_unverified"
    clubs._remap_cached_results(previous, wrong_id)
    assert wrong_id["results"] == {}
    assert wrong_id["fotmob_team_ids"] == {}


@pytest.mark.parametrize(("league", "listed", "provider", "vendor_id", "official"), [
    ("bun", "BV Borussia 09 Dortmund", "Borussia Dortmund", "t_386iz1", "9789"),
    ("sea", "SS Lazio", "Lazio", "t_0KBH0z", "8543"),
    ("ere", "SBV Excelsior", "Excelsior", "t_0YKcf0", "10218"),
])
def test_provider_name_crosswalk_requires_same_kickoff_opponent_and_two_independent_ids(league, listed, provider, vendor_id, official):
    f = dict(league=league, home=listed, away="Opponent", kickoff=KICK.isoformat())
    row = dict(home=provider, away="Opponent", home_id=vendor_id, away_id="t_other1", kickoff=KICK.isoformat())
    calendar = {"m_match1": row}
    block = {"fotmob_match_ids": {"m_match1": "123456"}, "fotmob_team_ids": {vendor_id: official, "t_other1": "7654"}}
    assert clubs._match_fixture(f, calendar, pitchapi_block=block) == ("m_match1", row)
    for wrong in ({"kickoff": AT.isoformat()}, {"away": "Other opponent"}, {"home": "Wrong", "home_alias": provider},
                  {"league": "another"}, {"home": "Opponent", "away": listed}):
        assert clubs._match_fixture({**f, **wrong}, calendar, pitchapi_block=block) is None
    for mapping in ({vendor_id: "1", "t_other1": "7654"}, {vendor_id: official}):
        assert clubs._match_fixture(f, calendar, pitchapi_block={**block, "fotmob_team_ids": mapping}) is None
    assert clubs._match_fixture(f, calendar, pitchapi_block={**block, "fotmob_match_ids": {}}) is None


@pytest.mark.parametrize("league,listed,provider,vendor_id", [
    ("bun", "BV Borussia 09 Dortmund", "Borussia Dortmund", "t_386iz1"),
    ("sea", "SS Lazio", "Lazio", "t_0KBH0z"),
    ("ere", "SBV Excelsior", "Excelsior", "t_0YKcf0"),
])
def test_pitchapi_calendar_crosswalk_matches_without_fotmob_identifiers(league, listed, provider, vendor_id):
    fixture = dict(league=league, home=listed, away="Opponent", kickoff=KICK.isoformat())
    row = dict(home=provider, away="Opponent", home_id=vendor_id, away_id="t_other1",
               kickoff=KICK.isoformat())
    calendar = {"m_match1": row}
    block = {"provider": "pitchapi"}

    assert clubs._match_fixture(fixture, calendar, pitchapi_block=block) == ("m_match1", row)
    assert clubs._match_fixture({**fixture, "kickoff": AT.isoformat()}, calendar,
                                pitchapi_block=block) is None
    assert clubs._match_fixture({**fixture, "away": "Other opponent"}, calendar,
                                pitchapi_block=block) is None
    assert clubs._match_fixture({**fixture, "league": "another"}, calendar,
                                pitchapi_block=block) is None
    assert clubs._match_fixture(fixture, {"m_other": {**row, "home_id": "t_wrong"}},
                                pitchapi_block=block) is None


@pytest.mark.parametrize("case", ["matched_gaps", "ready", "no_listings", "unmatched", "already_started"])
def test_pitchapi_only_requests_current_team_gaps_and_needed_full_prior(monkeypatch, case):
    fixture, cache, official, target, sample, access = fixture_and_cache(monkeypatch)
    current = cache["seasons"]["bun:2026"]
    original = cache["seasons"]["bun:2025"]
    prior = dict(current, calendar={"p"+mid: dict(row, home_id="t_"+row["home_id"], away_id="t_"+row["away_id"])
                                    for mid, row in original["calendar"].items()})
    prior["calendar_at"] = clubs.utc_iso(AT - timedelta(days=1))
    clubs._remap_cached_results(original, prior)
    cache["seasons"]["bun:2025"] = prior
    fixture_teams = {fixture["home"], fixture["away"]}
    unneeded = next(mid for mid, row in current["calendar"].items() if row["state"] == "finished"
                    and not fixture_teams.intersection((row["home"], row["away"])))
    del current["results"][unneeded]
    full_prior_match = next(iter(prior["results"]))
    missing = {}
    if case != "ready":
        missing[target] = current["results"].pop(target)
        missing[full_prior_match] = prior["results"].pop(full_prior_match)
    called = []
    def capture(code, mid, match, block, fetch, *, read_archived):
        called.append(mid)
        return missing[mid], dict(sample, match_id=mid)
    monkeypatch.setattr(clubs, "_pitchapi_result", capture)
    if case == "unmatched":
        fixture["home"] = "Different club"
    elif case == "already_started":
        fixture["kickoff"] = current["calendar"]["m_"+official]["kickoff"] = clubs.utc_iso(AT - timedelta(seconds=1))
    elif case == "no_listings":
        current["calendar_at"] = prior["calendar_at"] = clubs.utc_iso(AT - timedelta(days=8))
        monkeypatch.setattr(clubs._PitchAPIRequests, "fetch", lambda *_: pytest.fail("unneeded calendar GET"))
    clubs.refresh_models([] if case == "no_listings" else [fixture], lambda: AT, cache,
                         calendar_access=CalendarAccess(access.events))
    assert sorted(called) == (sorted([target, full_prior_match]) if case == "matched_gaps" else [])
    if case == "ready":
        assert fixture.get("model")


@pytest.mark.parametrize("case", ["reuse", "receipt_before_cutoff", "future_shots_needed", "body_corrupt", "refusal"])
def test_managed_archive_rechecks_receipt_and_body_before_reuse(case):
    url = pitchapi.match_url("m_ab0011")
    body = b'{"data":{"status":"finished"}}'
    digest = sha256(body).hexdigest()
    when = AT - timedelta(seconds=8)
    request = {"method": "GET", "url": url}
    receipt = {
        "schema_version": 1, "namespace": pitchapi.SNAPSHOT_NAMESPACE, "request": request,
        "request_key": pitchapi.SNAPSHOT_NAMESPACE + "/requests/" + sha256(pitchapi._canonical_bytes(request)).hexdigest(),
        "http_status": 429 if case == "refusal" else 200, "body_sha256": digest,
        "requested_at": (when - timedelta(seconds=1)).isoformat(), "received_at": when.isoformat(),
    }
    encoded = pitchapi._canonical_bytes(receipt)

    class FakeConnection:
        _papersim_managed_root = object()
        transaction = staticmethod(nullcontext)

        def execute(self, sql, parameters):
            self.row = None
            if parameters[0] == pitchapi.SNAPSHOT_RECOVERY_KIND:
                assert parameters[1] == pitchapi.SNAPSHOT_NAMESPACE + "/recoveries/" + sha256(encoded).hexdigest()
            elif "fetched_at <=" in sql:
                kind, cutoff, selected_url = parameters
                assert kind == pitchapi.SNAPSHOT_RECEIPT_KIND and selected_url == url
                if when <= cutoff:
                    self.row = sha256(encoded).hexdigest(), encoded, when
            else:
                assert parameters == (digest, pitchapi.SNAPSHOT_RAW_KIND)
                self.row = (body + b" " if case == "body_corrupt" else body,)
            return self

        def fetchone(self):
            return self.row

    clock = when - timedelta(minutes=10) if case == "receipt_before_cutoff" else AT
    lower = when if case == "future_shots_needed" else None
    client = pitchapi.PitchAPIClient(FakeConnection(), clock=lambda: clock)
    if case in ("refusal", "body_corrupt"):
        with pytest.raises(pitchapi.PitchAPIError) as observed:
            client.read_archived(url)
        assert observed.value.code == ("pitchapi_http_refused" if case == "refusal" else "pitchapi_archive_invalid")
    else:
        saved = client.read_archived(url, after=lower)
        if case == "reuse":
            assert saved.body_sha256 == digest and saved.receipt_sha256 == sha256(encoded).hexdigest()
            assert saved.received_at == when and saved.payload["data"]["status"] == "finished"
        else:
            assert saved is None


@pytest.mark.parametrize(("body", "expected", "paused"), [
    (b"\xef\xbb\xbf   <!DOCTYPE HTML><html>blocked</html>", "pitchapi_html_refused", True),
    (b"<html><body>Access denied</body></html>", "pitchapi_html_refused", True),
    (b"ordinary invalid JSON", "pitchapi_json_invalid", False),
    (b"", "pitchapi_response_size_invalid", False),
])
def test_provider_pause_commits_on_html_and_a_new_client_stops_before_a_different_url(monkeypatch, body, expected, paused):
    stored, calls = [], []
    class Connection:
        _papersim_managed_root = object()
        transaction = staticmethod(nullcontext)
        def execute(self, sql, _):
            self.row = next(((r.content, r.content_sha256, None, None) for r in reversed(stored)
                             if r.kind == pitchapi.SNAPSHOT_RECEIPT_KIND and json.loads(r.content).get("source_pause")), None)
            return self
        def fetchone(self):
            return self.row
    def register(_, reg):
        stored.append(reg)
        return {"content_sha256": reg.content_sha256}
    def receive(url, _):
        calls.append(url)
        return 200, url, body
    monkeypatch.setattr(pitchapi.snapshots, "register_snapshot", register)
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "pk_live_unit_test_only")
    for url in (pitchapi.league_catalog_url(), pitchapi.match_url("m_ab0011")):
        with pytest.raises(pitchapi.PitchAPIError, match=expected):
            pitchapi.PitchAPIClient(Connection(), clock=lambda: AT, transport=receive).fetch_json(url)
    assert len(calls) == (1 if paused else 2)
