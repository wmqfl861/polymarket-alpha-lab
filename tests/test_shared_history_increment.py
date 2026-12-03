from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import sys
from contextlib import nullcontext

import pytest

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


@pytest.mark.parametrize("late_source", ["study_cumulative", "runtime_cumulative", None])
def test_normal_increment_reconciles_previous_publication_before_exposing_a_catalog(tmp_path, monkeypatch, late_source):
    from tools.shared_history import bulk_publish

    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    counts = {"rows": 2, "bytes": 25, "inventory_sha256": "a" * 64}
    previous = {"through_inclusive_utc": start.isoformat(),
                **{source: {"upper": counts.copy()} for source in ("study_cumulative", "runtime_cumulative")}}

    class Reader:
        def request(self, op):
            assert op == "list"
            return {"entries": [{"dataset_id": inc.COVERAGE, "version": "prior", "batch_id": 41,
                                 "manifest_sha256": "b" * 64}]}

        def manifest(self, dataset, version, digest):
            assert (dataset, version, digest) == (inc.COVERAGE, "prior", "b" * 64)
            return {"files": [{"path": "summary.json"}]}

        def read(self, manifest, members):
            return {"summary.json": inc.json_bytes(previous)}

    class Source:
        def transaction(self):
            return nullcontext()

        def close(self):
            pass

        def execute(self, query):
            assert query == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

    monkeypatch.setattr(inc, "HistoryReader", Reader)
    monkeypatch.setattr(inc, "connect_managed", lambda root: Source())
    monkeypatch.setattr(inc, "connect_sports_paper_peer", lambda **kw: Source())

    def totals(conn, after, through, operating=False):
        source = "runtime_cumulative" if operating else "study_cumulative"
        count = counts.copy()
        if source == late_source:
            count.update(rows=3, bytes=35)
        return {"lower": count, "upper": count.copy()}

    monkeypatch.setattr(inc, "snapshot_totals", totals)
    monkeypatch.setattr(inc, "stage_study", lambda *_: ([], [], []))
    monkeypatch.setattr(inc, "stage_books", lambda *_: ([], []))
    monkeypatch.setattr(sys, "argv", ["increment", "--after", start.isoformat(), "--through",
                                     end.isoformat(), "--output", str(tmp_path)])
    if late_source:
        with pytest.raises(ValueError, match=late_source + " predecessor boundary differs"):
            inc.main()
        assert not (tmp_path / "catalogs").exists()
    else:
        inc.main()
        catalog, = (tmp_path / "catalogs").iterdir()
        rows = json.loads(catalog.read_bytes())["datasets"]
        (prior, siblings) = bulk_publish.check_increment(catalog, rows, Reader())
        assert prior["batch_id"] == 41 and siblings == {}
        previous["study_cumulative"]["upper"]["inventory_sha256"] = "e" * 64
        with pytest.raises(ValueError, match="inventory_sha256"):
            bulk_publish.check_increment(catalog, rows, Reader())
        with pytest.raises(ValueError, match="complete coverage"):
            bulk_publish.check_increment(catalog, [{"dataset_id": "alpha-research-espn-increments"}], Reader())
