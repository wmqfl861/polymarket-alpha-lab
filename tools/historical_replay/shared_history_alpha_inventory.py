"""Export sealed Alpha sports-history evidence into resumable, audience-scoped transfer packages.

The source stores are read-only. The output is a transfer directory outside the checkout.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import zipfile
import socket
import stat
from urllib.parse import parse_qs, unquote
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from polymarket_alpha_lab.papersim.store_psycopg import connect_managed, connect_sports_paper_peer
from tools.historical_replay.shared_openfootball_consumer import STUDY

REPO = Path(__file__).resolve().parents[2]
PROJECT = 'polymarket-alpha-lab'
DIGEST = re.compile(r'[0-9a-f]{64}')
FOOTBALL_DATA = re.compile(r'https://(?:www\.)?football-data\.co\.uk/((?:mmz4281/\d{4}/[A-Z0-9]+|new/[A-Z0-9]+)\.csv)$')
HISTORY_KINDS = ('football_retrospective_reception','opt15_closing_csv_receipt_v1','epl_score_replay_csv_receipt')
PUBLICATION = 'openfootball/epl/2022-23/1'
CROSS_SUMMARY = 'docs/paper-sim/research/shared-sports-pilot-20261201/alpha-two-fixture-source-summary.json'


def json_bytes(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))+'\n').encode()


def persist(path, data):
    """A completed file is immutable; an interrupted write never publishes a partial object."""
    digest = sha256(data).hexdigest()
    if path.is_file():
        if path.stat().st_size != len(data) or file_sha(path) != digest:
            raise ValueError('existing transfer file differs')
        return digest
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix='.transfer-', delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.stat().st_size != len(data) or file_sha(path) != digest:
                    raise ValueError('concurrent transfer file differs') from None
        finally:
            temporary.unlink(missing_ok=True)
    return digest


def file_sha(path):
    h = sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


class Package:
    def __init__(self, root, name, version, source, audience, rights):
        self.root, self.name, self.version = root, name, version
        self.catalog = {'dataset_id':name, 'publisher':PROJECT, 'source':source,
                        'audience':audience, 'rights_basis':rights}
        self.rows = {}

    def add(self, path, receipt_id, digest, size, received=None, published=None):
        if not DIGEST.fullmatch(digest) or path in self.rows:
            raise ValueError('invalid digest or duplicate path for an observation')
        self.rows[path] = {'path':path,'receipt_id':receipt_id,'sha256':digest,'bytes':size,
                           'source_published_at':published,'publisher_received_at':received,
                           'supersedes_receipt_id':None}

    def blob(self, data, digest=None):
        actual=sha256(data).hexdigest()
        if digest is not None and digest != actual:
            raise ValueError('sealed byte digest mismatch')
        persist(self.root/'blobs'/actual, data)
        return actual

    def finish(self):
        manifest={'format':'shared-history-v1','dataset_id':self.name,'version':self.version,
                  'files':[self.rows[k] for k in sorted(self.rows)]}
        name=f'manifests/{self.name}/{self.version}.json'
        digest=persist(self.root/name, json_bytes(manifest))
        sizes={r['sha256']:r['bytes'] for r in self.rows.values()}
        return {**self.catalog,'version':self.version,'manifest':name,'manifest_sha256':digest,
                'files':len(self.rows),'distinct_blobs':len(sizes),'distinct_bytes':sum(sizes.values())}


def get_blob(conn, digest):
    row = conn.execute('SELECT content,byte_length FROM papersim.snapshots WHERE content_sha256=%s',(digest,)).fetchone()
    if row is None or len(row[0]) != row[1] or sha256(row[0]).hexdigest() != digest:
        raise ValueError('source snapshot unavailable or hash/size mismatch')
    return bytes(row[0])


def reserved_csv(path):
    return path in {'new/NOR.csv',*(f'mmz4281/2526/{code}.csv' for code in ('P1','SC0','B1','T1'))}


def football(conn, root, version, cutoff):
    pkg=Package(root,'alpha-football-data-history',version,'Football-Data historical CSV','alpha',
                'Existing public study archive. The source registration establishes project research use; cross-project raw-odds rights are undocumented.')
    inventory=[]
    query="""SELECT kind, content_sha256, content FROM papersim.snapshots WHERE kind=ANY(%s)
             AND fetched_at<=%s AND (source LIKE %s OR kind='football_retrospective_reception')
             ORDER BY content_sha256"""
    for kind, receipt_sha, encoded in conn.execute(query,(list(HISTORY_KINDS),cutoff,'%football-data.co.uk/%')):
        doc=json.loads(bytes(encoded))
        match=FOOTBALL_DATA.fullmatch(doc.get('url',''))
        if not match:
            continue
        source_path=match[1]
        raw_sha=doc.get('body_sha256',doc.get('sha256'))
        raw_size=doc.get('bytes',doc.get('byte_length'))
        if reserved_csv(source_path):
            inventory.append({'source_path':source_path,'sha256':raw_sha,'bytes':raw_size,'receipt_sha256':receipt_sha,
                              'disposition':'index_only_registered_OPT15_holdout_or_multiseason_container'})
            continue
        raw=get_blob(conn,raw_sha)
        if len(raw)!=raw_size or sha256(encoded).hexdigest()!=receipt_sha:
            raise ValueError('Football-Data evidence mismatch')
        pkg.blob(raw,raw_sha)
        at=doc.get('received_at',doc.get('received_utc'))
        pkg.add(f'{source_path}/{receipt_sha}.csv',f'research/{receipt_sha}',raw_sha,len(raw),at)
        inventory.append({'source_path':source_path,'url':doc['url'],'receipt_sha256':receipt_sha,
                          'sha256':raw_sha,'bytes':len(raw),'method':doc.get('method') or 'archived_source_receipt',
                          'started_at':doc.get('started_at',doc.get('requested_at')),
                          'publisher_received_at':at,'status':doc.get('status')})
    evidence=f'evidence/football-data-{version}.json'
    persist(root/evidence,json_bytes(sorted(inventory,key=lambda r:(r['source_path'],r['receipt_sha256']))))
    return pkg.finish()


PRIVATE = ('Owner-directed center archive limited to Alpha. Original receipts and batch boundaries are preserved. '
           'Peer project has no readership of this dataset.')
HTTP_KINDS = ('euro_soccer_public_receipt_v1','public_market_history_receipt_v1','football_retrospective_reception')
PUBLIC_BODY = ('euro_soccer_public_body_v1','public_market_history_response_v1','football_retrospective_public_input')
OFFICIAL_BASKET = {'www.legabasket.it','www.easycredit-bbl.de','api-live.euroleague.net','api.vtb-league.com',
                   'www.championsleague.basketball','acb.com','api.basketball-bundesliga.de'}
CLUB_NEWS = {'dundeefc.co.uk','www.heartsfc.co.uk','basket.staderochelais.com','www.chorale-roanne.com'}
LOCAL_NAME = socket.gethostname().encode().lower()
SENSITIVE_TERMS = tuple(k.encode() for k in (
    '/home/', '/root/', '/users/', '/tmp/', '/data/pal-', 'd:\\projects\\', 'c:\\users\\',
    '-----begin private key','private_key','private key-----','authorization: bearer','"authorization"',
    'proxy-authorization','set-cookie','api_key=','apikey=','api-key:','"password"','"client_secret"',
    'x-api-key','postgresql://','postgres://','"server_address"','"machine_id"','"hostname"',
    '"recipient_id"','"openid"', 'wxid_', 'localhost:', '127.0.0.1'
))
URL_PORT = re.compile(rb'://[^\s/"<>]{1,200}:\d+(?:[/?"\s]|$)', re.I)
IPV4 = re.compile(rb'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])')
EMAIL = re.compile(rb'[a-zA-Z0-9_.+/-]{1,64}@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}')


def disclosure_risk(data):
    low=data.lower()
    if (len(LOCAL_NAME)>3 and LOCAL_NAME in low) or any(term in low for term in SENSITIVE_TERMS):
        return 'private_infrastructure_or_auth_field'
    if b'://' in low and URL_PORT.search(low):
        return 'address_or_port_literal'
    if b'@' in low:
        for at in re.finditer(b'@',low):
            if EMAIL.search(low[max(0,at.start()-64):at.start()+255]):
                return 'email_address'
    # Prices and date components with several decimal points are plentiful in public history.
    # Check for address context rather than mistaking a dotted software version for a host.
    for match in re.finditer(rb'(?:https?://|host[=":\s]{1,6}|server[=":\s]{1,6}|addr[=":\s]{1,6})[0-9]',low):
        if IPV4.search(low[match.start():match.end()+20]):
            return 'network_address'
    return None


def site_class(url):
    u=urlsplit(url)
    host=u.hostname or ''
    if u.scheme!='https' or u.username or u.password or u.port not in (None,443):
        return 'unclassified'
    if host in ('gamma-api.polymarket.com','clob.polymarket.com'):
        if not re.fullmatch(r'/(?:events|markets|sports|tags|book|books|prices-history)(?:/[^/]+)?/?',u.path):
            return 'unclassified'
        return 'polymarket'
    if host=='www.fotmob.com':
        return 'fotmob'
    if host=='site.api.espn.com':
        return 'espn'
    if host in OFFICIAL_BASKET:
        return 'basketball-official'
    if host in CLUB_NEWS:
        return 'club-news'
    if host in ('football-data.co.uk','www.football-data.co.uk'):
        return 'football-data'
    return 'unclassified'


def historical_holdout(kind,url):
    u=urlsplit(url)
    q=parse_qs(u.query)
    csv=FOOTBALL_DATA.fullmatch(url)
    if csv:
        return reserved_csv(csv[1])
    if u.hostname=='www.fotmob.com':
        if kind=='football_retrospective_reception' and u.path.endswith('/matchDetails'):
            # The receipt index does not specify the season of these five-league fixture IDs.
            return True
        league=q.get('id',[''])[0]
        season=q.get('season',[''])[0]
        return (league in ('40','61','64','71') and season in ('2025/2026','2025-2026','2025/26')) or (league=='59' and season=='2025')
    return False


def reserved_path(path):
    value=path.lower()
    if '/europe-basketball/' in value and not value.endswith('/source_manifest.json'):
        return True  # Mixed results and source containers include the registered 2025/26 holdout.
    if any(value.endswith('/'+name) for name in ('basketball-observations.json.gz','basketball-contract-scopes.json','basketball.json')):
        return True
    if 'holdout' in value or 'held-out' in value or '/opt5/' in value or 'new-five' in value:
        return True
    if '/new-soccer/' in value:  # Unseparated inputs and results for the retained league-admission exercise.
        return True
    league=re.search(r'(?:belg|portugal|liga.port|scott|turk|eliteser|norway|/b1[./_-]|/p1[./_-]|/sc0[./_-]|/t1[./_-])', value)
    return bool(league and re.search(r'(?<!\d)(?:2025|2526)',value))

def study_inventory(conn, root, version, cutoff):
    http={}
    links=defaultdict(list)
    permits={'polymarket','fotmob','espn','basketball-official','football-data'}
    datasets={}
    def dataset(source):
        if source not in datasets:
            datasets[source]=Package(root,'alpha-research-'+source,version,source,'alpha',PRIVATE)
        return datasets[source]
    def safe_http(source, raw):
        # News content and requests with no recognized, public source stay in their project.
        return source in permits and not disclosure_risk(raw)
    with conn.cursor(name='alpha_history_receipt_inventory') as cursor:
        cursor.itersize=256
        cursor.execute("SELECT kind, content_sha256, content FROM papersim.snapshots WHERE kind=ANY(%s) AND fetched_at<=%s",(list(HTTP_KINDS),cutoff))
        for k,h,raw in cursor:
            encoded=bytes(raw)
            d=json.loads(encoded)
            req=d.get('request',{})
            u=d.get('url') or req.get('url','')
            category=site_class(u)
            body=d['body_sha256']
            if not DIGEST.fullmatch(body) or sha256(encoded).hexdigest()!=h:
                raise ValueError('HTTP receipt integrity failed')
            ref={'category':category,'receipt':h,'body':body,'url':u,'holdout':historical_holdout(k,u),'received':d.get('received_at',d.get('received_utc')),
                 'approved':safe_http(category,encoded)}
            links[body].append(ref)
            http[h]=ref
    reserved_urls={r['url'] for r in http.values() if r['holdout']}
    withheld_bodies={r['body'] for r in http.values() if r['url'] in reserved_urls}
    for ref in http.values():
        if ref['body'] in withheld_bodies or ref['url'] in reserved_urls:
            ref['approved']=False
    # Cite the dedicated Football-Data package for each original already transferred there.
    safe_csv={}
    if (root/f'evidence/football-data-{version}.json').is_file():
        for row in json.loads((root/f'evidence/football-data-{version}.json').read_bytes()):
            if row.get('disposition'):
                withheld_bodies.add(row['sha256'])
            else:
                safe_csv[row['sha256']]='alpha-football-data-history'
    kind_counts=defaultdict(lambda:{'rows':0,'logical_bytes':0,'exported':0,'index_only':0})
    disposition=Counter()
    refs_stats=defaultdict(lambda:{'observations':0,'body_digests':set()})
    for ref in http.values():
        g=refs_stats[ref['category']]
        g['observations']+=1
        g['body_digests'].add(ref['body'])
    for v in refs_stats.values():
        v['distinct_referenced_bodies']=len(v.pop('body_digests'))
    index=[]
    cols='kind,content_sha256,byte_length,fetched_at,source'
    physical=set()
    with conn.cursor(name='alpha_history_snapshot_metadata') as cursor:
        cursor.itersize=256
        cursor.execute(f'SELECT {cols} FROM papersim.snapshots WHERE fetched_at<=%s ORDER BY content_sha256',(cutoff,))
        for k,h,n,t,source in cursor:
            entry={'kind':k,'sha256':h,'bytes':n,'fetched_at':t.astimezone(UTC).isoformat()}
            stat=kind_counts[k]
            stat['rows']+=1
            stat['logical_bytes']+=n
            selected=defaultdict(list)
            reason=None
            data=None
            if h in safe_csv:
                entry['output_datasets']=[safe_csv[h]]
                physical.add(h)
                stat['exported']+=1
                index.append(entry)
                continue
            if h in withheld_bodies or (h in http and http[h]['body'] in withheld_bodies) or reserved_path(source):
                reason='registered_five_league_holdout_or_undifferentiated_fixture'
            elif h in http:
                ref=http[h]
                if ref['approved']:
                    selected[ref['category']].append((f'http-receipt/{h}.json',f'research/receipt/{h}',ref['received']))
                else:
                    reason='origin_only_or_restricted_request'
            elif h in links:
                for ref in links[h]:
                    if ref['approved']:
                        selected[ref['category']].append((f'http-body/{ref["receipt"]}.bin',f'research/response/{ref["receipt"]}',ref['received']))
                if not selected:
                    reason='origin_only_or_restricted_response'
            elif k.startswith('d1_frozen_library_') or k.startswith('d1_frozen_'):
                reason='source_code_or_operational_freeze_not_sports_history'
            elif k.startswith('epl_score_replay_csv') or k.startswith('opt15_closing_csv') or k.startswith('epl_historical_scores_'):
                selected['football-data' if 'csv' in k else 'derived'].append((f'{k}/{h}.bin',f'research/snapshot/{h}',entry['fetched_at']))
            elif k.startswith('shared_openfootball_'):
                selected['openfootball-receipt'].append((f'{k}/{h}.bin',f'research/snapshot/{h}',entry['fetched_at']))
            elif k in PUBLIC_BODY:
                reason='raw_body_without_matching_receipt'
            elif k=='euro_soccer_study_document_v1':
                if '/news-model-iteration/' in source:
                    reason='news_text_or_inference_retained_at_origin'
                else:
                    selected['derived'].append((f'{k}/{h}.json',f'research/snapshot/{h}',entry['fetched_at']))
            elif k=='d1_public_capture_response' and site_class(source)=='polymarket':
                selected['polymarket'].append((f'{k}/{h}.bin',f'research/snapshot/{h}',entry['fetched_at']))
            elif k.startswith('football_retrospective_replay_'):
                reason='registered_five_league_holdout_or_undifferentiated_fixture'
            elif k.startswith(('soccer-cup-', 'papersim_')):
                selected['derived'].append((f'{k}/{h}.bin',f'research/snapshot/{h}',entry['fetched_at']))
            else:
                reason='unclassified_or_operational_snapshot'
            if selected:
                if data is None:
                    data=get_blob(conn,h)
                risk=disclosure_risk(data)
                if risk:
                    selected.clear()
                    reason=risk
            if selected:
                first=True
                for family, paths in selected.items():
                    pkg=dataset(family)
                    if first:
                        pkg.blob(data,h)
                        first=False
                    for path,rid,recv in paths:
                        pkg.add(path,rid,h,n,recv)
                entry['output_datasets']=sorted('alpha-research-'+x for x in selected)
                physical.add(h)
                stat['exported']+=1
            else:
                entry['index_only']=reason
                disposition[reason]+=1
                stat['index_only']+=1
            index.append(entry)
    missing=set(links)-{row['sha256'] for row in index}
    details={'cutoff_utc':cutoff.isoformat(),'snapshot_rows':len(index),'logical_bytes':sum(q['bytes'] for q in index),
             'physical_rows_exported':len(physical),'physical_rows_index_only':len(index)-len(physical),
             'by_kind':dict(kind_counts),'index_only_reasons':dict(disposition),'by_http_source':dict(refs_stats),
             'distinct_referenced_bodies_outside_snapshot':len(missing)}
    persist(root/f'evidence/research-index-{version}.jsonl.gz',gzip.compress(b''.join(json_bytes(v) for v in index),compresslevel=5,mtime=0))
    persist(root/f'evidence/research-summary-{version}.json',json_bytes(details))
    return [datasets[n].finish() for n in sorted(datasets)]


def runtime_books(db,root,version,cutoff):
    pkg=Package(root,'alpha-runtime-orderbook-responses',version,'existing runtime Polymarket order-book responses','alpha',PRIVATE)
    stats=Counter()
    total_bytes=0
    held=[]
    with db.cursor(name='alpha_history_orderbook_cursor') as cursor:
        cursor.itersize=16
        cursor.execute("""SELECT response_sha256,raw_body,first_received_at FROM football_notify.paper_book_response
                          WHERE first_received_at<=%s ORDER BY response_sha256""",(cutoff,))
        for r in cursor:
            sha=r['response_sha256']
            raw=bytes(r['raw_body'])
            stamp=r['first_received_at'].astimezone(UTC).isoformat()
            if sha256(raw).hexdigest()!=sha:
                raise ValueError('runtime order-book digest mismatch')
            total_bytes+=len(raw)
            risk=disclosure_risk(raw)
            if risk:
                held.append({'sha256':sha,'bytes':len(raw),'received':stamp,'reason':risk})
                stats['index_only']+=1
                continue
            pkg.blob(raw,sha)
            pkg.add(f'clob-response/{sha}.json',f'runtime/orderbook/{sha}',sha,len(raw),stamp)
            stats['exported']+=1
    persist(root/f'evidence/runtime-books-{version}.json', json_bytes({'cutoff_utc':cutoff.isoformat(),'logical_bytes':total_bytes,
            'rows':sum(stats.values()),'exported':stats['exported'],'index_only':held,
            'batch_unit':'one original raw_body per response_sha256; no price or order book sides combined'}))
    return [pkg.finish()]

# Transport and personal notifications are inventoried by count, without selecting row bodies.
RUNTIME_DATA = set("""
basketball_daily_study basketball_forward_result basketball_forward_snapshot basketball_forward_study
college_basketball_day college_basketball_forecast fixture fixture_alias football_admission_history football_admission_state
football_admission_study football_domestic_study football_forward_close football_forward_contract football_forward_observation
football_forward_recommendation football_forward_result football_learning_study sports_portfolio_account sports_portfolio_position
source_cache
""".split())
ORIGIN_ONLY = (b'bzzoiro',b'balldontlie',b'bigballs',b'dunkapi',b'dundeefootball',b'dundeefc.co.uk',b'heartsfc.co.uk')
DATA_EXT={'.json','.jsonl','.csv','.tsv','.gz','.zip','.xml','.raw','.parquet','.xlsx'}
SPORT_ARCHIVE='docs/paper-sim/research/league-admission-20261119/europe-basketball/frozen_inputs.tar.gz'
ARCHIVE_SOURCE='docs/paper-sim/research/league-admission-20261119/europe-basketball/source_manifest.json'


def runtime_records(db,root,version):
    from psycopg import sql

    pkg=Package(root,'alpha-runtime-sports-records',version,'Alpha operating fixtures, studies and paper ledger','alpha',PRIVATE)
    asof=db.execute('SELECT transaction_timestamp() AS utc').fetchone()['utc'].astimezone(UTC).isoformat()
    tables=db.execute("""SELECT c.relname,c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname='football_notify' AND c.relkind IN ('r','v','m','p') ORDER BY c.relname""").fetchall()
    counts={}
    held_reasons=Counter()
    for item in tables:
        name=item['relname']
        ident=sql.Identifier('football_notify',name)
        if name not in RUNTIME_DATA:
            n=db.execute(sql.SQL('SELECT count(*) AS n FROM {}').format(ident)).fetchone()['n']
            counts[name]={'rows':n,'disposition':('separate_complete_book_package' if name=='paper_book_response' else
                           'derived_view_count_only' if item['relkind']=='v' else 'operational_or_delivery_count_only')}
            continue
        keys=db.execute("""SELECT a.attname AS key FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace
                CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY ix(a,num)
                JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=ix.a
                WHERE n.nspname='football_notify' AND c.relname=%s AND i.indisprimary ORDER BY ix.num""",(name,)).fetchall()
        if not keys:
            raise ValueError('registered runtime relation has no record identity')
        fields=sql.SQL(',').join(sql.Identifier(x['key']) for x in keys)
        statement=sql.SQL('SELECT to_jsonb(t)::text AS value,jsonb_build_array({})::text AS key FROM {} t ORDER BY {}').format(fields,ident,fields)
        total=0
        exported=0
        with db.cursor(name='alpha_history_relational_records') as cur:
            cur.itersize=64
            cur.execute(statement)
            for r in cur:
                total+=1
                data=r['value'].encode()
                reason=disclosure_risk(data)
                if not reason and any(x in data.lower() for x in ORIGIN_ONLY):
                    reason='origin_only_provider_or_news'
                if reason:
                    held_reasons[reason]+=1
                    continue
                kh=sha256(r['key'].encode()).hexdigest()
                h=pkg.blob(data)
                pkg.add(f'{name}/{kh}.json',f'postgres/{name}/{kh}/{h}',h,len(data))
                exported+=1
        counts[name]={'rows':total,'exported':exported,'index_only':total-exported,
                      'encoding':'PostgreSQL to_jsonb(row)::text UTF-8; relational projection'}
    persist(root/f'evidence/runtime-records-{version}.json',json_bytes({'snapshot_read_utc':asof,'tables':counts,'withheld_reasons':dict(held_reasons),
             'semantics':'Live consistent snapshot of mutable relational records; original project visibility is unknown unless retained in a row.'}))
    return [pkg.finish()]


def git_output(*args):
    return subprocess.check_output(['git','--no-replace-objects','-C',str(REPO),*args],stderr=subprocess.DEVNULL)


def content_risk(path,data):
    lower=path.lower()
    if 'news' in lower or any(x.decode() in lower for x in ORIGIN_ONLY):
        return 'source_project_news_or_inference'
    if lower.endswith(('.tar.gz','.zip','.xlsx','.parquet')):
        return 'mixed_or_opaque_archive_index_only'
    inspect=data
    if lower.endswith('.gz'):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                inspect=stream.read(64*1024*1024+1)
        except (OSError,EOFError):
            return 'unclassified_compressed_container'
        if len(inspect)>64*1024*1024:
            return 'uninspected_large_compressed_content'
    if b'\0' in inspect[:4096]:
        return 'uninspected_binary_container'
    if any(x in inspect.lower() for x in ORIGIN_ONLY):
        return 'origin_only_provider_or_news'
    return disclosure_risk(inspect)


def repository_inventory(root, version, cutoff):
    # The cutoff applies to archive receipts. Pin Git to the mainline revision already present at that cutoff.
    rev=git_output('rev-list','--first-parent','-1','--before='+cutoff.isoformat(),'HEAD').decode().strip()
    if not re.fullmatch('[0-9a-f]{40}',rev):
        raise ValueError('no Git revision at cutoff')
    ordinary=Package(root,'alpha-repository-sports-history',version,'Alpha versioned sport research and paper records','alpha',PRIVATE)
    official=Package(root,'alpha-repository-official-basketball',version,'archived official European basketball inputs','alpha',PRIVATE)
    shared=Package(root,'alpha-shared-fixture-metadata',version,'approved two-fixture cross-project identity and timing abstract','shared',
                   'Approved EPL/NBA fixture IDs, receipt clocks, missing sides and metadata in the shared-sports pilot.')
    inventory=[]
    for rec in git_output('ls-tree','-lrz',rev).split(b'\0'):
        if not rec:
            continue
        header,filename=rec.split(b'\t',1)
        mode,typ,blob,size=header.split()
        path=filename.decode()
        if typ!=b'blob' or Path(path).suffix.lower() not in DATA_EXT:
            continue
        if not any(path.startswith('docs/paper-sim/'+p+'/') for p in ('research','ledger-snapshots','design','server-mirror','runtime')):
            continue
        r={'path':path,'git_blob':blob.decode(),'bytes':int(size)}
        inventory.append(r)
        if reserved_path(path):
            r['index_only']='registered_or_explicit_holdout_file'
            continue
        if not (path.startswith('docs/paper-sim/research/') or path.startswith('docs/paper-sim/ledger-snapshots/')):
            r['index_only']='engineering_or_operational_evidence'
            continue
        data=git_output('cat-file','blob',blob.decode())
        h=sha256(data).hexdigest()
        r['sha256']=h
        if path==CROSS_SUMMARY and h=='a350ca228fdaabae68925afd173af8ef3890f87b78490e7141aa9e5a12c3ce57':
            reason=disclosure_risk(data)  # Approved metadata includes the names of suppliers whose raw bodies are withheld.
        else:
            reason=content_risk(path,data)
        if reason:
            r['index_only']=reason
            continue
        dest=shared if path==CROSS_SUMMARY else ordinary
        dest.blob(data,h)
        pk=sha256(filename).hexdigest()
        dest.add(path,f'git/asset/{pk}/{blob.decode()}',h,len(data))
        r['dataset_id']=dest.name
    source=json.loads(git_output('show',rev+':'+ARCHIVE_SOURCE))['files']
    tar=git_output('show',rev+':'+SPORT_ARCHIVE)
    members=[]
    with tarfile.open(fileobj=io.BytesIO(tar),mode='r:gz') as archive:
        for member in archive:
            if not member.isfile():
                continue
            name=member.name
            item=source[name]
            row={'path':name,'bytes':member.size,'sha256':item['sha256']}
            members.append(row)
            if not name or Path(name).is_absolute() or '..' in Path(name).parts or disclosure_risk(name.encode()):
                raise ValueError('invalid basketball archive member')
            if name in ('E2025.json','U2025.json','VTB-api-2026.json'):
                row['index_only']='European_basketball_2025_26_registered_holdout'
                continue
            if site_class(item.get('source','')) != 'basketball-official':
                row['index_only']='mixed_original_source_or_restricted_comparison_odds'
                continue
            data=archive.extractfile(member).read()
            if sha256(data).hexdigest()!=item['sha256'] or len(data)!=item['bytes']:
                raise ValueError('archived basketball source pin mismatch')
            risk=content_risk(name,data)
            if risk:
                row['index_only']=risk
                continue
            official.blob(data,row['sha256'])
            pk=sha256(name.encode()).hexdigest()
            official.add('europe-basketball/'+name,f'git/basketball-input/{pk}/{row["sha256"]}',row['sha256'],len(data))
            row['dataset_id']=official.name
    persist(root/f'evidence/git-inventory-{version}.json',json_bytes({'commit':rev,'files':inventory,'basketball_archive_members':members,
             'scope':'Sports research, ledger, design, runtime and server-mirror data-file types at the pinned Git revision; code, tests and handoff copies are excluded.'}))
    return [d.finish() for d in (ordinary,official,shared) if d.rows]


def openfootball(conn,root,version):
    from tools.historical_replay import shared_openfootball_consumer as consumer
    pub=consumer.find_record(conn,'publication',PUBLICATION)
    available=consumer.find_record(conn,'available',PUBLICATION)
    if not pub or not available:
        return []
    digest=pub['binding']['sha256']
    raw=get_blob(conn,digest)
    pkg=Package(root,'alpha-openfootball-confirmed-mirror',version,'OpenFootball EPL 2022-23 official archive mirror','shared',
                'Upstream CC0-1.0 release, exact shared pilot bytes already published by the source project.')
    pkg.blob(raw,digest)
    key=consumer.key_for('available',PUBLICATION)
    registered=conn.execute('SELECT content_sha256 FROM papersim.snapshots WHERE source=%s AND kind=%s',(key,'shared_openfootball_available_v1')).fetchall()
    if len(registered)!=1:
        raise ValueError('ambiguous Alpha observation for OpenFootball mirror')
    pkg.add('2022-23/en.1.json','alpha/received/'+registered[0][0],digest,len(raw),available['alpha_available_at'])
    return [pkg.finish()]

LEGACY_EXT={'.json','.jsonl','.csv','.tsv','.gz','.html','.wikitext'}
SENSITIVE_PATH=re.compile(r'(?:credential|password|secret|cookie|session|private.key|api.key|webhook|wallet|token.store|\.env(?:$|\.)|config|diagnostic|dns[-_]|proxy[-_]|local.binding)',re.I)
NONSports=re.compile(r'(?:crypto|bitcoin|ethereum|fomc|fed[-_]|politic|presiden|crypto|candle|nfl|nhl|baseball|tennis|/mlb|kalshi|hockey|ufc|geopolit)',re.I)
BASKETBALL=re.compile(r'(?:basketball|(?:^|[/_-])nba(?:[/_-]|\.)|ncaa|euroleague|wnba|fiba|eurocup|ncaab|wncaab|bball)',re.I)
SOCCER=re.compile(r'(?:soccer|football|world[_ -]?cup|(?:^|[/_-])epl(?:[/_.-]|$)|bundesliga|eredivisie|ligue[_-]?1|champions.league|la[_-]?liga|serie[_-]?a|uefa|premier[_-]?league|copa.del.rey|uefa.nations|europa.league|eng\.league.cup|championship)',re.I)


def legacy_family(path, allowed):
    low=path.lower()
    if SENSITIVE_PATH.search(low) or 'news' in low or any(v.decode() in low for v in ORIGIN_ONLY):
        return None,'operational_configuration_source_only_or_news'
    if reserved_path(low) or re.search(r'(?:hold.out|five.new|new.five)',low):
        return None,'registered_or_explicit_holdout_file'
    if NONSports.search(low):
        return None,'other_sport_non_sports_or_mixed'
    if 'fotmob_cache/md/' in low or 'fotmob_backfill/cache/md/' in low:
        parent=low.split('/md/',1)[0]
        if Path(low).stem not in allowed.get(parent,set()):
            return None,'cached_match_id_without_eligible_season_binding'
        return 'fotmob-fixtures',None
    if re.search(r'(?:/xg/|/xg_|/understat_|/xg\.json|understat_latest|^fotmob_backfill/|^big5_20|/wp_p5/)',low):
        return 'archived-xg-and-ratings',None
    if 'fotmob_cache/fixtures/' in low or 'wp-p4-evidence' in low or 'wp_intl_validation' in low:
        return 'football',None
    if BASKETBALL.search(low):
        return 'basketball',None
    if SOCCER.search(low):
        return 'football',None
    if low.endswith('review/settled_ledger.json'):
        return 'simulation',None
    return None,'unclassified_or_mixed_discovery_and_operational_data'


def legacy_game_ids(root):
    # These FotMob codes are the Big Five, the Championship and the Eredivisie.
    # None is an OPT-15 reserved league. Inspect only their explicitly identified calendars.
    approved={}
    for prefix in ('fotmob_backfill/cache','tools/fotmob_cache'):
        ids=set()
        for p in sorted((root/prefix/'fixtures').glob('leagues_*.json')):
            if p.is_symlink() or not re.fullmatch(r'leagues_(47|48|53|54|55|57|87)_20\d\d(?:_probe)?\.json',p.name):
                continue
            try:
                d=json.loads(p.read_bytes())
            except (ValueError,UnicodeError):
                continue
            matches=d.get('matches',{}) if isinstance(d,dict) else {}
            for row in matches.get('allMatches',[]) if isinstance(matches,dict) else []:
                if isinstance(row,dict) and str(row.get('id','')).isdigit():
                    ids.add(str(row['id']))
        approved[prefix]=ids
    return approved


def scan_stream(path):
    digest=sha256()
    risk=None
    overlap=b''
    with path.open('rb') as fp:
        before=os.fstat(fp.fileno())
        while chunk:=fp.read(1024*1024):
            digest.update(chunk)
            if not risk:
                segment=overlap+chunk
                risk=disclosure_risk(segment)
                if not risk and any(v in segment.lower() for v in ORIGIN_ONLY):
                    risk='origin_only_provider_or_news'
                overlap=segment[-1024:]
        after=os.fstat(fp.fileno())
    return digest.hexdigest(),risk,(before.st_size,before.st_mtime_ns)==(after.st_size,after.st_mtime_ns)


def persist_stream(path, source, expected, size):
    if path.exists():
        if path.stat().st_size!=size or file_sha(path)!=expected:
            raise ValueError('existing archive blob differs')
        return
    path.parent.mkdir(exist_ok=True,parents=True)
    with source.open('rb') as inf,NamedTemporaryFile(dir=path.parent,prefix='.transfer-',delete=False) as tmp:
        temp=Path(tmp.name)
        try:
            hasher=sha256()
            length=0
            while part:=inf.read(1024*1024):
                length+=len(part)
                hasher.update(part)
                tmp.write(part)
            tmp.flush()
            os.fsync(tmp.fileno())
            if hasher.hexdigest()!=expected or length!=size:
                raise ValueError('legacy evidence changed during extraction')
            try:
                os.link(temp,path)
            except FileExistsError:
                if path.stat().st_size!=size or file_sha(path)!=expected:
                    raise ValueError('conflicting concurrent archive write') from None
        finally:
            temp.unlink(missing_ok=True)


def legacy_archive(root,version,cutoff):
    source=Path.home()/'paper-sim'
    if not source.is_dir():
        raise ValueError('registered local sports archive missing')
    eligible_ids=legacy_game_ids(source)
    packages={}
    items=[]
    nondata=defaultdict(lambda:[0,0])
    for base,dirs,files in os.walk(source,followlinks=False):
        dirs[:]=sorted(d for d in dirs if not d.startswith('.') and d not in ('__pycache__','node_modules','venv'))
        for name in sorted(files):
            p=Path(base)/name
            st=p.lstat()
            relative=p.relative_to(source).as_posix()
            if not stat.S_ISREG(st.st_mode) or name.startswith('.') or p.suffix.lower() not in LEGACY_EXT:
                ext=('non_regular' if not stat.S_ISREG(st.st_mode) else p.suffix.lower())
                count=nondata[ext]
                count[0]+=1
                count[1]+=st.st_size
                continue
            key=sha256(relative.encode()).hexdigest()
            entry={'path_sha256':key,'bytes':st.st_size}
            items.append(entry)
            family,reason=legacy_family(relative,eligible_ids)
            if not SENSITIVE_PATH.search(relative) and not disclosure_risk(relative.encode()):
                entry['path']=relative
            if st.st_mtime>cutoff.timestamp():
                reason='archive_file_modified_after_cutoff'
            if reason:
                entry['index_only']=reason
                continue
            if p.suffix.lower()=='.gz':
                risk=content_risk(relative,p.read_bytes())
                if risk:
                    entry['index_only']=risk
                    continue
            if family is None or 'path' not in entry:
                entry['index_only']='undocumented_or_restricted_path'
                continue
            h,risk,stable=scan_stream(p)
            entry['sha256']=h
            if risk or not stable:
                entry['index_only']=risk or 'source_changed_while_read'
                continue
            if family not in packages:
                packages[family]=Package(root,'alpha-legacy-'+family,version,'Alpha historical operating archive: '+family,'alpha',PRIVATE)
            pkg=packages[family]
            persist_stream(root/'blobs'/h,p,h,st.st_size)
            pkg.add(relative,'legacy-file/'+key+'/'+h,h,st.st_size)
            entry['dataset_id']=pkg.name
    persist(root/f'evidence/legacy-index-{version}.jsonl.gz',gzip.compress(b''.join(json_bytes(x) for x in items),mtime=0))
    reason_counts=defaultdict(lambda:[0,0])
    for item in items:
        why=item.get('index_only','exported')
        reason_counts[why][0]+=1
        reason_counts[why][1]+=item['bytes']
    persist(root/f'evidence/legacy-summary-{version}.json',json_bytes({
        'scope':'Identified football, basketball and paper evidence from local operational archive; original file mtime is not an HTTP receipt.',
        'archive_data_files':len(items),'archive_data_bytes':sum(row['bytes'] for row in items),
        'filtered_source_classes':dict(reason_counts),'nondata_or_symlinks_count_and_size':dict(nondata),
        'historical_xg_note':{'season':'EPL 2025/26','local_copies':3,'unique_sha256':'5601db3f37a46039119d8fcd74ca18da20950fe4dd8c6281a8daaefe1c6e2a8e',
        'local_bytes':596904,'source':'existing Understat getLeagueData parsed and written with json.dump; not the original HTTP bytes',
        'date_rows':380,'with_both_xg':380,'source_received_at':None,'prespecified_native_source_coverage':'0/6 archived HTTP originals in research PostgreSQL'}}))
    return [packages[x].finish() for x in sorted(packages)]

def euro_basketball_delivery(row, url_by_receipt):
    receipt=row['path'].split('/')[-1].split('.')[0]
    url=url_by_receipt.get(receipt,'')
    u=urlsplit(url)
    if u.hostname=='api-live.euroleague.net':
        return bool(re.search(r'/seasons/[EU]2026(?:/|$)',u.path))
    if u.hostname=='api.vtb-league.com':
        return bool(re.search(r'/seasons/2027(?:/|$)',u.path))
    # Mixed tournament archives, undated LBA calendar IDs and unversioned team pages are kept in the index.
    return False


def refine_basketball_packages(root, cutoff, version, original_version):
    """Apply newly identified 2025/26 holdout provenance rules using manifest paths and receipt URLs only."""
    with closing(connect_managed(STUDY)) as conn:
        conn.read_only=True
        with conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            urls={}
            for h,body in conn.execute("""SELECT content_sha256,content FROM papersim.snapshots
                        WHERE kind='euro_soccer_public_receipt_v1' AND fetched_at<=%s""",(cutoff,)):
                receipt=json.loads(bytes(body))
                u=receipt['request']['url']
                if site_class(u)=='basketball-official':
                    urls[h]=u
    for scope in ('legacy','study'):
        catalog=json.loads((root/f'catalogs/{scope}-{original_version}.json').read_bytes())
        entries=[]
        held=[]
        for d in catalog['datasets']:
            if d['dataset_id'] not in ('alpha-legacy-basketball','alpha-research-basketball-official'):
                entries.append(d)
                continue
            pkg=Package(root,d['dataset_id'],version,d['source'],d['audience'],d['rights_basis'])
            for row in json.loads((root/d['manifest']).read_bytes())['files']:
                path=row['path']
                if scope=='study':
                    keep=euro_basketball_delivery(row,urls)
                else:
                    european=bool(re.search(r'euroleague|eurocup|vtb|eurobasket|lba_|bbl_|liga_acb|legabasket|champions.league.basketball|bcl_|france.pro|lnb',path,re.I))
                    keep=not european or bool(re.search(r'202611\d{2}',path))
                if keep:
                    pkg.rows[path]=row
                else:
                    held.append({'path':path,'sha256':row['sha256'],'bytes':row['bytes'],
                                 'reason':'European basketball holdout or undifferentiated season'})
            entries.append(pkg.finish())
        persist(root/f'catalogs/{scope}-{version}.json',json_bytes({'datasets':entries}))
        persist(root/f'evidence/{scope}-basketball-holdout-{version}.json',json_bytes({'prior_version':original_version,'index_only':held}))
    return True

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output',required=True,type=Path)
    cli.add_argument('--as-of',required=True,type=datetime.fromisoformat)
    cli.add_argument('--version',help='Immutable transfer version; defaults to the UTC archive cutoff.')
    cli.add_argument('--scope',choices=('football','study','books','records','git','openfootball','legacy','basketball-revision'),default='football')
    args=cli.parse_args()
    cutoff=args.as_of
    if cutoff.utcoffset() is None or cutoff>datetime.now(UTC):
        cli.error('require an aware existing evidence cutoff')
    root=args.output.resolve()
    if root==REPO or root.is_relative_to(REPO):
        cli.error('select a transfer directory outside the project checkout')
    os.umask(0o077)
    root.mkdir(parents=True,exist_ok=True)
    version=args.version or cutoff.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',version):
        cli.error('invalid transfer version')
    if args.scope=='basketball-revision':
        refine_basketball_packages(root,cutoff,version,cutoff.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')+'-r2')
        return
    if args.scope in ('git','legacy'):
        datasets=repository_inventory(root,version,cutoff) if args.scope=='git' else legacy_archive(root,version,cutoff)
        persist(root/f'catalogs/{args.scope}-{version}.json',json_bytes({'datasets':datasets}))
        print(json.dumps(datasets,sort_keys=True))
        return
    handle=connect_sports_paper_peer(read_only=True) if args.scope in ('books','records') else connect_managed(STUDY)
    with closing(handle) as conn:
        conn.read_only=True
        with conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            if args.scope=='football':
                datasets=[football(conn,root,version,cutoff)]
            elif args.scope=='study':
                datasets=study_inventory(conn,root,version,cutoff)
            elif args.scope=='books':
                datasets=runtime_books(conn,root,version,cutoff)
            elif args.scope=='records':
                datasets=runtime_records(conn,root,version)
            else:
                datasets=openfootball(conn,root,version)
    persist(root/f'catalogs/{args.scope}-{version}.json',json_bytes({'datasets':datasets}))
    print(json.dumps(datasets,sort_keys=True))


if __name__=='__main__':
    main()
