import gzip
from hashlib import sha256
import json
import os

from tools.historical_replay import shared_history_fotmob_cache as cache


def test_calendar_section_parent_competition_and_season_gate_all_detail_access(tmp_path, monkeypatch):
    approved = tmp_path / "approved"
    (approved / "blobs").mkdir(parents=True)
    (approved / "catalogs").mkdir()
    (approved / "manifests").mkdir()
    season = "2023/2024"
    clock = "2023-09-03T15:00:00Z"
    home, away = {"id": "11", "name": "Home"}, {"id": "22", "name": "Away"}
    numbers = ("100", "101", "102", "103", "104", "105")
    games = [{"id": key, "status": {"utcTime": clock}, "home": home, "away": away} for key in numbers]
    league = dict(details={"id": 47, "name": "Premier League", "selectedSeason": season},
                  fixtures={"allMatches": games})
    def body(value):
        raw = json.dumps(value).encode()
        return sha256(raw).hexdigest(), raw

    calendar_digest, payload = body(league)
    (approved / "blobs" / calendar_digest).write_bytes(payload)
    member = dict(path="tools/fotmob_cache/fixtures/leagues_47_2023.json", sha256=calendar_digest, bytes=len(payload))
    manifest_pin, manifest = body({"files": [member]})
    (approved / "manifests/fixture.json").write_bytes(manifest)
    dataset = "alpha-legacy-football"
    catalog_pin, catalog = body({"datasets": [{"dataset_id": dataset, "manifest_sha256": manifest_pin,
                                              "manifest": "manifests/fixture.json"}]})
    (approved / "catalogs/legacy-20261201T234000Z-r3.json").write_bytes(catalog)
    monkeypatch.setattr(cache, "CALENDARS", {dataset: manifest_pin})
    monkeypatch.setattr(cache, "CATALOG", catalog_pin)
    roster, _ = cache.fixture_bindings(approved)
    assert len(roster) == 6
    assert ("fotmob_backfill/cache", "100") not in roster

    def identity(mid):
        return {"general": {"matchId": mid, "leagueId": 47, "parentLeagueId": "47",
                            "seasonName": "2023/24", "matchTimeUTCDate": clock, "homeTeam": home, "awayTeam": away},
                "content": {"matchFacts": {"matchId": mid}}}

    local = {}
    for key in numbers:
        d = identity(key)
        if key == "101":
            d["general"]["leagueId"] = 55
        if key == "102":
            d["general"]["seasonName"] = "2025/26"
        if key == "103":
            d["content"]["matchFacts"]["matchId"] = "555"
        if key == "104":
            d["general"]["matchTimeUTCDate"] = "2025-09-03T15:00:00Z"
        if key == "105":
            d["general"]["homeTeam"] = {"id": 22}
        local[key] = d
    for mid, reason in (("100",None),("101","body_league_id_conflict"),("102","body_season_unverified_or_conflicting"),
                        ("103","body_match_id_conflict"),("104","body_calendar_kickoff_conflict"),
                        ("105","body_team_id_conflict")):
        assert cache.cache_identity(local[mid], mid, roster["tools/fotmob_cache", mid]) == reason
    local["100"]["general"]["leagueName"] = "Serie A"
    assert cache.cache_identity(local["100"], "100", roster["tools/fotmob_cache", "100"]) == "body_league_name_conflict"
    child = identity("100")
    child["general"].update(leagueId=900012, leagueName="English Premier League")
    relation = {"id": 900012, "parentLeagueId": 47, "link": "/leagues/47/overview/premier-league",
                "leagueName": "English Premier League"}
    child["content"]["matchFacts"]["infoBox"] = {"Tournament": relation}
    assert cache.cache_identity(child, "100", roster["tools/fotmob_cache", "100"]) is None
    relation["id"] = 900013
    assert cache.cache_identity(child, "100", roster["tools/fotmob_cache", "100"]) == "body_league_id_conflict"
    relation["link"] = "/leagues/48/overview/championship"
    assert cache.cache_identity(child, "100", roster["tools/fotmob_cache", "100"]) == "body_league_link_conflict"

    # The unknown filename has no corresponding file in the test tree.
    paths = ["tools/fotmob_cache/md/100.json", "fotmob_backfill/cache/md/200.json"]
    frozen = []
    for path in paths:
        frozen.append(dict(path=path, path_sha256=sha256(path.encode()).hexdigest(), bytes=1, index_only=cache.REASON))
    index = tmp_path / "origin.jsonl.gz"
    index.write_bytes(gzip.compress(b"\n".join(json.dumps(x).encode() for x in frozen), mtime=0))
    monkeypatch.setattr(cache, "INDEX", sha256(index.read_bytes()).hexdigest())
    assert [eligible for _, _, _, eligible in cache.selected_rows(index, roster)] == [True, False]


def test_cache_retains_inspected_bytes_and_stops_before_cutoff_mismatch_or_symlink(tmp_path):
    rel = "tools/fotmob_cache/md/100.json"
    current = tmp_path / rel
    current.parent.mkdir(parents=True)
    original = b'{"id":"100"}'
    current.write_bytes(original)
    row = {"path": rel, "bytes": len(original)}
    when = int(cache.CUTOFF.timestamp())
    os.utime(current, (when, when))
    assert cache.cache_file(tmp_path, row) == (original, None)
    os.utime(current, (when + 1, when + 1))
    assert cache.cache_file(tmp_path, row) == (None, "source_size_or_cutoff_differs")
    real = current.with_name("other")
    current.rename(real)
    current.symlink_to(real)
    assert cache.cache_file(tmp_path, row) == (None, "unavailable_regular_source")
