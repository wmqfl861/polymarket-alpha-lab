"""Read each registered SHA in the existing research archive and compare its original bytes."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from polymarket_alpha_lab.papersim.snapshots import read_snapshot
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def check_event_literals(body, expected):
    """Extract just the original top-level value tokens, preserving their source spelling and whitespace."""
    text = body.decode("utf-8")
    decoder = json.JSONDecoder()
    def skip(index):
        while index < len(text) and text[index] in " \t\n\r":
            index += 1
        return index
    index = skip(0)
    if text[index] != "{":
        raise ValueError("event response is not an object")
    index = skip(index + 1)
    values = {}
    while text[index] != "}":
        name, index = decoder.raw_decode(text, index)
        index = skip(index)
        if text[index] != ":":
            raise ValueError("event object key missing separator")
        start = skip(index + 1)
        _, index = decoder.raw_decode(text, start)
        if name in expected:
            if name in values:
                raise ValueError("repeated event identity field")
            values[name] = sha256(text[start:index].encode("utf-8")).hexdigest()
        index = skip(index)
        if text[index] == "}":
            break
        if text[index] != ",":
            raise ValueError("event response object missing separator")
        index = skip(index + 1)
    if skip(index + 1) != len(text) or values != expected:
        raise ValueError("source response differs from registered event field bytes")


def confirm_recaptures(conn, manifest, receipt):
    matches = {r["gamma_event"]["body_sha256"]: r for r in manifest["links"]}
    confirmed = []
    for recapture in receipt["whole_event_recaptures"]:
        game = matches.pop(recapture["original_response_sha256"])
        original = game["gamma_event"]
        body_sha, receipt_sha = recapture["readback_response_sha256"], recapture["readback_receipt_sha256"]
        def read(sha):
            row = read_snapshot(conn, sha)
            if row is None:
                raise ValueError("recaptured original or acquisition receipt missing")
            body = bytes(row["content"])
            if row["byte_length"] != len(body) or sha256(body).hexdigest() != sha:
                raise ValueError("recapture bytes differ from the managed reference")
            return body
        fields = {k: v["value_sha256"] for k, v in game["gamma_field_bytes"].items()}
        raw, meta = read(body_sha), json.loads(read(receipt_sha))
        check_event_literals(raw, fields)
        same = body_sha == original["body_sha256"] and len(raw) == original["body_bytes"]
        if (meta["request"] != {"url": original["url"], "method": "GET", "body": None}
                or recapture["public_event_id"] != str(json.loads(raw)["id"]) or recapture["league"] != game["league"]
                or meta["body_sha256"] != body_sha or len(raw) != recapture["readback_response_bytes"]
                or meta["received_at"] != recapture["readback_collected_utc"]
                or meta["requested_at"] != recapture["readback_requested_utc"]
                or original["received_utc"] != recapture["original_collected_utc"]
                or datetime.fromisoformat(meta["requested_at"]) <= datetime.fromisoformat(original["received_utc"])
                or datetime.fromisoformat(meta["received_at"]) < datetime.fromisoformat(meta["requested_at"])
                or recapture["changed_identity_fields"] or sorted(fields) != recapture["unchanged_identity_fields"]
                or same != recapture["whole_response_byte_identical"]):
            raise ValueError("recapture differs from its original acquisition receipt")
        confirmed.append(same)
    if matches:
        raise ValueError("a registered event has no recapture receipt")
    return {"verified_full_bodies_and_receipts": len(confirmed), "matching_historical_event_bodies": sum(confirmed),
            "matching_historical_identity_fields": len(confirmed) * 5}


def custody(managed_root):
    folder = Path(__file__).resolve().parent
    manifest_bytes = (folder / "manifest.json").read_bytes()
    manifest_sha = sha256(manifest_bytes).hexdigest()
    if manifest_sha != "e1293d25f6ae2c0e8cd7ea0e95b50ff24faf26cf74dd10d869cca7a15e2b5668":
        raise ValueError("registration manifest differs from the published file")
    manifest = json.loads(manifest_bytes)
    roles = defaultdict(list)
    acquisitions = defaultdict(list)
    entire_events = {}
    def original(sha, kind, source, received):
        acquisitions[sha].append((datetime.fromisoformat(received), kind, source))
    for cup, calendar in manifest["leagues"].items():
        roles[calendar["sha256"]].append(f"FotMob full calendar response: {cup}")
        roles[calendar["receipt_sha256"]].append(f"collector receipt: {cup}")
    for record in manifest["links"]:
        fixture = record["fotmob_fixture_id"]
        for side, directory in record["catalogue"].items():
            for page in ("first", "last"):
                ref = directory[page]
                roles[ref["body_sha256"]].append(f"Gamma full directory response: {fixture}/{side}/{page}")
                original(ref["body_sha256"], "soccer-cup-directory-original", ref["url"], ref["received_utc"])
        if extra := record.get("companion_directory"):
            roles[extra["sha256"]].append(f"Gamma full directory response: {fixture}/domestic/first")
            roles[extra["terminal"]["sha256"]].append(f"Gamma full directory response: {fixture}/domestic/last")
            for ref in (extra, extra["terminal"]):
                original(ref["sha256"], "soccer-cup-directory-original", ref["url"], ref["received"])
        for name, field in record["gamma_field_bytes"].items():
            roles[field["value_sha256"]].append(f"Gamma event field literal: {fixture}/{name}")
            event = record["gamma_event"]
            original(field["value_sha256"], "soccer-cup-event-field", event["url"] + "#" + name, event["received_utc"])
        full = record["gamma_event"]
        roles[full["body_sha256"]].append(f"Gamma full event response digest: {fixture}")
        entire_events[full["body_sha256"]] = (full["body_bytes"], {
            k: v["value_sha256"] for k, v in record["gamma_field_bytes"].items()})

    bundle = folder / "originals.zip"
    if sha256(bundle.read_bytes()).hexdigest() != manifest["archive_sha256"]:
        raise ValueError("archive digest mismatch")
    rows = []
    with ZipFile(bundle) as archive, closing(connect_managed(managed_root)) as conn:
        members = archive.namelist()
        expected = {h + ".json" for h, uses in roles.items() if not uses[0].startswith("Gamma full event response digest")}
        if set(members) != expected or len(members) != len(expected):
            raise ValueError("archive members differ from cited objects")
        conn.read_only = True
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            checked_at = conn.execute("SELECT transaction_timestamp()").fetchone()[0]
            for digest, uses in sorted(roles.items()):
                member = digest + ".json"
                wire = archive.read(member) if member in expected else None
                if wire is not None and sha256(wire).hexdigest() != digest:
                    raise ValueError("archive member digest mismatch")
                stored = read_snapshot(conn, digest)
                length = received = None
                if stored is not None:
                    content = bytes(stored["content"])
                    length = len(content)
                    if (stored["byte_length"] != length or stored["content_sha256"] != digest
                            or sha256(content).hexdigest() != digest or (wire is not None and wire != content)):
                        raise ValueError("research snapshot differs from its registered bytes")
                    received = stored["fetched_at"].astimezone(UTC).isoformat()
                    if digest in entire_events:
                        reported_length, fields = entire_events[digest]
                        if length != reported_length:
                            raise ValueError("whole Gamma event length differs from original receipt")
                        check_event_literals(content, fields)
                    if digest in acquisitions and (
                            stored["fetched_at"], stored["kind"], stored["source"]) != min(acquisitions[digest]):
                        raise ValueError("stored time, type or provenance differs from the original acquisition")
                rows.append({"sha256": digest, "uses": uses, "in_release_archive": wire is not None,
                             "archive_bytes": len(wire) if wire is not None else None, "managed_bytes": length,
                             "managed_fetched_at_utc": received})
                if digest in entire_events:
                    rows[-1]["event_field_hashes_verified_from_whole_response"] = 5 if stored is not None else None
            manifest_row = read_snapshot(conn, manifest_sha)
            if manifest_row is not None and (
                    bytes(manifest_row["content"]) != manifest_bytes or manifest_row["byte_length"] != len(manifest_bytes)
                    or manifest_row["fetched_at"] != datetime.fromisoformat(manifest["registered_utc"])
                    or manifest_row["kind"] != "soccer-cup-identity-manifest"
                    or manifest_row["source"] != "research/cup-club-identities/ea025bc1/manifest.json"):
                raise ValueError("stored immutable acquisition manifest or its provenance differs")
            recaptures = confirm_recaptures(conn, manifest, json.loads((folder / "custody.json").read_bytes()))
    by_kind = defaultdict(Counter)
    for row in rows:
        kinds = {use.partition(":")[0] for use in row["uses"]}
        if len(kinds) != 1:
            raise ValueError("object cited under incompatible kinds")
        group = by_kind[kinds.pop()]
        group["distinct_sha256"] += 1
        group["in_release_archive"] += int(row["in_release_archive"])
        group["in_managed_store"] += int(row["managed_bytes"] is not None)
    return {"transaction_utc": checked_at.astimezone(UTC).isoformat(),
            "archive_sha256": manifest["archive_sha256"], "manifest_sha256": manifest_sha,
            "acquisition_manifest_in_managed_store": manifest_row is not None,
            "recaptures": recaptures, "groups": dict(by_kind), "objects": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("managed_root", type=Path, help="Existing research checkout with managed database binding")
    parser.add_argument("--require-synced", action="store_true", help="Require the forty originals plus acquisition manifest")
    args = parser.parse_args()
    result = custody(args.managed_root)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if args.require_synced and (not result["acquisition_manifest_in_managed_store"]
                                or any(r["in_release_archive"] and r["managed_bytes"] is None for r in result["objects"])):
        raise SystemExit("research evidence import is incomplete")
