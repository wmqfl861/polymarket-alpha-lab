import argparse
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.historical_replay import football_development_sources as development
from tools.historical_replay import basketball_official as basketball
from tools.historical_replay import basketball as basketball_command
from tools.historical_replay import registered_strategy_inputs as frozen


@pytest.mark.parametrize("cohort", ("epl", "seven", "development"))
def test_center_reads_only_the_registered_git_input(cohort):
    body = frozen.load(cohort, None)
    published = json.loads((frozen.RESEARCH / "full-review-20261201" / f"{cohort}-tables.json").read_bytes())
    assert (frozen.INPUTS[cohort], frozen.SOURCE_SHA256[cohort]) == (published["source"], published["source_sha256"])
    path = "docs/paper-sim/research/" + frozen.INPUTS[cohort]
    member = {"path": path, "sha256": sha256(body).hexdigest(), "bytes": len(body)}

    class Center:
        def manifest(self, dataset, version, digest):
            assert (dataset, version, digest) == (frozen.DATASET, "fixture", "a" * 64)
            return {"files": [{"path": "unrelated", "sha256": "f" * 64}, member]}

        def read(self, manifest, selected):
            assert selected == [member]
            return {path: self.response}

    reader = Center()
    reader.response = body
    pin = ("fixture", "a" * 64)
    assert frozen.load(cohort, pin, reader=reader) == body
    reader.response = body[:-1]
    with pytest.raises(ValueError, match="published reference"):
        frozen.load(cohort, pin, reader=reader)
    member["sha256"] = "b" * 64
    with pytest.raises(ValueError, match="manifest lacks"):
        frozen.load(cohort, pin, reader=reader)


def test_cli_defaults_to_the_registered_center_and_preserves_origin():
    parser = argparse.ArgumentParser()
    frozen.add_source(parser)
    assert parser.parse_args([]).center_publication == frozen.PUBLICATION
    assert parser.parse_args(["--origin"]).center_publication is None
    assert parser.parse_args(["--center-publication", "v", "a" * 64]).center_publication == ["v", "a" * 64]


@pytest.mark.parametrize("flags", ([], ["--origin"]))
def test_basketball_four_explicit_paths_keep_the_local_export(monkeypatch, flags):
    paths = ["runtime", "college", "november", "output"]
    observed = []
    monkeypatch.setattr(basketball_command, "full_replay", lambda *args: observed.append(args))
    basketball_command.main([*flags, *paths])
    assert observed == [tuple(map(Path, paths))]


def test_basketball_one_path_uses_center_and_explicit_center_rejects_four_paths(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(basketball, "replay", lambda publication: seen.append(publication) or {})
    basketball_command.main([str(tmp_path / "output.json")])
    assert seen == [basketball.PUBLICATION]
    with pytest.raises(SystemExit) as error:
        basketball_command.main(["--center-publication", "v", "a" * 64, "a", "b", "c", "d"])
    assert error.value.code == 2


def test_basketball_selects_only_official_pre_holdout_seasons(tmp_path):
    names = [f"{code}{year}.json" for code in basketball.LEAGUES for year in basketball.SEASONS]
    bodies = {name: name.encode() for name in names}
    expected = {name: {"bytes": len(raw), "sha256": sha256(raw).hexdigest()} for name, raw in bodies.items()}
    manifest = json.dumps({"files": expected}).encode()
    (tmp_path / "source_manifest.json").write_bytes(manifest)
    checksum = sha256(manifest).hexdigest()
    members = [{"path": "europe-basketball/" + name, **ref} for name, ref in expected.items()]

    class Center:
        def manifest(self, dataset, version, digest):
            assert (dataset, version, digest) == (basketball.DATASET, *basketball.PUBLICATION)
            return {"files": [*members, {"path": "europe-basketball/E2025.json", "bytes": 1, "sha256": "f" * 64}]}

        def read(self, manifest, selected):
            assert selected == members
            return {item["path"]: bodies[item["path"].split("/")[-1]] for item in selected}

    assert [name for name, _, _ in basketball.season_bodies(reader=Center(), archive=tmp_path,
                                                            manifest_sha256=checksum)] == names
    members[0]["bytes"] += 1
    with pytest.raises(ValueError, match="lacks the registered"):
        list(basketball.season_bodies(reader=Center(), archive=tmp_path, manifest_sha256=checksum))


def test_official_basketball_rejects_a_wrong_season_inside_an_approved_file():
    root = "https://api-live.euroleague.net/v2/competitions"
    receipt = {"source": root + "/E/seasons/E2024/games"}
    program = SimpleNamespace(EURO_API=root)
    wrong_season = {"season": {"code": "E2025", "year": 2025}}
    with pytest.raises(ValueError, match="another competition or season"):
        list(basketball.official_games(program, "E2024.json", json.dumps({"total": 1, "data": [wrong_season]}), receipt))
    with pytest.raises(ValueError, match="Incomplete official"):
        list(basketball.official_games(program, "E2024.json", json.dumps({"total": 1, "data": []}), receipt))


def test_development_odds_from_center_still_require_the_original_acquisition(monkeypatch):
    body = b"Div,Date,HomeTeam,AwayTeam\n"
    receipt = {"url": "https://football-data.co.uk/mmz4281/2425/P1.csv", "received_at": "2026-11-30T09:28:28+00:00",
               "body_sha256": sha256(body).hexdigest(), "byte_length": len(body), "status": 200}
    content = json.dumps(receipt).encode()
    entry = {"url": receipt["url"], "received_at": receipt["received_at"], "bytes": len(body),
             "sha256": receipt["body_sha256"], "receipt_sha256": sha256(content).hexdigest()}

    def read_receipt(_conn, key):
        assert key == entry["receipt_sha256"]
        return {"content": content}

    monkeypatch.setattr(development.snapshots, "read_snapshot", read_receipt)
    received, _ = development.read_original(None, entry, central_body=body)
    assert received == body
    with pytest.raises(ValueError, match="length mismatch"):
        development.read_original(None, entry, central_body=body[:-1])
    with pytest.raises(ValueError, match="receipt does not match"):
        development.read_original(None, dict(entry, received_at="2026-11-30T09:28:29+00:00"), central_body=body)


def test_development_center_reads_both_acquisitions_without_a_database(monkeypatch):
    received = "2026-11-30T09:28:28+00:00"
    bodies, publications = {}, {}

    def add(publication, path, identity, raw):
        digest = sha256(raw).hexdigest()
        entry = {"path": path, "receipt_id": identity, "bytes": len(raw), "sha256": digest,
                 "publisher_received_at": received}
        publications.setdefault(publication, []).append(entry)
        bodies[path] = raw
        return entry

    def register(url, raw):
        sha = sha256(raw).hexdigest()
        receipt = json.dumps({"url": url, "received_at": received, "body_sha256": sha, "byte_length": len(raw)}).encode()
        return {"url": url, "received_at": received, "sha256": sha, "receipt_sha256": sha256(receipt).hexdigest(),
                "bytes": len(raw)}, receipt

    odds = b"one frozen CSV"
    calendar = b"one official calendar"
    csv_ref, csv_receipt = register("https://football-data.co.uk/mmz4281/2425/P1.csv", odds)
    cal_ref, cal_receipt = register("https://www.fotmob.com/api/data/leagues", calendar)
    csv_key, cal_key = csv_ref["receipt_sha256"], cal_ref["receipt_sha256"]
    market = development.epl_scores
    add((market.CENTER_DATASET, market.CENTER_VERSION, market.CENTER_MANIFEST), "P1.csv", "research/" + csv_key, odds)
    add(development.ODDS_RECEIPTS, f"{development.RECEIPT}/{csv_key}.bin", "research/snapshot/" + csv_key, csv_receipt)
    add(development.CALENDAR_PUBLICATION, f"http-receipt/{cal_key}.json", "research/receipt/" + cal_key, cal_receipt)
    actual = add(development.CALENDAR_PUBLICATION, f"http-body/{cal_key}.bin", "research/response/" + cal_key, calendar)

    class Center:
        def manifest(self, *publication):
            return {"files": publications[publication]}

        def read(self, manifest, selected):
            return {row["path"]: bodies[row["path"]] for row in selected}

    monkeypatch.setattr(development.snapshots, "read_snapshot", lambda *_: pytest.fail("Unexpected origin database read"))
    result = development.center_originals(Center(), {"csv-P1": csv_ref}, {"calendar": cal_ref})
    assert result["csv-P1"][0] == odds and result["calendar"][0] == calendar
    actual["publisher_received_at"] = "2026-12-01T00:00:00+00:00"
    with pytest.raises(ValueError, match="registered development source"):
        development.center_originals(Center(), {"csv-P1": csv_ref}, {"calendar": cal_ref})
