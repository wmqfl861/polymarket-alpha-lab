"""Receive one authorised calendar package through Alpha's existing shared-history publisher."""
from base64 import b64encode
from contextlib import redirect_stdout
from datetime import UTC, datetime
import fcntl
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

from tools.historical_replay.approved_calendar_evidence import OPENLIGADB_ELEVEN_ANCHORS, _http_receipt, _records
from tools.historical_replay.calendar_ready import validate_package
from tools.historical_replay.openfootball_calendar_check import instant
from tools.historical_replay.shared_history_reader import HistoryReader
from tools.historical_replay.shared_openfootball_consumer import unique_keys
from tools.shared_history import bulk_publish


ROOT = Path.home() / ".local/share/pm-alpha-history-publication"
WORK = ROOT / "calendar-intake"
CONTROL = ROOT / "control"
EXCHANGE_ADAPTER = "6b8f4fbcb81cdf70ffc959f134f9d1d4f958a9de973a35fbdd92b12b900db327"
REGISTRATION_SHA256 = "95005226c86c23ed5b2629d1dbed1585603a35d4d325f9146849b9cf5fe235c0"
SHA = re.compile("[a-f0-9]{64}")
LIMIT = 2 * 1024 * 1024
ORDINARY = {"alpha": "pm-history-read", "shared": "pm-history-public-read"}

# Fixed paths under the previously registered exchange. Input selects a job by digest only.
DIRECTORY = """import hashlib,json,os,re,sys
root=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
def members(folder):
    parent=root
    try:
        for part in (folder,'v1'):
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
            if parent!=root: os.close(parent)
            parent=child
        keys=sorted(name[:-5] for name in os.listdir(parent) if re.fullmatch('[a-f0-9]{64}[.]json',name))
        if folder=='ready': return keys
        result={}
        for k in keys:
            with os.fdopen(os.open(k+'.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parent),'rb') as f: raw=f.read(32769)
            result[k]=hashlib.sha256(raw).hexdigest() if len(raw)<=32768 else None
        return result
    except FileNotFoundError:
        return [] if folder=='ready' else {}
    finally:
        if parent!=root: os.close(parent)
print(json.dumps({'ready':members('ready'),'acks':members('acks')}))
"""
ACK = """import hashlib,json,os,re,sys,tempfile
from pathlib import Path
root,key=sys.argv[1:]
assert re.fullmatch('[a-f0-9]{64}',key)
flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
fd=os.open(root,flags)
ready=os.open('ready',flags,dir_fd=fd)
v1=os.open('v1',flags,dir_fd=ready)
with os.fdopen(os.open(key+'.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=v1),'rb') as f:
    marker=f.read(65537)
assert len(marker)<=65536 and json.loads(marker)['producer_manifest_sha256']==key
raw=sys.stdin.buffer.read(32769)
a=json.loads(raw)
assert len(raw)<=32768 and a['producer_manifest_sha256']==key and a['status']=='accepted'
for part in ('acks','v1'):
    try: os.mkdir(part,0o750,dir_fd=fd)
    except FileExistsError: pass
    child=os.open(part,flags,dir_fd=fd);os.close(fd);fd=child
with tempfile.NamedTemporaryFile(dir='/proc/self/fd/'+str(fd)) as f:
    f.write(raw);f.flush();os.fchmod(f.fileno(),0o640);os.fsync(f.fileno())
    try: os.link(Path(f.name).name,key+'.json',src_dir_fd=fd,dst_dir_fd=fd)
    except FileExistsError: pass
    os.fsync(fd)
with os.fdopen(os.open(key+'.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd),'rb') as f: assert f.read(32769)==raw
print(hashlib.sha256(raw).hexdigest())
"""


def wire(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def load(raw):
    return json.loads(raw, object_pairs_hook=unique_keys)


def check(value, reason):
    if not value:
        raise ValueError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def exchange_tool():
    check(digest((CONTROL / "receive_peer.py").read_bytes()) == EXCHANGE_ADAPTER, "exchange_adapter_changed")
    sys.path.insert(0, str(CONTROL))
    import receive_peer
    check(Path(receive_peer.__file__).resolve() == (CONTROL / "receive_peer.py").resolve(), "wrong_exchange_adapter")
    return receive_peer


def exchange_target():
    route = CONTROL / "calendar-exchange-route.sha256"
    check(route.is_file(), "exchange_route_unregistered")
    expected = route.read_text(encoding="ascii").strip()
    check(SHA.fullmatch(expected), "invalid_exchange_route_registration")
    result = subprocess.run(["hc", "machine", "ls", "--json"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    check(result.returncode == 0, "registered_exchange_machine_unavailable")
    matches = []
    for machine in load(result.stdout)["machines"]:
        name = machine.get("name")
        if machine.get("temporary") is False and isinstance(name, str) and digest(name.encode()) == expected:
            matches.append(name)
    check(len(matches) == 1, "registered_exchange_machine_unavailable")
    return matches[0]


def remote(target, exchange, program, *args, payload=None):
    cmd = ["hc", "exec", "--on", target, "--timeout", "20"]
    if payload is not None:
        cmd.append("--stdin")
    cmd.extend(["python3", "-c", program, exchange.REMOTE_ROOT, *args])
    result = subprocess.run(cmd, input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25)
    check(result.returncode == 0, "exchange_operation_unavailable")
    return result.stdout.strip()


def read_package(exchange, target, key):
    marker_raw = exchange.fetch(target, f"ready/v1/{key}.json", limit=65536)
    marker = load(marker_raw)
    base = f"packages/v1/{key}"
    check(marker.get("producer_manifest_sha256") == key and
          marker.get("producer_manifest_relative_path") == base + "/history-manifest.json", "unbound_ready")
    manifest_raw = exchange.fetch(target, base + "/history-manifest.json", limit=65536)
    check(digest(manifest_raw) == key and len(manifest_raw) == marker["producer_manifest_bytes"], "unbound_manifest")
    items = load(manifest_raw)["items"]
    check(isinstance(items, list) and 1 <= len(items) <= 2, "calendar_member_count")
    members = {}
    for item in items:
        h = item["sha256"]
        check(isinstance(h, str) and SHA.fullmatch(h) and item["body_path"] == f"bodies/{h}.bin"
              and type(item["bytes"]) is int and 0 < item["bytes"] <= LIMIT, "calendar_body_metadata")
        raw = exchange.fetch(target, base + "/" + item["body_path"], size=item["bytes"], limit=LIMIT)
        check(digest(raw) == h and item["source_path"] not in members, "calendar_body_mismatch")
        members[item["source_path"]] = raw
    validate_package(marker_raw, manifest_raw, members)
    return marker, marker_raw, manifest_raw, members


def center_entry(catalog, anchor):
    rows = [r for r in catalog if r["dataset_id"] == anchor["dataset_id"] and r["version"] == anchor["version"]]
    check(len(rows) == 1 and rows[0]["audience"] == "shared" and rows[0]["publisher"] == "polymarket861"
          and all(rows[0][k] == anchor[k] for k in ("batch_id", "manifest_sha256")), "center_anchor_mismatch")
    if "published_at" in anchor:
        check(instant(rows[0]["published_at"]) == instant(anchor["published_at"]), "center_clock_mismatch")
    return rows[0]


def original(reader, catalog, anchor):
    center_entry(catalog, anchor)
    manifest = reader.manifest(anchor["dataset_id"], anchor["version"], anchor["manifest_sha256"])
    matches = [m for m in manifest["files"] if m["path"] == anchor["path"] and m["sha256"] == anchor["sha256"]]
    check(len(matches) == 1 and ("bytes" not in anchor or matches[0]["bytes"] == anchor["bytes"]), "center_member_mismatch")
    return reader.read(manifest, matches)[anchor["path"]]


def route_events(reader, row, route):
    manifest = reader.manifest(row["dataset_id"], row["version"], row["manifest_sha256"])
    observations = [m for m in manifest["files"] if m["path"].startswith("observations/openligadb/")]
    events = []
    originals = reader.read(manifest, observations) if observations else {}
    for member in observations:
        for event in load(originals[member["path"]])["events"]:
            if event.get("source_path") == route:
                direct = [m for m in manifest["files"] if m.get("receipt_id") == event.get("publisher_receipt_id")]
                check(len(direct) <= 1, "ambiguous_center_source_receipt")
                parent = direct[0] if direct else member
                events.append({**event, "center_receipt_id": parent.get("receipt_id"), "center_source": row.get("source")})
    for anchor in OPENLIGADB_ELEVEN_ANCHORS:
        if (anchor.dataset != row["dataset_id"] or anchor.version != row["version"]
                or not anchor.http_receipt_path.startswith("receipts/season-") or not anchor.path.endswith("/" + route + ".json")):
            continue
        check((anchor.manifest_sha256, anchor.batch_id, instant(anchor.center_published_at)) ==
              (row["manifest_sha256"], row["batch_id"], instant(row["published_at"])), "legacy_calendar_anchor_mismatch")
        pair = {m["path"]: m for m in manifest["files"] if m["path"] in (anchor.path, anchor.http_receipt_path)}
        check(len(pair) == 2 and pair[anchor.path]["sha256"] == anchor.path.split("/")[1]
              and pair[anchor.http_receipt_path]["sha256"] == Path(anchor.http_receipt_path).stem,
              "legacy_calendar_evidence_incomplete")
        raw = reader.read(manifest, list(pair.values()))
        check(set(raw) == set(pair) and all(digest(raw[p]) == m["sha256"] and len(raw[p]) == m["bytes"] for p, m in pair.items()),
              "legacy_calendar_evidence_incomplete")
        proof = _http_receipt(raw[anchor.http_receipt_path], anchor, pair[anchor.path], instant(row["published_at"]))
        check(isinstance(proof.get("http_event_receipt_id"), str), "legacy_calendar_evidence_incomplete")
        events.append({"source_path": route, "publisher_receipt_id": proof["http_event_receipt_id"],
                       "publisher_received_at": proof["http_received_at"], "center_receipt_id": pair[anchor.path].get("receipt_id"),
                       "center_source": row.get("source")})
    return events


def verify_sources(reader, catalog, marker, members):
    check(bool(original(reader, catalog, marker["rights_basis"])), "source_notice_missing")
    center_entry(catalog, marker["previous_center_anchor"])
    index, = [load(b) for p, b in members.items() if p.startswith("observations/")]
    event, = index["events"]
    check(instant(event["request_started_at"]) <= instant(event["publisher_received_at"]) <= datetime.now(UTC),
          "event_outside_observed_time")
    route = marker["source_path"]
    history = [r for r in catalog if r["dataset_id"] == marker["dataset_id"] and r["audience"] == "shared"
               and r["publisher"] == "polymarket861"]
    # The center anchor can belong to a different route. Resolve the latest actual observation on this route.
    prior_id = marker["previous_source_receipt_id"]
    latest = None
    for row in sorted(history, key=lambda r: r["batch_id"], reverse=True):
        events = route_events(reader, row, route)
        if events:
            latest = max(events, key=lambda e: instant(e["publisher_received_at"]))
            check(sum(instant(e["publisher_received_at"]) == instant(latest["publisher_received_at"])
                      for e in events) == 1, "ambiguous_route_predecessor")
            break
    check((latest is None and prior_id is None) or (latest is not None and prior_id is not None
          and latest.get("publisher_receipt_id") == prior_id
          and instant(latest["publisher_received_at"]) == instant(event["previous_observation"]["publisher_received_at"])
          and instant(latest["publisher_received_at"]) < instant(event["request_started_at"])), "route_predecessor_mismatch")
    body = marker["body"]
    raw = original(reader, catalog, body) if body["mode"] == "existing_center_member" else members[body["path"]]
    round_number = int(route.rsplit("/", 1)[-1]) if marker["league"] == "epl" else None
    _records(raw, SimpleNamespace(source="openligadb", league=marker["league"], round_number=round_number))
    games = load(raw)
    check(isinstance(games, list) and bool(games) and all(isinstance(g, dict) and type(g.get("matchID")) is int
          and type(g.get("matchIsFinished")) is bool for g in games)
          and len({g["matchID"] for g in games}) == len(games), "invalid_calendar_original")
    if marker["league"] in {"bun", "ere"}:
        check(len(games) == 306, "incomplete_2026_season")
    return latest


def stage(exchange, registration, marker, ready_raw, manifest_raw, members, job, *, previous=None, published=None):
    key, dataset, version = (marker[k] for k in ("producer_manifest_sha256", "dataset_id", "version"))
    registration = registration[dataset]
    check(registration["audience"] == "shared" and registration["publisher"] == "polymarket861", "wrong_registration")
    existing = {m["path"]: m for m in published["files"]} if published is not None else {}
    files = []
    for item in load(manifest_raw)["items"]:
        path, h = item["source_path"], item["sha256"]
        raw = members[path]
        exchange.put_once(job / "blobs" / h, raw)
        receipt = item.get("publisher_receipt_id") or "exchange-item/v1/" + digest(wire([marker["producer"], key, path, h]))
        # The source's preceding HTTP observation may live in a historical center index member.
        # Published versions always keep their original bytes, including their original metadata.
        supersedes = None
        if published is not None:
            supersedes = existing[path]["supersedes_receipt_id"]
        elif item.get("supersedes_receipt_id") is not None:
            check(previous and previous["publisher_receipt_id"] == item["supersedes_receipt_id"]
                  and previous.get("center_source") == registration["source"]
                  and isinstance(previous.get("center_receipt_id"), str) and previous["center_receipt_id"],
                  "center_predecessor_evidence_incomplete")
            supersedes = previous["center_receipt_id"]
        files.append({"path": path, "bytes": len(raw), "sha256": h, "receipt_id": receipt,
                      "publisher_received_at": item["publisher_received_at"], "source_published_at": item["source_published_at"],
                      "supersedes_receipt_id": supersedes})
    center_manifest = {"format": "shared-history-v1", "dataset_id": dataset, "version": version,
                       "producer_manifest_sha256": key, "producer_manifest_b64": b64encode(manifest_raw).decode(),
                       "producer_ready_sha256": digest(ready_raw), "producer_ready_b64": b64encode(ready_raw).decode(),
                       "files": files}
    raw = wire(center_manifest)
    path = f"manifests/{dataset}/{version}.json"
    exchange.put_once(job / path, raw)
    blobs = {m["sha256"]: m["bytes"] for m in files}
    row = {**registration, "dataset_id": dataset, "version": version, "manifest": path, "manifest_sha256": digest(raw),
           "files": len(files), "distinct_blobs": len(blobs), "distinct_bytes": sum(blobs.values())}
    catalog = job / "catalogs" / "calendar.json"
    exchange.put_once(catalog, wire({"datasets": [row]}))
    return row, catalog, center_manifest


def _ordinary_proof(role, center, fingerprint, members, verified_at):
    return wire({"reader": role, "batch_id": center["batch_id"], "manifest_sha256": fingerprint,
                 "difference_count": 0, "verified_at_utc": verified_at,
                 "members": [{"path": p, "sha256": digest(b), "bytes": len(b)} for p, b in members.items()]})


def _local_ack_complete(job, remote_digest):
    ack_path = job / "accepted.json"
    if not remote_digest or not ack_path.is_file():
        return False
    raw = ack_path.read_bytes()
    if digest(raw) != remote_digest:
        return False
    try:
        local = load(raw)
    except (ValueError, UnicodeError):
        return False
    refs = local.get("ordinary_readbacks") if isinstance(local, dict) else None
    if not isinstance(refs, list) or len(refs) != len(ORDINARY):
        return False
    for role, ref in zip(ORDINARY, refs):
        path = job / ("ordinary-" + role + ".json")
        if not isinstance(ref, dict) or not path.is_file() or digest(path.read_bytes()) != ref.get("receipt_sha256"):
            return False
    return True


def accepted(exchange, target, marker, job, expected, members, readers, *, remote_digest=None):
    key = marker["producer_manifest_sha256"]
    ack_path = job / "accepted.json"
    prior_raw = ack_path.read_bytes() if ack_path.exists() else None
    if remote_digest is not None:
        observed = exchange.fetch(target, f"acks/v1/{key}.json", limit=32768)
        check(digest(observed) == remote_digest and prior_raw in (None, observed), "existing_ack_conflict")
        prior_raw = observed
    prior = load(prior_raw) if prior_raw is not None else None
    if prior is not None:
        check(isinstance(prior, dict) and isinstance(prior.get("ordinary_readbacks"), list)
              and len(prior["ordinary_readbacks"]) == len(ORDINARY), "prior_ordinary_evidence_incomplete")
    fingerprint = digest(wire(expected))
    proofs = []
    proof_files = {}
    first = None
    for ix, role in enumerate(ORDINARY):
        reader = readers[role]
        rows = [r for r in reader.request("list")["entries"] if r["dataset_id"] == marker["dataset_id"]
                and r["version"] == marker["version"]]
        check(len(rows) == 1, "ordinary_catalog_mismatch")
        center, = rows
        check(center["manifest_sha256"] == fingerprint and center["publisher"] == marker["producer"]
              and center["audience"] == "shared" and center["file_count"] == marker["member_count"]
              and center["byte_count"] == marker["referenced_bytes"], "ordinary_catalog_mismatch")
        manifest = reader.manifest(center["dataset_id"], center["version"], fingerprint)
        check(manifest == expected and reader.read(manifest, manifest["files"]) == members, "ordinary_member_mismatch")
        check(first is None or first == center, "ordinary_readers_disagree")
        first = center
        path = job / ("ordinary-" + role + ".json")
        saved = path.read_bytes() if path.is_file() else None
        historical = prior["ordinary_readbacks"][ix] if prior is not None else None
        if prior is not None:
            check(isinstance(historical, dict) and historical.get("difference_count") == 0
                  and isinstance(historical.get("verified_at_utc"), str), "prior_ordinary_evidence_incomplete")
            verified = historical["verified_at_utc"]
        elif saved is not None:
            verified = load(saved)["verified_at_utc"]
        else:
            verified = datetime.now(UTC).isoformat()
        check(instant(center["published_at"]) <= instant(verified) <= datetime.now(UTC), "invalid_ordinary_proof_clock")
        proof = _ordinary_proof(role, center, fingerprint, members, verified)
        ref = {"verified_at_utc": verified, "difference_count": 0, "receipt_sha256": digest(proof)}
        # Recover only the original bytes committed by the producer-side ACK. A new read cannot supply an old clock.
        check(historical is None or historical == ref, "prior_ordinary_evidence_incomplete")
        check(saved is None or saved == proof, "prior_proof_conflict")
        proof_files[path] = proof
        proofs.append(ref)
    ack = {**{k: first[k] for k in ("batch_id", "manifest_sha256", "published_at", "dataset_id", "version")},
           "format": "shared-sports-ack-v1", "status": "accepted", "producer_manifest_sha256": key,
           "member_count": marker["member_count"], "total_bytes": marker["referenced_bytes"], "ordinary_readbacks": proofs}
    check(prior is None or ack == prior, "existing_ack_anchor_mismatch")
    raw = prior_raw if prior_raw is not None else wire(ack)
    check(remote(target, exchange, ACK, key, payload=raw).decode() == digest(raw), "exchange_ack_mismatch")
    for path, proof in proof_files.items():
        exchange.put_once(path, proof)
    exchange.put_once(ack_path, raw)
    return ack


def receive():
    os.umask(0o077)
    exchange = exchange_tool()
    target = exchange_target()
    readers = {role: HistoryReader(str(Path.home() / ".local/bin" / name)) for role, name in ORDINARY.items()}
    raw_registration = (CONTROL / "calendar-datasets.json").read_bytes()
    check(digest(raw_registration) == REGISTRATION_SHA256, "dataset_registration_changed")
    registration = load(raw_registration)
    with (CONTROL / "alpha-bulk.lock").open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "publisher_busy"}
        listing = load(remote(target, exchange, DIRECTORY))
        check(isinstance(listing["acks"], dict) and all(SHA.fullmatch(k) for k in (*listing["ready"], *listing["acks"])),
              "invalid_exchange_listing")
        pending = []
        for key in sorted(set(listing["ready"])):
            job = WORK / key
            if _local_ack_complete(job, listing["acks"].get(key)):
                continue
            pending.append(key)
        if not pending:
            return {"state": "no_pending", "ready_count": len(listing["ready"])}
        # Rotate past an invalid job so one source cannot starve unrelated leagues.
        def last_attempt(k):
            attempted = WORK / k / "attempt"
            return (attempted.stat().st_mtime_ns if attempted.exists() else 0, k)
        key = min(pending, key=last_attempt)
        job = WORK / key
        job.mkdir(mode=0o700, parents=True, exist_ok=True)
        (job / "attempt").touch()
        marker, ready_raw, manifest_raw, members = read_package(exchange, target, key)
        reader = readers["shared"]
        listed = reader.request("list")["entries"]
        existing = [r for r in listed if r["dataset_id"] == marker["dataset_id"] and r["version"] == marker["version"]]
        if existing:
            check(len(existing) == 1, "conflicting_version")
            saved = reader.manifest(marker["dataset_id"], marker["version"], existing[0]["manifest_sha256"])
            row, _, manifest = stage(exchange, registration, marker, ready_raw, manifest_raw, members, job, published=saved)
            check(existing[0]["manifest_sha256"] == row["manifest_sha256"], "conflicting_version")
        else:
            previous = verify_sources(reader, listed, marker, members)
            row, catalog, manifest = stage(exchange, registration, marker, ready_raw, manifest_raw, members, job, previous=previous)
            import transport
            with redirect_stdout(io.StringIO()):
                gateway = bulk_publish.Gateway(transport, 15, streams=1)
                bulk_publish.publish(gateway, catalog, row, {}, ROOT / "receipts")
        remote_digest = listing["acks"].get(key)
        check(key not in listing["acks"] or remote_digest is not None, "existing_ack_evidence_incomplete")
        receipt = accepted(exchange, target, marker, job, manifest, members, readers, remote_digest=remote_digest)
        return {"state": "accepted", "league": marker["league"], "batch_id": receipt["batch_id"],
                "version": receipt["version"], "manifest_sha256": receipt["manifest_sha256"], "member_count": receipt["member_count"]}


if __name__ == "__main__":
    try:
        outcome = receive()
    except Exception as error:
        # Bound field logs to reason codes. Transport exceptions can contain local connection metadata.
        reason = str(error) if isinstance(error, ValueError) and re.fullmatch("[a-z_]{1,100}", str(error)) else type(error).__name__
        outcome = {"state": "pending_intake_error", "reason": reason}
    print(json.dumps({"shared_calendar_intake": outcome}, sort_keys=True))
    raise SystemExit(int(outcome["state"] == "pending_intake_error"))
