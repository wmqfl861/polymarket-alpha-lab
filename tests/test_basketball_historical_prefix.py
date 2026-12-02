from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest

from tools.historical_replay import basketball_prefix as prefix
from tools.historical_replay import reconstruct_center_prefix as rebuild


HEADER = b"game_id,competition,season,round,date,start_time_utc,home_team,away_team,home_score,away_score\r\n"
OLD = (b'"1",France Pro B,"2024-25","Final, ""A""\r\nround",2025-05-11,12:00,'
       b'"A, ""club""","B\nClub",78,69\r\n')
HELD = b'"2",France Pro B,"2025-26",'
POISON = b'\xff\xff,"unreadable outcome\n'
PRICE_HEADER = b"game_id,bookmaker,price\r\n"
PRICE = b'"1","Bet, ""B""\r\nDesk",1.75\r\n'
REPO = Path(__file__).resolve().parents[1]


def archive(tmp_path, games, prices=None, *, compression=ZIP_DEFLATED):
    path = tmp_path / "v3.zip"
    with ZipFile(path, "w", compression=compression) as source:
        source.writestr("games.csv", games)
        if prices is not None:
            source.writestr("closing_odds.csv", prices)
    return path


def watch_plaintext(monkeypatch, expected):
    """Observe zlib output independently of what the CSV reader reports consuming."""
    decoder = prefix.zlib.decompressobj
    emitted = bytearray()

    class Watched:
        def __init__(self, *args):
            self.wrapped = decoder(*args)

        def __getattr__(self, name):
            return getattr(self.wrapped, name)

        def decompress(self, data, max_length=0):
            assert max_length == 1
            plain = self.wrapped.decompress(data, max_length)
            emitted.extend(plain)
            assert len(emitted) <= len(expected), "inflated protected plaintext"
            return plain

    monkeypatch.setattr(prefix.zlib, "decompressobj", Watched)
    return emitted


@pytest.mark.parametrize(("first", "boundary", "fields"), [
    (True, HELD, 3),
    (False, HELD, 3),
    (False, b'2,"New, League",2024-25,', 3),
    (False, b'2,France Pro B,2024-29,', 3),
    (False, b'2,France Pro B,2024-25,"Final, A",2025-07-01,', 5),
    (False, b'2,France Pro B,2020-21,Final,2024-04-30,', 5),
])
def test_no_plaintext_after_first_unproved_field(tmp_path, monkeypatch, first, boundary, fields):
    eligible = HEADER if first else HEADER + OLD
    path = archive(tmp_path, eligible + boundary + POISON)
    emitted = watch_plaintext(monkeypatch, eligible + boundary)
    result = prefix.run(path)
    assert emitted == eligible + boundary
    assert (result["game_count"], result["source_prefix_bytes"]) == (int(not first), len(eligible))
    assert result["source_prefix_sha256"] == sha256(eligible).hexdigest()
    assert result["stop"]["fields_decoded"] == ["game_id", "competition", "season", "round", "date"][:fields]
    assert result["stop"]["bytes_emitted_from_boundary_record"] == len(boundary)
    assert dict(result["groups"]) == ({} if first else {("France Pro B", "2024-25"): [OLD]})


@pytest.mark.parametrize("first", [True, False])
def test_prices_stop_at_first_unapproved_id(tmp_path, monkeypatch, first):
    eligible = PRICE_HEADER if first else PRICE_HEADER + PRICE
    boundary = b'"2",'
    path = archive(tmp_path, HEADER + OLD + HELD + POISON, eligible + boundary + POISON)
    games = prefix.run(path)
    ids = {int(row["game_id"]): group for group, rows in games["details"].items() for row in rows}
    emitted = watch_plaintext(monkeypatch, eligible + boundary)
    header, groups, report = prefix.read_related_prefix(path, "closing_odds", ids, keep_rows=True)
    assert emitted == eligible + boundary and header == PRICE_HEADER
    assert dict(groups) == ({} if first else {("France Pro B", "2024-25"): [PRICE]})
    assert report == {"rows": int(not first), "source_prefix_bytes": len(eligible),
                      "source_prefix_sha256": sha256(eligible).hexdigest(),
                      "stop": {"source_csv_data_row_1_based": 1 if first else 2, "game_id": 2,
                               "fields_decoded": ["game_id"], "bytes_emitted_from_boundary_record": len(boundary)}}


def test_end_of_file_preserves_missing_final_newline(tmp_path):
    body = HEADER + OLD.removesuffix(b"\r\n")
    result = prefix.run(archive(tmp_path, body))
    assert result["stop"] is None and result["plain_bytes_emitted"] == len(body)
    assert result["source_prefix_sha256"] == sha256(body).hexdigest()


def test_bare_cr_inside_quotes_is_preserved(tmp_path, monkeypatch):
    old = OLD.replace(b"B\nClub", b"B\rClub")
    eligible = HEADER + old
    path = archive(tmp_path, eligible + HELD + POISON)
    emitted = watch_plaintext(monkeypatch, eligible + HELD)
    result = prefix.run(path)
    assert emitted == eligible + HELD
    assert result["groups"]["France Pro B", "2024-25"] == [old]


@pytest.mark.parametrize("eligible", [HEADER, HEADER + OLD])
def test_bare_cr_terminator_stops_at_its_line_ending(tmp_path, monkeypatch, eligible):
    malformed = eligible.removesuffix(b"\n")
    path = archive(tmp_path, malformed + HELD + POISON)
    # Inspect only one byte to distinguish CRLF from a bare CR.
    emitted = watch_plaintext(monkeypatch, malformed + HELD[:1])
    with pytest.raises(ValueError, match="bare CR"):
        prefix.run(path)
    assert emitted == malformed + HELD[:1]


def test_optimized_cli_keeps_zip_csv_and_id_checks(tmp_path):
    path = archive(tmp_path, HEADER + OLD + HELD + POISON)
    command = [sys.executable, "-O", "-m", prefix.__name__, str(path)]
    output = tmp_path / "shards"
    valid = subprocess.run([*command, "--write", str(output)], cwd=REPO, capture_output=True, check=True)
    assert json.loads(valid.stdout)["source_prefix_sha256"] == sha256(HEADER + OLD).hexdigest()
    assert (output / "france-pro-b-2024-25.csv").read_bytes() == HEADER + OLD

    for games, method, message in (
        (HEADER + OLD, ZIP_STORED, "DEFLATE member"),
        (HEADER.replace(b"season,", b"division,"), ZIP_DEFLATED, "games CSV header"),
        (HEADER + b"1,France Pro B\n" + POISON, ZIP_DEFLATED, "expected a comma"),
        (HEADER + OLD + OLD, ZIP_DEFLATED, "unique, increasing"),
        (HEADER + OLD.replace(b",78,69", b",78,oops"), ZIP_DEFLATED, "invalid approved games"),
    ):
        archive(tmp_path, games, compression=method)
        dest = tmp_path / "failed"
        bad = subprocess.run([*command, "--write", str(dest)], cwd=REPO, capture_output=True)
        assert bad.returncode and message in bad.stderr.decode()
        assert not bad.stdout and not dest.exists()


def registration(tmp_path):
    # The same game spans consecutive parts. Its quoted, multiline prices must stay in source order.
    second_quote = b'1,B,2.00\n'
    other_league = b'2,C,1.90\n'
    latest = b'12,D,2.20'
    shards = [
        ("a2", "France Pro B", 2, 2, [second_quote, latest]),
        ("b", "EuroCup", 1, 1, [other_league]),
        ("a1", "France Pro B", 1, 2, [PRICE]),
    ]
    members = []
    for path, league, part, parts, rows in shards:
        body = PRICE_HEADER + b"".join(rows)
        digest = sha256(body).hexdigest()
        (tmp_path / digest).write_bytes(body)
        members.append({"path": path, "league": league, "season": "2024-25", "part": part, "parts": parts,
                        "table": "closing_odds", "rows": len(rows), "sha256": digest, "bytes": len(body),
                        "receipt_id": "test-" + path})
    eligible = PRICE_HEADER + PRICE + second_quote + other_league + latest
    register = {"members": members, "tables": {
        "closing_odds.csv": {"source_prefix_sha256": sha256(eligible).hexdigest(),
                             "source_prefix_bytes_including_header": len(eligible), "rows": 4},
        "team_box_scores.csv": {"rows": 0, "stop": {"game_id": 13}},
    }}
    raw = json.dumps(register).encode()
    pin = sha256(raw).hexdigest()
    (tmp_path / pin).write_bytes(raw)
    return {"evidence": register, "_manifest_registry_sha": pin}, eligible


def test_reconstruction_stably_merges_parts_and_verifies_the_registered_bytes(tmp_path):
    spec, eligible = registration(tmp_path)
    report = rebuild.verify(spec, tmp_path)
    assert report["closing_odds.csv"] == {"eligible_rows": 4, "stored_body_files": 3,
                                          "verified_source_prefix_bytes": len(eligible),
                                          "verified_source_prefix_sha256": sha256(eligible).hexdigest()}
    assert report["team_box_scores.csv"] == {"eligible_rows": 0, "first_unproved_id": 13, "stored_body_files": 0}
    member = spec["evidence"]["members"][0]
    path = tmp_path / member["sha256"]
    path.write_bytes(path.read_bytes().replace(b"2.00", b"2.01"))
    with pytest.raises(ValueError, match="registered length or SHA-256"):
        rebuild.verify(spec, tmp_path)


def test_reconstruction_rejects_a_reordered_or_missing_part(tmp_path):
    spec, _ = registration(tmp_path)
    register = spec["evidence"]
    def read(entries):
        return {item["path"]: (tmp_path / item["sha256"]).read_bytes() for item in entries}

    register["members"][0]["part"] = 1
    with pytest.raises(ValueError, match="shard part"):
        rebuild._reconstruct(register, read)
    register["members"][0]["part"] = 2
    register["tables"]["closing_odds.csv"]["source_prefix_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="source prefix"):
        rebuild._reconstruct(register, read)
