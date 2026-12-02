"""Guard the historical-season archive against holdout reads and body/season misbinding."""
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from tools.historical_replay import closed_international_results as international
from tools.historical_replay import closed_season_match_archive as matches


def test_international_archive_stops_before_the_first_excluded_result(tmp_path, monkeypatch):
    header = (international.HEADER + '\r\n').encode()
    rows = [b'2023-01-01,A,B,1,0,Friendly,C,D,TRUE\r\n', b'2024-03-20,B,A,0,0,Friendly,C,D,FALSE\r\n']
    eligible = header + b''.join(rows)
    monkeypatch.setattr(international, 'ELIGIBLE_SOURCE_PREFIX_SHA256', sha256(eligible).hexdigest())

    class BoundedSource(BytesIO):
        def readline(self, *args):
            assert self.tell() < len(eligible)
            return super().readline(*args)

        def read(self, size):
            assert self.tell() + size <= len(eligible) + 10
            return super().read(size)

    seed = SimpleNamespace(open=lambda mode: BoundedSource(eligible + b'2024-03-21,\xff'))
    meta = tmp_path / 'meta.json'
    meta.write_text(json.dumps({'source_sha256': {'results.csv': international.BODY_SHA256},
                                'source_urls': [international.SOURCE_URL]}))
    root = tmp_path / 'package'
    result = international.archive(seed, meta, root)
    assert (result['matches'], result['years_with_data'], result['last_date']) == (2, 2, '2024-03-20')
    pinned = json.loads((root / result['publication']['manifest']).read_bytes())
    for year, row in zip((2023, 2024), rows):
        member, = [m for m in pinned['files'] if m['path'] == f'results/{year}.csv']
        assert (root / 'blobs' / member['sha256']).read_bytes() == header + row
    monkeypatch.setattr(international, 'ELIGIBLE_SOURCE_PREFIX_SHA256', '0' * 64)
    with pytest.raises(ValueError, match='eligible bytes differ'):
        international.archive(seed, meta, tmp_path / 'invalid')
    assert not (tmp_path / 'invalid/catalogs').exists()


def test_match_archive_keeps_only_validated_fields_of_a_restricted_source_body(tmp_path, monkeypatch):
    at = datetime(2025, 7, 1, tzinfo=UTC)
    f = SimpleNamespace(fixture_id='11', league='por', season='2024/2025', kickoff=datetime(2024, 9, 3, tzinfo=UTC),
                        home_id='3', away_id='8', home_name='A', away_name='B', score=(1, 2), phase='regular',
                        source_sha256='a' * 64)
    url = matches.fotmob.match_url(f.fixture_id)
    body = b'{"restricted_field":true}'
    body_hash = sha256(body).hexdigest()
    message = json.dumps({'body_sha256': body_hash, 'byte_length': len(body), 'received_utc': at.isoformat(),
                          'url': url}).encode()
    receipt_hash = sha256(message).hexdigest()

    def query(sql, args):
        assert "kind='football_retrospective_reception'" in sql and '=ANY(%s)' in sql and args == ([url],)
        return [(receipt_hash, message, at)]

    monkeypatch.setattr(matches, 'registered_fixtures', lambda _: {f.fixture_id: f})
    monkeypatch.setattr(matches.inventory, 'get_blob', lambda conn, digest: {body_hash: body}[digest])
    monkeypatch.setattr(matches.inventory, 'content_risk', lambda path, _: 'restricted_metadata' if path == 'match.json' else None)
    detail = SimpleNamespace(home_xg=0.9, away_xg=1.5, home_starters=None, away_starters=None)
    monkeypatch.setattr(matches.fotmob, 'parse_history_detail', lambda fixture, raw, *, observed_at: detail)
    r = matches.archive(SimpleNamespace(execute=query), tmp_path)
    assert r['dispositions'] == {'sports_fields_only': 1}
    manifest = json.loads((tmp_path / r['publication']['manifest']).read_bytes())
    idx = next(m for m in manifest['files'] if m['path'] == 'index/por/2024-2025.json')
    game, = json.loads((tmp_path / 'blobs' / idx['sha256']).read_bytes())['matches']
    assert (game['body_sha256'], game['receipt_sha256'], game['home_xg'], game['away_xg']) == (body_hash, receipt_hash, 0.9, 1.5)
    assert all(m['sha256'] != body_hash for m in manifest['files']) and not (tmp_path / 'blobs' / body_hash).exists()
