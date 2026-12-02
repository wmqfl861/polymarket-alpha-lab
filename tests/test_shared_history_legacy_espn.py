from datetime import date
from hashlib import sha256
import gzip
import json
import os

import pytest

from tools.historical_replay import shared_history_legacy_espn as espn


RAW = "round13/raw/espn/eng.1_20261022.json"
WRAPPED = "round46/raw/espn_soc_Liga_Portugal_20261110.json"


def scoreboard(item, *, events=True):
    league_id = espn.LEAGUE_IDS[item.league]
    uid = "s:600~l:" + league_id
    kickoff = item.day.isoformat() + "T17:00Z"
    league = {"id": league_id, "slug": item.league, "uid": uid,
              "logos": [{"href": "https://a.espncdn.com/i/teamlogos/soccer/500/700.png"}],
              "season": {"year": 2026, "startDate": "2026-07-01T00:00Z", "endDate": "2027-07-01T00:00Z"},
              "calendarStartDate": "2026-07-01T00:00Z", "calendarEndDate": "2027-07-01T00:00Z",
              "calendar": [{"startDate": kickoff, "endDate": kickoff, "entries": []}]}
    event = {"uid": uid + "~e:1", "id": "1", "date": kickoff, "season": {"year": 2026},
             "competitions": [{"uid": uid + "~e:1~c:2", "id": "2", "date": kickoff}]}
    data = {"leagues": [league], "provider": {}, "events": [event] if events else []}
    if not item.wrapped:
        return data
    return {"data": data, "fetched_at": "2026-11-10T06:27:27+00:00",
            "window": ["2026-11-10T01:10:00Z", "2026-11-10T13:10:00Z"]}


def index_entry(path, reason=espn.ORIGINAL_REASON):
    return {"path": path, "bytes": 500, "index_only": reason, "path_sha256": sha256(path.encode()).hexdigest()}


def test_only_indexed_dated_single_league_espn_files_can_be_opened():
    entries = [
        index_entry(RAW), index_entry(WRAPPED),
        index_entry("round46/raw/espn_soc_all_20261110.json"),
        index_entry("round46/raw/espn_soc_Liga_Portugal_20251110.json"),
        index_entry("round32/raw/espn_eng.1_20261199.json"),
        index_entry("round46/raw/espn_soc_Liga_Portugal_20261022.json"),
        index_entry("round32/raw/espn_nfl_20261105.json"),
        index_entry("round13/raw/espn/../eng.1_20261022.json"),
        index_entry(RAW, reason="registered_or_explicit_holdout_file"),
    ]
    raw = gzip.compress(b"\n".join(json.dumps(row).encode() for row in entries))
    items = [item for item, _ in espn.select(raw)]
    assert items == [espn.Candidate(RAW, "eng.1", date(2026, 10, 22), False),
                     espn.Candidate(WRAPPED, "por.1", date(2026, 11, 10), True)]
    entries[0]["path_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="path differs"):
        espn.select(gzip.compress(json.dumps(entries[0]).encode()))


def test_preserves_wrapped_clock_and_zero_events_and_leaves_raw_clock_unknown():
    item = espn.candidate(RAW)
    board = espn.inspect_scoreboard(item, json.dumps(scoreboard(item)).encode())
    assert (board.dataset, board.received, board.event_count) == (espn.DATASET, None, 1)
    item = espn.candidate(WRAPPED)
    data = scoreboard(item, events=False)
    data["data"]["leagues"][0]["logos"][0]["href"] = "http://a.espncdn.com/i/teamlogos/soccer/500/700.png"
    raw = json.dumps(data).encode()
    board = espn.inspect_scoreboard(item, raw)
    assert (board.dataset, board.received, board.event_count) == (espn.DATASET, data["fetched_at"], 0)
    data["data"]["leagues"][0]["season"].update(year=2025, endDate="2026-07-01T00:00Z")
    with pytest.raises(espn.Excluded, match="season_mismatch"):
        espn.inspect_scoreboard(item, json.dumps(data).encode())


def test_named_round_display_window_is_not_an_observed_future_match():
    item = espn.candidate("round13/raw/espn/eng.fa_20261022.json")
    data = scoreboard(item, events=False)
    league = data["leagues"][0]
    league["season"]["endDate"] = league["calendarEndDate"] = "2027-05-22T04:00Z"
    league["calendar"][0]["entries"].append(
        {"label": "Final", "startDate": "2027-05-16T07:00Z", "endDate": "2027-06-01T06:59Z"}
    )
    board = espn.inspect_scoreboard(item, json.dumps(data).encode())
    assert (board.dataset, board.event_count) == (espn.DATASET, 0)
    assert board.display_windows == [{"round": "Final", "start": "2027-05-16", "end": "2027-06-01",
                                      "season_end": "2027-05-22"}]
    league["calendar"][0]["entries"][0]["endDate"] = "2028-06-01T06:59Z"
    with pytest.raises(espn.Excluded, match="mixed_season"):
        espn.inspect_scoreboard(item, json.dumps(data).encode())


def test_empty_nonholdout_prior_season_thai_responses_are_diagnostics_only():
    item = espn.candidate("round46/raw/espn_soc_Thai_League_1_20261110.json")
    data = scoreboard(item, events=False)
    league = data["data"]["leagues"][0]
    league["calendarStartDate"] = "2025-07-01T00:00Z"
    league["calendarEndDate"] = "2026-07-01T00:00Z"
    league["season"].update(year=2025, startDate=league["calendarStartDate"], endDate=league["calendarEndDate"])
    league["calendar"] = ["2026-01-01T00:00Z"]
    board = espn.inspect_scoreboard(item, json.dumps(data).encode())
    assert (board.dataset, board.season_year, board.event_count) == (espn.DIAGNOSTICS, 2025, 0)
    data["data"]["events"] = scoreboard(item)["data"]["events"]
    with pytest.raises(espn.Excluded, match="season_mismatch"):
        espn.inspect_scoreboard(item, json.dumps(data).encode())


@pytest.mark.parametrize("mutation,reason", [
    (lambda d: d["leagues"].append(d["leagues"][0]), "unknown_league"),
    (lambda d: d["leagues"][0].update(slug="esp.1"), "sport_or_league"),
    (lambda d: d["leagues"][0].update(uid="s:40~l:700"), "sport_or_league"),
    (lambda d: d["leagues"][0].update(uid="s:600~l:740", id="740"), "sport_or_league"),
    (lambda d: d["leagues"][0]["logos"][0].update(href="https://example.org/logo.png"), "official_source"),
    (lambda d: d["leagues"][0]["calendar"][0].update(startDate="2025-09-01T00:00Z"), "mixed_season"),
    (lambda d: d["events"][0].update(uid="s:600~l:800~e:1"), "event_league"),
    (lambda d: d["events"][0].update(date="2026-10-23T17:00Z"), "event_league"),
    (lambda d: d["events"][0]["season"].update(year=2025), "event_league"),
    (lambda d: d["events"][0]["competitions"][0].update(date="2026-10-24T17:00Z"), "competition_league"),
    (lambda d: d.update(other=[]), "mixed_or_unknown_scoreboard"),
    (lambda d: d.update(password="synthetic"), "private_infrastructure"),
])
def test_sport_league_season_event_source_and_privacy_are_checked(mutation, reason):
    item = espn.candidate(RAW)
    data = scoreboard(item)
    mutation(data)
    with pytest.raises(espn.Excluded, match=reason):
        espn.inspect_scoreboard(item, json.dumps(data).encode())


def test_original_refuses_changed_and_symlinked_files_and_directories(tmp_path):
    item = espn.candidate(RAW)
    full = tmp_path / RAW
    full.parent.mkdir(parents=True)
    full.write_bytes(b"{}")
    os.utime(full, (1, 1))
    assert espn.original(tmp_path, item, 2) == b"{}"
    with pytest.raises(espn.Excluded, match="bytes_or_cutoff"):
        espn.original(tmp_path, item, 3)
    real = full.rename(full.with_suffix(".original"))
    full.symlink_to(real)
    with pytest.raises(espn.Excluded, match="linked_original"):
        espn.original(tmp_path, item, 2)
    parent = full.parent
    renamed = parent.rename(parent.with_name("original-espn"))
    parent.symlink_to(renamed, target_is_directory=True)
    with pytest.raises(espn.Excluded, match="linked_original"):
        espn.original(tmp_path, item, 2)


def test_stage_preserves_raw_batches_and_is_idempotent(tmp_path, monkeypatch):
    registered, archive, output = (tmp_path / part for part in ("registered", "archive", "output"))
    paths = [RAW, RAW.replace("round13", "round15"), WRAPPED]
    indexed = []
    for rel in paths:
        item = espn.candidate(rel)
        raw = json.dumps(scoreboard(item, events=not item.wrapped), indent=1).encode()
        origin = archive / rel
        origin.parent.mkdir(parents=True, exist_ok=True)
        origin.write_bytes(raw)
        os.utime(origin, (1, 1))
        indexed.append(dict(index_entry(rel), bytes=len(raw)))
    indexed.append(index_entry("round46/raw/espn_soc_all_20261110.json"))
    index = gzip.compress(b"\n".join(json.dumps(row).encode() for row in indexed))
    index_path = registered / espn.INDEX
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(index)
    monkeypatch.setattr(espn, "INDEX_SHA", sha256(index).hexdigest())
    monkeypatch.setattr(espn, "APPROVED", {})
    result = espn.stage(registered, archive, output)
    assert espn.stage(registered, archive, output) == result
    assert (result["candidates"], result["rejected"], result["source_diagnostics"]) == (3, [], [])
    dataset, = result["datasets"]
    assert (dataset["audience"], dataset["files"], dataset["distinct_blobs"]) == ("alpha", 3, 2)
    members = json.loads((output / dataset["manifest"]).read_bytes())["files"]
    assert len({m["receipt_id"] for m in members}) == 3
    for member in members:
        assert (output / "blobs" / member["sha256"]).read_bytes() == (archive / member["path"]).read_bytes()
        assert member["source_published_at"] is None
        assert (member["publisher_received_at"] is not None) == (member["path"] == WRAPPED)
