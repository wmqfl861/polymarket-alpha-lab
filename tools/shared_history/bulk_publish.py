"""Publish approved shared-history catalogs using a bound SQL client and resumable SSH staging."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from tools.historical_replay.shared_history_reader import HistoryReader
from tools.shared_history.increment_chain import COVERAGE, SOURCES, check_lower, incremental_dataset, published_predecessor

CHUNK = 8 * 1024 * 1024
GROUP = 64 * 1024 * 1024
ITEMS = 3000
# Identifier used by earlier catalog runners. Reuse itself is proved by the bound writer.
PILOT = '8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b'
HEX = re.compile('[0-9a-f]{64}')
SERVER = Path(__file__).with_name('stage-bulk.cjs')


def checked(test, message):
    if not test:
        raise ValueError(message)


def quote(value):
    return "'" + value.replace("'", "''") + "'"


def json_bytes(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def progress(**values):
    print(json.dumps(dict(at=datetime.now(UTC).isoformat(),**values),sort_keys=True),flush=True)


def dataset_manifest(catalog, row):
    root=catalog.parent.parent.resolve()
    path=(root/row['manifest']).resolve()
    checked(path.is_relative_to(root/'manifests'), 'manifest outside approved directory')
    raw=path.read_bytes()
    checked(sha256(raw).hexdigest()==row['manifest_sha256'],'wrong catalog manifest digest')
    manifest=json.loads(raw)
    checked((manifest['format'],manifest['dataset_id'],manifest['version'])==
            ('shared-history-v1',row['dataset_id'],row['version']),'unexpected version or manifest')
    paths=set()
    for f in manifest['files']:
        p=f['path']
        checked(isinstance(p,str) and p not in paths and not p.startswith('/') and
                not (set(p.split('/')) & {'','.','..'}) and '\\' not in p and chr(0) not in p and
                isinstance(f['sha256'],str) and HEX.fullmatch(f['sha256']) and
                type(f['bytes']) is int and 0 <= f['bytes'] <= 512*1024*1024,'invalid manifest member')
        paths.add(p)
    return root,raw,manifest['files']


def groups(members,known):
    """Advance once per path and pack each previously unproved digest once per group."""
    current=[]
    seen=set()
    size=0
    for member in members:
        h=member['sha256']
        extra=0 if h in seen or h in known else member['bytes']
        if current and (size+extra>GROUP or len(current)>=ITEMS):
            yield current
            current=[]
            seen=set()
            size=0
            extra=0 if h in known else member['bytes']
        current.append(member)
        seen.add(h)
        size+=extra
    if current:
        yield current


class Gateway:
    def __init__(self,transport,compression,streams=1):
        checked(streams in (1, 2, 3), "use one to three independent staging streams")
        self.t=transport
        self.compression=compression
        self.streams=streams
        self.measured=False
        self.uploaded=0
        self.prepare_seconds=0.
        self.network_seconds=0.
        code=SERVER.read_bytes()
        h=sha256(code).hexdigest()
        self.receiver=str(PureWindowsPath(transport.REMOTE).with_name('stage-bulk-'+h[:16]+'.cjs')).replace('\\','/')
        js=("const f=require('fs'),c=require('crypto'),p=process.argv[1],b=f.readFileSync(0);"
            "try{f.writeFileSync(p,b,{flag:'wx'})}catch(e){if(e.code!=='EEXIST')throw e}"
            "const g=c.createHash('sha256').update(f.readFileSync(p)).digest('hex');process.stdout.write(g)")
        actual=self.t.run_ssh('node -e "'+js+'" "'+self.receiver+'"',code).decode()
        checked(actual==h,'remote staging client does not match local pinned bytes')

    def rpc(self,action,group,data=b'',timeout=1200):
        command='node "'+self.receiver+'" '+action+' '+group
        return json.loads(self.t.run_ssh(command,data,timeout=timeout))

    def sql(self,stmt):
        return self.t.sql(stmt,'writer').decode().splitlines()

    @staticmethod
    def frame_packet(prefix, indexes, compressed):
        packet = bytearray(prefix)
        for index in indexes:
            block = compressed[index].read_bytes()
            packet.extend(struct.pack(">II", index, len(block)))
            packet.extend(block)
        return packet

    def send_parts(self, group, prefix, indexes, compressed):
        packet = self.frame_packet(prefix, indexes, compressed)
        reply = self.rpc("put", group, packet)
        checked(reply.get("received") == indexes, "unconfirmed staging frames")
        return len(packet)

    def send_missing(self, directory, group, prefix, missing):
        def compress(index):
            destination = directory / (str(index) + ".zst")
            if not destination.exists():
                subprocess.run(["zstd", "--quiet", "--no-progress", "-T2", f"-{self.compression}",
                                str(directory / str(index)), "-o", str(destination)],
                               check=True, stdin=subprocess.DEVNULL)
            return destination

        with ThreadPoolExecutor(max_workers=2) as pool:
            compressed = dict(zip(missing, pool.map(compress, missing)))
        volume = sum(path.stat().st_size for path in compressed.values())
        if self.streams == 1 or len(missing) <= 1 or volume < 1 << 20:
            packet = self.frame_packet(prefix, missing, compressed)
            reply = self.rpc("push", group, packet)
            checked(reply.get("ready") and reply.get("sha256") == group, "stage did not acknowledge bundle")
            self.uploaded += len(packet)
            return

        # Compare transfers of disjoint real parts once. The receiver's durable status
        # also proves exactly which part a second transport connection can leave out.
        measure = not self.measured and len(missing) >= self.streams + 1
        if measure:
            first = max(missing, key=lambda i: compressed[i].stat().st_size)
            started = time.monotonic()
            single_bytes = self.send_parts(group, prefix, [first], compressed)
            single_seconds = time.monotonic() - started
            self.uploaded += single_bytes
            expected = [i for i in missing if i != first]
            state = self.rpc("status", group, prefix)
            checked(state == {"ready": False, "missing": expected}, "receiver lost a confirmed part")
            missing = expected

        stripes = [[] for _ in range(min(self.streams, len(missing)))]
        sizes = [0] * len(stripes)
        for index in sorted(missing, key=lambda i: compressed[i].stat().st_size, reverse=True):
            stripe = sizes.index(min(sizes))
            stripes[stripe].append(index)
            sizes[stripe] += compressed[index].stat().st_size
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(stripes)) as pool:
            futures = [pool.submit(self.send_parts, group, prefix, stripe, compressed) for stripe in stripes]
            parallel_bytes = sum(future.result() for future in futures)
        parallel_seconds = time.monotonic() - started
        self.uploaded += parallel_bytes
        if measure:
            single_rate = single_bytes / single_seconds
            parallel_rate = parallel_bytes / parallel_seconds
            self.measured = True
            if parallel_rate < 1.15 * single_rate:
                self.streams = 1
            progress(group_sha256=group, confirmed_before_resume=first, resumed_frame_indices=missing,
                     single_bytes=single_bytes, single_seconds=round(single_seconds, 3),
                     parallel_streams=len(stripes), parallel_bytes=parallel_bytes,
                     parallel_seconds=round(parallel_seconds, 3), selected_streams=self.streams)

        result = self.rpc("push", group, prefix)
        checked(result.get("ready") and result.get("sha256") == group, "stage did not acknowledge bundle")
        self.uploaded += len(prefix)

    @contextmanager
    def stage(self, files):
        """Stage raw unique content; command line and SQL carry no body bytes."""
        before=time.monotonic()
        with TemporaryDirectory(prefix='sports-history-bulk-') as temp:
            directory=Path(temp)
            chunks=[]
            block=bytearray()
            total=sha256()
            def finish_chunk():
                i=len(chunks)
                source=bytes(block)
                total.update(source)
                chunks.append({'sha256':sha256(source).hexdigest(),'bytes':len(source)})
                # Compression starts only after the recipient reports which chunks are missing.
                (directory/str(i)).write_bytes(source)
                block.clear()
            for source, expected, expected_bytes in files:
                observed=sha256()
                size=0
                with source.open('rb') as f:
                    while raw:=f.read(CHUNK-len(block)):
                        observed.update(raw)
                        size+=len(raw)
                        block.extend(raw)
                        if len(block)==CHUNK:
                            finish_chunk()
                checked(observed.hexdigest()==expected and size==expected_bytes,'local body does not match manifest')
            if block or not chunks:
                finish_chunk()
            group=total.hexdigest()
            header=json_bytes({'group':group,'parts':chunks})
            prefix=struct.pack('>I',len(header))+header
            self.prepare_seconds+=time.monotonic()-before
            for attempt in range(5):
                try:
                    start=time.monotonic()
                    state=self.rpc('status',group,prefix)
                    if state.get('ready'):
                        break
                    missing=state['missing']
                    checked(isinstance(missing,list) and all(type(i) is int and 0<=i<len(chunks) for i in missing)
                            and missing==sorted(set(missing)),'invalid stage progress')
                    if len(missing) < len(chunks):
                        progress(group_sha256=group, source_bytes=sum(chunk["bytes"] for chunk in chunks),
                                 already_confirmed_indices=[i for i in range(len(chunks)) if i not in missing],
                                 remaining_indices=missing)
                    self.send_missing(directory,group,prefix,missing)
                    break
                except (RuntimeError,TimeoutError,OSError):
                    if attempt==4:
                        raise
                    time.sleep(2**attempt)
                finally:
                    self.network_seconds+=time.monotonic()-start
            yield group
            # SQL has committed before deleting the temporary chunk copies.
            for attempt in range(4):
                try:
                    checked(self.rpc('clean',group).get("clean") is True, "stage cleanup unconfirmed")
                    break
                except (RuntimeError, TimeoutError, OSError):
                    if attempt == 3:
                        raise
                    time.sleep(2**attempt)


def with_large_object(group,statement):
    # The authenticated psql client, its SQL transaction, and the chunk receiver share an OS identity.
    # Import into a transaction-local large object, consume it, then unlink before commit; rollback is atomic.
    return (r"""BEGIN;
SET LOCAL standard_conforming_strings=on;
\getenv bulk_dir LOCALAPPDATA
\set bulk_path :bulk_dir '/pm-shared-history-bulk-v1/"""+group+r"""/body.bin'
\lo_import :bulk_path
\set stage_oid :LASTOID
"""+statement+r"""
SELECT lo_unlink(:stage_oid::oid) AS removed \gset
COMMIT;
""")


def reuse_proved_members(sql_args):
    """Ask the existing rights-scoped writer to accept each member without a body."""
    # No global payload lookup. The writer returns the same "full file required"
    # for previously unseen content and for a matching digest in another private scope.
    # Quote the entire anonymous block as well as its dataset/version literals.
    block = f"""
DECLARE
    member record;
    accepted text;
BEGIN
    FOR member IN SELECT path, sha256 FROM sports_history.missing_files({sql_args}) LOOP
        BEGIN
            accepted := sports_history.put_file({sql_args}, member.path, NULL::bytea);
            IF accepted IS DISTINCT FROM member.sha256 THEN
                RAISE EXCEPTION 'Reusable member SHA-256 differs from manifest' USING ERRCODE='23514';
            END IF;
        EXCEPTION WHEN invalid_parameter_value THEN
            IF SQLERRM <> 'Full file required for this publisher and rights scope' THEN
                RAISE;
            END IF;
        END;
    END LOOP;
END
"""
    return "DO " + quote(block) + ";\n"


def stage_manifest(gateway,catalog,row,files):
    path=catalog.parent.parent/row['manifest']
    args=','.join(quote(row[k]) for k in ('dataset_id','version'))
    reg=','.join(quote(row[k]) for k in ('dataset_id','publisher','source','audience','rights_basis'))
    with gateway.stage([(path,row['manifest_sha256'],path.stat().st_size)]) as group:
        output=gateway.sql(with_large_object(group,
            f'SELECT sports_history_access.register_dataset({reg}) AS registered \\gset\n'
            f'SELECT sports_history.begin_batch({args},lo_get(:stage_oid::oid),{quote(row["manifest_sha256"])}) AS version_id \\gset\n'
            + reuse_proved_members(args)
            + f"SELECT coalesce(json_agg(path),'[]') FROM sports_history.missing_files({args});"))
    missing=set(json.loads(output[-1]))
    checked(missing<={f['path'] for f in files},'center returned unregistered paths')
    return args,missing


def put_group(gateway,root,sql_args,group,known):
    offsets={}
    byte_count=0
    inputs=[]
    values=[]
    for i,m in enumerate(group):
        h=m['sha256']
        if h in known:
            offset='NULL'
        else:
            if h not in offsets:
                offsets[h]=byte_count
                byte_count+=m['bytes']
                source=root/'blobs'/h
                checked(source.is_file() and not source.is_symlink(),'invalid staging blob')
                inputs.append((source,h,m['bytes']))
            offset=str(offsets[h])
        values.append(f"({i},{quote(m['path'])},{offset}::bigint,{m['bytes']}::integer)")
    expression='NULL::bytea' if not inputs else 'CASE WHEN off IS NULL THEN NULL::bytea ELSE lo_get(:stage_oid::oid,off,n) END'
    stmt=("WITH acknowledgements AS MATERIALIZED (SELECT ord,sports_history.put_file("+sql_args+",path,"+expression+
          ") AS hash FROM (VALUES "+','.join(values)+") AS input(ord,path,off,n) ORDER BY ord) "
          "SELECT count(*)::text||':'||encode(sha256(convert_to(string_agg(hash,'' ORDER BY ord),'UTF8')),'hex') FROM acknowledgements;")
    expected=str(len(group))+':'+sha256(''.join(m['sha256'] for m in group).encode()).hexdigest()
    if inputs:
        with gateway.stage(inputs) as g:
            lines=gateway.sql(with_large_object(g,stmt))
            checked(expected in lines,'center acknowledgement differs from sent group')
    else:
        checked(expected in gateway.sql('BEGIN;\n'+stmt+'\nCOMMIT;'),'reuse acknowledgement differs')
    return byte_count


def check_increment(catalog, rows, reader):
    increments = [row for row in rows if incremental_dataset(row['dataset_id'])]
    if not increments:
        return None
    coverage = [row for row in increments if row['dataset_id'] == COVERAGE]
    checked(len(coverage) == 1 and len(rows) == len(increments), 'increment requires a complete coverage catalog')
    cover = coverage[0]
    root, _, members = dataset_manifest(catalog, cover)
    summaries = [m for m in members if m['path'] == 'summary.json']
    checked(len(summaries) == 1, 'coverage requires one summary')
    member = summaries[0]
    body = (root / 'blobs' / member['sha256']).read_bytes()
    checked(len(body) == member['bytes'] and sha256(body).hexdigest() == member['sha256'], 'invalid coverage summary')
    summary = json.loads(body)
    after = datetime.fromisoformat(summary['after_exclusive_utc'])
    through = datetime.fromisoformat(summary['through_inclusive_utc'])
    checked(after.utcoffset() is not None and through.utcoffset() is not None and after < through,
            'invalid increment bounds')
    version = '_'.join(t.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ') for t in (after, through))
    checked(all(row['version'] == version for row in rows) and len({row['dataset_id'] for row in rows}) == len(rows),
            'mixed or repeated increment datasets')
    expected = {r['dataset_id']: r['manifest_sha256'] for r in increments if r != cover}
    checked(summary.get('data_manifests') == expected, 'increment data catalogs differ from coverage')
    prior, prev_summary = published_predecessor(reader, after, current=cover)
    checked(summary.get('predecessor') == prior, 'increment predecessor differs from published coverage')
    for source in SOURCES:
        check_lower(source, prev_summary, summary[source]['lower'])
        for boundary in ('lower', 'upper'):
            counts = summary[source][boundary]
            checked(isinstance(counts.get('inventory_sha256'), str) and HEX.fullmatch(counts['inventory_sha256'])
                    and all(type(counts.get(k)) is int and counts[k] >= 0 for k in ('rows', 'bytes')),
                    'invalid source boundary in increment coverage')
    return prior, expected


def publish(gateway,catalog,row,known,receipts, *, increment=None):
    if incremental_dataset(row['dataset_id']):
        checked(increment is not None, 'increment publication requires verified predecessor')
    root,raw,files=dataset_manifest(catalog,row)
    start=time.monotonic()
    args,missing=stage_manifest(gateway,catalog,row,files)
    audience=row['audience']
    proved=known.setdefault(audience,set())
    # The writer's scoped answer also supersedes stale caller hints (for example
    # a shared version staged by a different publisher but never published).
    proved.difference_update(f['sha256'] for f in files if f['path'] in missing)
    proved.update(f['sha256'] for f in files if f['path'] not in missing)
    progress(dataset=row['dataset_id'],pending=len(missing),files=len(files))
    done=0
    original_bytes = 0
    wire_before_originals = gateway.uploaded
    for group in groups((f for f in files if f['path'] in missing),proved):
        size=put_group(gateway,root,args,group,proved)
        original_bytes += size
        proved.update(f['sha256'] for f in group)
        done+=len(group)
        progress(dataset=row['dataset_id'],committed=done,pending=len(missing)-done,body_bytes_in_group=size,
                 compressed_bytes_acknowledged=gateway.uploaded,elapsed_s=round(time.monotonic()-start,1))
    if incremental_dataset(row['dataset_id']):
        prior, expected = increment
        siblings = expected if row['dataset_id'] == COVERAGE else {}
        batch = int(gateway.sql(f"SELECT sports_history_access.publish_increment({args},"
                                 f"{int(prior['batch_id'])},{quote(prior['manifest_sha256'])},"
                                 f"{quote(json.dumps(siblings))}::jsonb);")[-1])
    else:
        batch=int(gateway.sql(f'SELECT sports_history.publish_batch({args});')[-1])
    rec={'dataset_id':row['dataset_id'],'version':row['version'],'audience':audience,'publisher':row['publisher'],
         'manifest_sha256':row['manifest_sha256'],'files':len(files),'source_bytes':sum(f['bytes'] for f in files),
         'original_bytes_staged':original_bytes,
         'original_wire_bytes_acknowledged':gateway.uploaded-wire_before_originals,
         'batch_id':batch,'newly_sent_members':len(missing),'verified_utc':datetime.now(UTC).isoformat()}
    receipts.mkdir(parents=True,exist_ok=True)
    path=receipts/(row['manifest_sha256']+'.json')
    with TemporaryDirectory(prefix=".pending-", dir=receipts) as temp:
        complete = Path(temp) / "receipt"
        with complete.open("x") as output:
            json.dump(rec, output, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(complete, path)
        except FileExistsError:
            old=json.loads(path.read_bytes())
            checked(all(old[k]==rec[k] for k in ('batch_id','dataset_id','version','manifest_sha256','files','source_bytes')),
                    'conflicting prior publication receipt')
    progress(**rec)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--transport-dir',type=Path,required=True,help='approved local SSH and SQL binding module directory')
    parser.add_argument('--receipts',type=Path,required=True)
    parser.add_argument('--level',choices=(15,19),type=int,default=15)
    parser.add_argument('--streams',choices=(1,2,3),type=int,default=1,
                        help='compare disjoint SSH staging streams on real parts; SQL always has one writer')
    parser.add_argument('--only',action='append',help='dataset ID to publish, repeatable')
    parser.add_argument('catalogs',nargs='+',type=Path,help='explicitly approved catalog paths only')
    args=parser.parse_args()
    sys.path.insert(0,str(args.transport_dir.resolve()))
    import transport
    gateway = None
    known={}
    for catalog in args.catalogs:
        rows = json.loads(catalog.read_bytes())['datasets']
        increment = check_increment(catalog, rows, HistoryReader())
        if gateway is None:
            gateway = Gateway(transport,args.level,args.streams)
        for row in sorted(rows, key=lambda r: r['dataset_id'] == COVERAGE):
            if not args.only or row['dataset_id'] in args.only:
                publish(gateway,catalog,row,known,args.receipts,increment=increment)


if __name__=='__main__':
    main()
