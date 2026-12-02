"""Extract the registered pre-holdout CSV prefixes from the European basketball v3 ZIP."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile
import zlib


LEAGUES = {"Germany BBL", "Spain ACB", "France Pro A", "France Pro B", "EuroLeague", "EuroCup", "Italy Serie A"}
RELATED_TABLES = ("closing_odds", "odds_history", "odds_open_close", "player_box_scores", "team_box_scores")
FIRST_PROTECTED_DATE = date(2025, 7, 1)
LOCAL_HEADER = struct.Struct("<4s5H3I2H")


class _DeflatedBytes:
    """Buffer compressed input only. A call to one() emits at most one plaintext byte."""

    def __init__(self, source, info):
        self.source = source
        self.info = info
        self.remaining = info.compress_size
        self.decoder = zlib.decompressobj(-zlib.MAX_WBITS)
        self.pending = b""
        self.emitted = 0

    def one(self):
        while not self.decoder.eof:
            if not self.pending and self.remaining:
                self.pending = self.source.read(min(64, self.remaining))
                if not self.pending:
                    raise ValueError("truncated ZIP member")
                self.remaining -= len(self.pending)
            plain = self.decoder.decompress(self.pending, 1)
            self.pending = self.decoder.unconsumed_tail
            if plain:
                self.emitted += 1
                return plain
            if not self.decoder.eof and not self.pending and not self.remaining:
                raise ValueError("truncated DEFLATE stream")
        return b""


@contextmanager
def _open_member(path, member):
    # ZipExtFile.read(1) inflates extra plaintext. Use the ZIP directory solely
    # to locate the compressed bytes and validate the local header before use.
    with path.open("rb") as source, ZipFile(source) as archive:
        info = archive.getinfo(member)
        source.seek(info.header_offset)
        header = source.read(LOCAL_HEADER.size)
        if len(header) != LOCAL_HEADER.size:
            raise ValueError("truncated local ZIP header")
        magic, _, flags, method, _, _, _, _, _, name_length, extra_length = LOCAL_HEADER.unpack(header)
        if (magic != b"PK\x03\x04" or flags != info.flag_bits or flags & 0x41
                or method != ZIP_DEFLATED or info.compress_type != method):
            raise ValueError("expected an unencrypted DEFLATE member with matching ZIP headers")
        if source.read(name_length) != member.encode("ascii"):
            raise ValueError("local ZIP member name differs from the directory")
        source.seek(extra_length, 1)
        yield _DeflatedBytes(source, info)


def _field(stream):
    """Read one CSV field, retaining its original quoting and terminator."""
    char = stream.one()
    raw, value = bytearray(), bytearray()
    if char == b'"':
        raw.extend(char)
        while True:
            char = stream.one()
            if not char:
                raise ValueError("unterminated quoted CSV field")
            raw.extend(char)
            if char == b'"':
                char = stream.one()
                if char != b'"':
                    break
                raw.extend(char)
            value.extend(char)
    else:
        while char not in (b",", b"\r", b"\n", b""):
            if char == b'"':
                raise ValueError("unexpected quote in an unquoted CSV field")
            raw.extend(char)
            char = stream.one()
        value = raw.copy()
    if char not in (b",", b"\r", b"\n", b""):
        raise ValueError("unexpected data after closing CSV quote")
    raw.extend(char)
    if char == b"\r":
        if stream.one() != b"\n":
            raise ValueError("unsupported bare CR record terminator")
        raw.extend(b"\n")
    return value.decode("utf-8"), bytes(raw), char


def _leading_field(stream, *, allow_eof=False):
    value, raw, delimiter = _field(stream)
    if not raw and allow_eof:
        return None
    if delimiter != b",":
        raise ValueError("expected a comma after a CSV classification field")
    return value, raw


def _record(stream):
    fields, raw = [], bytearray()
    while True:
        value, original, delimiter = _field(stream)
        fields.append(value)
        raw.extend(original)
        if delimiter != b",":
            return fields, bytes(raw)


def _game_id(value):
    if not value.isascii() or not value.isdecimal():
        raise ValueError("invalid numeric game ID")
    return int(value)


def _check_boundary(stream, prefix_bytes, stop):
    boundary_bytes = stop["bytes_emitted_from_boundary_record"] if stop else 0
    if stream.emitted != prefix_bytes + boundary_bytes:
        raise ValueError("decoded plaintext exceeds the classified CSV prefix")


def run(path):
    """Read games through the first unproved league, season or date."""
    groups, details = defaultdict(list), defaultdict(list)
    count = 0
    previous_id = -1
    stop = None
    with _open_member(path, "games.csv") as stream:
        columns, header = _record(stream)
        if (columns[:5] != ["game_id", "competition", "season", "round", "date"]
                or columns[8:10] != ["home_score", "away_score"]):
            raise ValueError("unexpected games CSV header")
        checksum = sha256(header)
        size = len(header)
        while game := _leading_field(stream, allow_eof=True):
            game_text, game_bytes = game
            game_id = _game_id(game_text)
            league, league_bytes = _leading_field(stream)
            season, season_bytes = _leading_field(stream)
            prefix = game_bytes + league_bytes + season_bytes
            match = re.fullmatch(r"([12][0-9]{3})-([0-9]{2})", season)
            if (league not in LEAGUES or not match or int(match[2]) != (int(match[1]) + 1) % 100
                    or int(match[1]) >= FIRST_PROTECTED_DATE.year):
                stop = {"source_csv_data_row_1_based": count + 1, "game_id": game_text,
                        "competition": league, "season": season, "fields_decoded": columns[:3],
                        "bytes_emitted_from_boundary_record": len(prefix)}
                break
            _, round_bytes = _leading_field(stream)
            day, date_bytes = _leading_field(stream)
            prefix += round_bytes + date_bytes
            when = date.fromisoformat(day)
            year = int(match[1])
            if day != when.isoformat() or when.year not in (year, year + 1) or when >= FIRST_PROTECTED_DATE:
                stop = {"source_csv_data_row_1_based": count + 1, "game_id": game_text,
                        "competition": league, "season": season, "date": day, "fields_decoded": columns[:5],
                        "reason": "ambiguous or protected date", "bytes_emitted_from_boundary_record": len(prefix)}
                break
            if game_id <= previous_id:
                raise ValueError("games must have unique, increasing numeric IDs for reconstruction")
            tail, body = _record(stream)
            if len(tail) + 5 != len(columns) or not all(re.fullmatch(r"[0-9]+", v) for v in tail[3:5]):
                raise ValueError("invalid approved games CSV record")
            raw = prefix + body
            previous_id = game_id
            count += 1
            groups[league, season].append(raw)
            details[league, season].append({"source_row": count, "date": day, "game_id": game_text})
            checksum.update(raw)
            size += len(raw)
        _check_boundary(stream, size, stop)
        return {"header": header, "groups": groups, "details": details, "game_count": count,
                "source_prefix_sha256": checksum.hexdigest(), "source_prefix_bytes": size, "stop": stop,
                "unfiltered_games_member_bytes": stream.info.file_size,
                "unfiltered_games_member_crc32": format(stream.info.CRC, "08x"), "plain_bytes_emitted": stream.emitted}


def meta(games):
    return {key: value for key, value in games.items() if key not in ("header", "groups", "details")}


def read_related_prefix(path, table, approved_ids, keep_rows=False):
    """Admit a price or box-score row only after its leading ID joins to an admitted game."""
    if table not in RELATED_TABLES:
        raise ValueError("unregistered secondary table")
    groups = defaultdict(list)
    count = 0
    previous_id = -1
    stop = None
    with _open_member(path, table + ".csv") as stream:
        columns, header = _record(stream)
        if len(columns) < 2 or columns[0] != "game_id":
            raise ValueError("the first source field must classify the game")
        checksum = sha256(header)
        size = len(header)
        while game := _leading_field(stream, allow_eof=True):
            game_text, prefix = game
            game_id = _game_id(game_text)
            if game_id not in approved_ids:
                stop = {"source_csv_data_row_1_based": count + 1, "game_id": game_id,
                        "fields_decoded": ["game_id"], "bytes_emitted_from_boundary_record": len(prefix)}
                break
            if game_id < previous_id:
                raise ValueError("secondary rows must have nondecreasing game IDs for reconstruction")
            tail, body = _record(stream)
            if len(tail) + 1 != len(columns):
                raise ValueError("invalid approved secondary CSV record")
            raw = prefix + body
            if keep_rows:
                groups[approved_ids[game_id]].append(raw)
            previous_id = game_id
            checksum.update(raw)
            size += len(raw)
            count += 1
        _check_boundary(stream, size, stop)
    return header, groups, {"rows": count, "source_prefix_bytes": size,
                            "source_prefix_sha256": checksum.hexdigest(), "stop": stop}


def _write_groups(destination, header, groups):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary) / "shards"
        stage.mkdir()
        for (league, season), rows in groups.items():
            name = f"{league.lower().replace(' ', '-')}-{season}.csv"
            with (stage / name).open("xb") as output:
                output.write(header)
                output.writelines(rows)
        destination.mkdir()  # Reserve this new name before exposing the complete set.
        try:
            stage.replace(destination)
        except OSError:
            destination.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--compare-games", type=Path, help="compare the game prefix with an independent v3 ZIP")
    parser.add_argument("--table", choices=("games", *RELATED_TABLES), default="games")
    parser.add_argument("--write", type=Path, help="new directory for the admitted league/season CSVs")
    args = parser.parse_args()
    games = run(args.archive)
    if args.compare_games:
        other = run(args.compare_games)
        if any(games[key] != other[key] for key in ("header", "groups", "details", "stop")):
            raise ValueError("the two archives disagree on the admitted games prefix or boundary")
    if args.table == "games":
        header, groups, report = games["header"], games["groups"], meta(games)
    else:
        ids = {int(row["game_id"]): group for group, rows in games["details"].items() for row in rows}
        header, groups, report = read_related_prefix(args.archive, args.table, ids, keep_rows=args.write is not None)
    if args.write:
        _write_groups(args.write, header, groups)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
