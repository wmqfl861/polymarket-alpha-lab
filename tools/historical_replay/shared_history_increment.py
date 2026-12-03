"""Stage Alpha's sealed study and operating originals in the interval (after, through]."""
import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path

from tools.historical_replay.shared_history_reader import HistoryReader
from tools.shared_history.increment_chain import COVERAGE, check_lower, published_predecessor
from tools.historical_replay.shared_history_alpha_inventory import (
    DIGEST, FOOTBALL_DATA, HISTORY_KINDS, HTTP_KINDS, PRIVATE, PUBLIC_BODY, REPO, STUDY,
    Package, connect_managed, connect_sports_paper_peer, disclosure_risk, euro_basketball_delivery,
    get_blob, historical_holdout, json_bytes, persist, reserved_csv, reserved_path, site_class,
)


@dataclass(frozen=True)
class Snapshot:
    kind: str
    digest: str
    size: int
    fetched: datetime
    source: str


@dataclass(frozen=True)
class Receipt:
    digest: str
    kind: str
    url: str
    body: str


def allowed_pairs(receipts, interval, reserved_bodies):
    """Check all envelope metadata before any linked result bytes can be opened."""
    categories = {}
    withheld_urls = set()
    for ref in receipts:
        category = site_class(ref.url)
        categories[ref.digest] = category
        if historical_holdout(ref.kind, ref.url) or (
            category == 'basketball-official'
            and not euro_basketball_delivery({'path': ref.digest + '.json'}, {ref.digest: ref.url})
        ):
            withheld_urls.add(ref.url)
    held = reserved_bodies | {ref.body for ref in receipts if ref.url in withheld_urls}
    result = []
    for ref in receipts:
        if ref.digest not in interval and ref.body not in interval:
            continue
        category = categories[ref.digest]
        reason = None
        if ref.url in withheld_urls or ref.body in held or ref.digest in held:
            reason = 'registered_holdout_or_unseparated_season'
        elif category not in {'polymarket', 'espn', 'fotmob', 'basketball-official', 'football-data'}:
            reason = 'origin_only_or_restricted_request'
        result.append((ref, category, reason))
    return result, held


def receipt_metadata(conn, through):
    # This scan reads small receipt envelopes. The MATERIALIZED filter keeps original bodies
    # and research documents out of JSON decoding, including fixed holdout originals.
    query = """
        WITH envelopes AS MATERIALIZED (
            SELECT kind,content_sha256,content FROM papersim.snapshots
            WHERE kind=ANY(%s) AND fetched_at<=%s
        ), docs AS MATERIALIZED (
            SELECT kind,content_sha256,convert_from(content,'UTF8')::jsonb AS d FROM envelopes
        )
        SELECT content_sha256,kind,COALESCE(d->>'url',d#>>'{request,url}',''),
               COALESCE(d->>'body_sha256',d->>'sha256') FROM docs
    """
    categories = sorted(set(HTTP_KINDS) | set(HISTORY_KINDS))
    receipts, reserved = [], set()
    for h, kind, url, body in conn.execute(query, (categories, through)):
        if kind in HTTP_KINDS:
            if not isinstance(body, str) or not DIGEST.fullmatch(body):
                raise ValueError('invalid archived HTTP receipt body reference')
            receipts.append(Receipt(h, kind, url, body))
        match = FOOTBALL_DATA.fullmatch(url)
        if match and reserved_csv(match[1]):
            reserved.add(body)
            reserved.add(h)
    return receipts, reserved


def direct_destination(snap):
    k = snap.kind
    if k == 'euro_soccer_study_document_v1':
        if '/news-model-iteration/' in snap.source:
            return None, 'news_text_or_inference_retained_at_origin'
        return ('derived', 'json'), None
    if k.startswith(('epl_score_replay_csv', 'opt15_closing_csv', 'epl_historical_scores_')):
        return ('football-data' if 'csv' in k else 'derived', 'bin'), None
    if k.startswith('shared_openfootball_'):
        return ('openfootball-receipt', 'bin'), None
    if k == 'd1_public_capture_response' and site_class(snap.source) == 'polymarket':
        return ('polymarket', 'bin'), None
    if k.startswith(('soccer-cup-', 'papersim_')):
        return ('derived', 'bin'), None
    if k in PUBLIC_BODY:
        return None, 'raw_body_without_approved_receipt'
    return None, 'unclassified_or_operational_snapshot'


def interval_totals(rows):
    return {'rows': len(rows), 'bytes': sum(row['bytes'] for row in rows)}


def snapshot_totals(conn, after, through, *, operating=False):
    if operating:
        table, clock, length = 'football_notify.paper_book_response', 'first_received_at', 'octet_length(raw_body)'
    else:
        table, clock, length = 'papersim.snapshots', 'fetched_at', 'byte_length'
    digest = 'response_sha256' if operating else 'content_sha256'
    query = f"""SELECT COUNT(*) AS n, COALESCE(SUM({length}),0) AS size,
        encode(sha256(convert_to(coalesce(string_agg({digest} || ':' || {length}::text,
            chr(10) ORDER BY {digest} COLLATE "C"),''),'UTF8')),'hex') AS inventory
        FROM {table} WHERE {clock}<=%s"""
    counts = {}
    for name, time in [('lower', after), ('upper', through)]:
        row = conn.execute(query, (time,)).fetchone()
        n, size, inventory = (row['n'], row['size'], row['inventory']) if operating else row
        counts[name] = {'rows': int(n), 'bytes': int(size), 'inventory_sha256': inventory}
    return counts


def stage_study(conn, root, version, after, through):
    cols = 'kind,content_sha256,byte_length,fetched_at,source'
    rows = conn.execute(f'SELECT {cols} FROM papersim.snapshots WHERE fetched_at>%s AND fetched_at<=%s',
                        (after, through))
    current = {}
    for row in rows:
        snap = Snapshot(*row)
        current[snap.digest] = snap
    if not current:
        return [], [], []
    receipts, reserved = receipt_metadata(conn, through)
    pairs, held = allowed_pairs(receipts, current, reserved)
    needed = {h for r, _, reason in pairs if not reason for h in (r.body, r.digest)} - current.keys()
    metadata = dict(current)
    if needed:
        for row in conn.execute(f'SELECT {cols} FROM papersim.snapshots WHERE content_sha256=ANY(%s) AND fetched_at<=%s',
                                (list(needed), through)):
            s = Snapshot(*row)
            metadata[s.digest] = s
    packages, sent, dispositions = {}, {}, {}
    referenced = {h for ref, _, _ in pairs for h in (ref.digest, ref.body)}
    bindings = []

    def package(family):
        if family not in packages:
            packages[family] = Package(root, 'alpha-research-' + family + '-increments',
                                       version, family, 'alpha', PRIVATE)
        return packages[family]

    def mark(digest, reason):
        if digest in current and not isinstance(dispositions.get(digest), set):
            dispositions[digest] = reason

    def add(pkg, snap, path, rid, received, data):
        if snap.digest not in sent:
            pkg.blob(data, snap.digest)
            sent[snap.digest] = snap.size
        pkg.add(path, rid, snap.digest, snap.size, received)
        if snap.digest in current:
            families = dispositions.get(snap.digest)
            if not isinstance(families, set):
                families = dispositions[snap.digest] = set()
            families.add(pkg.name)

    for ref, family, reason in pairs:
        receipt, body = metadata.get(ref.digest), metadata.get(ref.body)
        raw = None
        if not reason:
            if not receipt or not body:
                reason = 'linked_snapshot_unavailable_at_cutoff'
            elif reserved_path(receipt.source) or reserved_path(body.source):
                reason = 'registered_holdout_or_unseparated_season'
        if not reason:
            encoded = get_blob(conn, ref.digest)
            doc = json.loads(encoded)
            if (doc['body_sha256'] != ref.body or (doc.get('url') or doc['request']['url']) != ref.url
                    or len(encoded) != receipt.size):
                raise ValueError('receipt bytes differ from indexed envelope')
            reason = disclosure_risk(encoded)
        if not reason and ref.body not in sent:
            raw = get_blob(conn, ref.body)
            if len(raw) != body.size:
                raise ValueError('linked original length differs from metadata')
            reason = disclosure_risk(raw)
        if reason:
            mark(ref.digest, reason)
            mark(ref.body, reason)
            continue
        stamp = doc.get('received_at', doc.get('received_utc'))
        pkg = package(family)
        add(pkg, receipt, f'http-receipt/{ref.digest}.json', f'research/receipt/{ref.digest}', stamp, encoded)
        add(pkg, body, f'http-body/{ref.digest}.bin', f'research/response/{ref.digest}', stamp, raw)
        bindings.append({'dataset_id': pkg.name, 'receipt_sha256': ref.digest, 'body_sha256': ref.body,
                         'receipt_before_or_at_lower_bound': receipt.fetched <= after,
                         'body_before_or_at_lower_bound': body.fetched <= after})

    for h, snap in current.items():
        if h in referenced:
            continue
        if h in held or reserved_path(snap.source):
            mark(h, 'registered_holdout_or_unseparated_season')
            continue
        destination, reason = direct_destination(snap)
        if destination:
            data = get_blob(conn, h)
            reason = disclosure_risk(data)
            if not reason:
                family, suffix = destination
                add(package(family), snap, f'{snap.kind}/{h}.{suffix}', f'research/snapshot/{h}',
                    snap.fetched.astimezone(UTC).isoformat(), data)
        if reason:
            mark(h, reason)

    index = []
    for h, snap in sorted(current.items()):
        d = dispositions[h]
        status = {'datasets': sorted(d)} if isinstance(d, set) else {'index_only': d}
        index.append({'kind': snap.kind, 'sha256': h, 'bytes': snap.size,
                      'fetched_at': snap.fetched.astimezone(UTC).isoformat(), **status})
    return [packages[k].finish() for k in sorted(packages)], index, sorted(bindings, key=lambda b: b['receipt_sha256'])


def stage_books(conn, root, version, after, through):
    pkg = Package(root, 'alpha-runtime-orderbook-responses-increments', version,
                  'existing runtime Polymarket order-book responses', 'alpha', PRIVATE)
    index = []
    query = """SELECT response_sha256,raw_body,first_received_at FROM football_notify.paper_book_response
               WHERE first_received_at>%s AND first_received_at<=%s ORDER BY response_sha256"""
    for row in conn.execute(query, (after, through)):
        h, raw = row['response_sha256'], bytes(row['raw_body'])
        if sha256(raw).hexdigest() != h:
            raise ValueError('runtime response digest mismatch')
        stamp = row['first_received_at'].astimezone(UTC).isoformat()
        reason = disclosure_risk(raw)
        if not reason:
            pkg.blob(raw, h)
            pkg.add(f'clob-response/{h}.json', f'runtime/orderbook/{h}', h, len(raw), stamp)
        index.append({'sha256': h, 'bytes': len(raw), 'first_received_at': stamp,
                      **({'index_only': reason} if reason else {'datasets': [pkg.name]})})
    return ([pkg.finish()] if pkg.rows else []), index


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--after', required=True, type=datetime.fromisoformat)
    cli.add_argument('--through', required=True, type=datetime.fromisoformat)
    cli.add_argument('--output', required=True, type=Path)
    args = cli.parse_args()
    after, through = args.after, args.through
    if (after.utcoffset() is None or through.utcoffset() is None or not after < through <= datetime.now(UTC)
            or after.microsecond or through.microsecond):
        cli.error('supply elapsed UTC bounds with explicit offsets and whole-second precision')
    after, through = after.astimezone(UTC), through.astimezone(UTC)
    root = args.output.resolve()
    if root.is_relative_to(REPO):
        cli.error('stage outside the repository')
    version = after.strftime('%Y%m%dT%H%M%SZ') + '_' + through.strftime('%Y%m%dT%H%M%SZ')
    os.umask(0o077)
    predecessor, prior_window = published_predecessor(HistoryReader(), after)
    with closing(connect_managed(STUDY)) as conn, conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        study_counts = snapshot_totals(conn, after, through)
        check_lower('study_cumulative', prior_window, study_counts['lower'])
        datasets, study, bindings = stage_study(conn, root, version, after, through)
    with closing(connect_sports_paper_peer(read_only=True)) as conn, conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        runtime_counts = snapshot_totals(conn, after, through, operating=True)
        check_lower('runtime_cumulative', prior_window, runtime_counts['lower'])
        books_datasets, books = stage_books(conn, root, version, after, through)
    for rows, totals in [(study, study_counts), (books, runtime_counts)]:
        if {k: totals['upper'][k] - totals['lower'][k] for k in ('rows', 'bytes')} != interval_totals(rows):
            raise ValueError('physical interval count or bytes differs from the two source bounds')
    datasets.extend(books_datasets)
    summary = {'after_exclusive_utc': after.isoformat(), 'through_inclusive_utc': through.isoformat(),
               'study_physical': interval_totals(study), 'runtime_originals': interval_totals(books),
               'study_cumulative': study_counts, 'runtime_cumulative': runtime_counts,
               'predecessor': predecessor,
               'data_manifests': {d['dataset_id']: d['manifest_sha256'] for d in datasets},
               'study_index_only': dict(Counter(r['index_only'] for r in study if 'index_only' in r)),
               'runtime_index_only': sum('index_only' in r for r in books),
               'complete_http_pairs': len(bindings),
               'new_receipts_with_earlier_body': sum(b['body_before_or_at_lower_bound'] for b in bindings),
               'earlier_receipts_with_new_body': sum(b['receipt_before_or_at_lower_bound'] for b in bindings)}
    # Empty windows also need a published upper bound for the next export.
    coverage = Package(root, COVERAGE, version,
                       'sealed interval source inventory and original receipt bindings', 'alpha', PRIVATE)
    for name, obj in [('summary', summary), ('study-index', study), ('http-bindings', bindings), ('runtime-index', books)]:
        data = json_bytes(obj)
        h = coverage.blob(data)
        coverage.add(name + '.json', f'increment/{version}/{name}', h, len(data))
    datasets.append(coverage.finish())
    persist(root / 'catalogs' / (version + '.json'), json_bytes({'datasets': datasets}))
    persist(root / 'evidence' / (version + '.json'), json_bytes(summary))
    print(json.dumps(summary, sort_keys=True))


if __name__ == '__main__':
    main()
