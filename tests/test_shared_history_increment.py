from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

from tools.historical_replay import shared_history_increment as inc


def test_new_receipts_bind_one_earlier_body_as_distinct_observations(tmp_path, monkeypatch):
    after = datetime(2026, 12, 1, 23, 40, tzinfo=UTC)
    through = after + timedelta(hours=2)
    payload = b'[{ "asks": [] }]'
    body = sha256(payload).hexdigest()
    url = 'https://clob.polymarket.com/books'
    original = ('euro_soccer_public_body_v1', body, len(payload), after, url)
    blobs = {body: payload}
    refs, current = [], []
    for i in range(2):
        stamp = after + timedelta(seconds=i + 1)
        encoded = inc.json_bytes({'body_sha256': body, 'request': {'url': url}, 'received_at': stamp.isoformat()})
        h = sha256(encoded).hexdigest()
        refs.append(inc.Receipt(h, 'euro_soccer_public_receipt_v1', url, body))
        current.append(('euro_soccer_public_receipt_v1', h, len(encoded), stamp, url))
        blobs[h] = encoded

    class MetadataOnly:
        def execute(self, query, values):
            if 'fetched_at>%s' in query:
                assert values == (after, through)
                return current
            assert 'AND fetched_at<=%s' in query and values == ([body], through)
            return [original]

    reads = []

    def open_snapshot(_conn, digest):
        reads.append(digest)
        return blobs[digest]

    monkeypatch.setattr(inc, 'receipt_metadata', lambda *_: (refs, set()))
    monkeypatch.setattr(inc, 'get_blob', open_snapshot)
    outputs, index, bindings = inc.stage_study(MetadataOnly(), tmp_path, 'window', after, through)
    manifest = json.loads((tmp_path / outputs[0]['manifest']).read_bytes())
    assert len(index) == 2
    assert len(bindings) == 2 and all(b['body_before_or_at_lower_bound'] for b in bindings)
    assert {m['receipt_id'] for m in manifest['files']} == {
        'research/' + part + '/' + r.digest for r in refs for part in ('response', 'receipt')}
    assert [m['sha256'] for m in manifest['files'] if m['path'].startswith('http-body/')] == [body, body]
    assert reads.count(body) == 1


def test_prior_holdout_provenance_prevents_opening_a_new_response_with_the_same_hash(tmp_path, monkeypatch):
    now = datetime(2026, 12, 2, tzinfo=UTC)
    old, new, body = ('a' * 64, 'b' * 64, 'c' * 64)
    current_url = 'https://site.api.espn.com/apis/site/v2/sports/soccer'
    source_kind = 'euro_soccer_public_receipt_v1'
    refs = [inc.Receipt(old, source_kind, 'https://api-live.euroleague.net/v1/seasons/E2025/games', body),
            inc.Receipt(new, source_kind, current_url, body)]

    class MetadataOnly:
        def execute(self, query, _values):
            assert 'fetched_at>%s' in query
            return [(source_kind, new, 10, now, current_url),
                    ('euro_soccer_public_body_v1', body, 20, now, current_url)]

    def forbidden_open(*args):
        raise AssertionError('result or receipt bytes opened before holdout exclusion')

    monkeypatch.setattr(inc, 'receipt_metadata', lambda *_: (refs, set()))
    monkeypatch.setattr(inc, 'get_blob', forbidden_open)
    outputs, index, bindings = inc.stage_study(MetadataOnly(), tmp_path, 'window', now - timedelta(hours=1), now)
    assert outputs == [] and bindings == []
    assert len(index) == 2
    assert {row['index_only'] for row in index} == {'registered_holdout_or_unseparated_season'}
