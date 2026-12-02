"""Capture the four missing OPT-15 CSVs and verify all input bytes before use."""

from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.adapters.polymarket import _NoRedirect
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from polymarket_alpha_lab.public_http import PublicBodyError, read_public_body
from tools.historical_replay import epl_scores, new_five
from tools.historical_replay.football_opponent_backtest import EVIDENCE

RECEIPT = "opt15_closing_csv_receipt_v1"
RAW = "opt15_closing_csv_raw_v1"
URLS = {code: f"https://football-data.co.uk/mmz4281/2425/{code}.csv"
        for code in ("P1", "SC0", "B1", "T1")}
REGISTER = EVIDENCE.parent / "opt15"
CALENDAR_PUBLICATION = ("alpha-research-fotmob", "20261201T234000Z-r2",
                        "f902f920e7296b117f3e1d8e8fc80d06ac25bfb79b7c346882f1404c0b66eb2f")
ODDS_RECEIPTS = ("alpha-research-football-data", "20261201T234000Z-r2",
                 "29d29bade43b09e67d81efafdd13419a29e9f51cfe5ddfb4fd3f6d8d14b87bb7")


def seasons(league):
    return ("2023", "2024") if league == "nor" else ("2023/2024", "2024/2025")


def previous_sources():
    old = json.loads((EVIDENCE / "sources.json").read_bytes())
    keys = [new_five.calendar_name(league, season)
            for league in new_five.LEAGUES for season in seasons(league)]
    return {key: old[key] for key in [*keys, "csv-NOR"]}


def receipt_metadata(conn, digest, *, content=None):
    if content is None:
        row = snapshots.read_snapshot(conn, digest)
        content = row["content"] if row is not None else None
    if content is None or sha256(content).hexdigest() != digest:
        raise ValueError("Unverified research receipt")
    msg = json.loads(content)
    return {
        "url": msg["url"] if "url" in msg else msg["request"]["url"],
        "received_at": msg.get("received_utc") or msg["received_at"],
        "receipt_sha256": digest,
        "sha256": msg.get("body_sha256"),
        "bytes": msg.get("byte_length"),
        "status": msg.get("status", 200),
    }


def read_original(conn, entry, *, central_body=None, central_receipt=None):
    meta = receipt_metadata(conn, entry["receipt_sha256"], content=central_receipt)
    # Old successful calendar receipts omit the length; the bound raw row includes it.
    if (meta["status"] != 200 or not meta["sha256"]
            or any(meta[k] != entry[k] for k in ("url", "sha256"))
            or datetime.fromisoformat(meta["received_at"]) != datetime.fromisoformat(entry["received_at"])
            or meta["bytes"] not in (None, entry["bytes"])):
        raise ValueError("Research receipt does not match source manifest")
    body = central_body
    if body is None:
        row = snapshots.read_snapshot(conn, entry["sha256"])
        if row is None or row["byte_length"] != entry["bytes"]:
            raise ValueError("Research source length mismatch")
        body = row["content"]
    if len(body) != entry["bytes"]:
        raise ValueError("Research source length mismatch")
    if sha256(body).hexdigest() != entry["sha256"]:
        raise ValueError("Research source digest mismatch")
    return body, datetime.fromisoformat(meta["received_at"])


def _center_members(reader, publication, required):
    manifest = reader.manifest(*publication)
    index = {member["path"]: member for member in manifest["files"]}
    selected = {}
    for key, (path, identity, digest, received) in required.items():
        member = index.get(path)
        if (not member or member["receipt_id"] != identity or member["sha256"] != digest
                or not member["publisher_received_at"]
                or datetime.fromisoformat(member["publisher_received_at"]) != datetime.fromisoformat(received)):
            raise ValueError(f"Center lacks the registered development source {path}")
        selected[key] = member
    contents = reader.read(manifest, selected.values())
    return {key: contents[member["path"]] for key, member in selected.items()}


def center_originals(reader, csv_entries, calendar_entries):
    odds = epl_scores.central_season_bytes(reader, csv_entries)
    odds_receipts = {}
    for key, source in csv_entries.items():
        digest = source["receipt_sha256"]
        odds_receipts[key] = (f"{RECEIPT}/{digest}.bin", f"research/snapshot/{digest}", digest, source["received_at"])
    receipts = _center_members(reader, ODDS_RECEIPTS, odds_receipts)
    originals = {key: read_original(None, source, central_body=odds[key], central_receipt=receipts[key])
                 for key, source in csv_entries.items()}
    requests = {}
    for key, source in calendar_entries.items():
        digest, stamp = source["receipt_sha256"], source["received_at"]
        requests[key, "receipt"] = (f"http-receipt/{digest}.json", f"research/receipt/{digest}", digest, stamp)
        requests[key, "body"] = (f"http-body/{digest}.bin", f"research/response/{digest}", source["sha256"], stamp)
    wires = _center_members(reader, CALENDAR_PUBLICATION, requests)
    for key, source in calendar_entries.items():
        originals[key] = read_original(None, source, central_body=wires[key, "body"], central_receipt=wires[key, "receipt"])
    return originals


def _prior_receipt(conn, url):
    with conn.transaction():
        row = conn.execute(
            "SELECT content_sha256 FROM papersim.snapshots WHERE kind=%s AND source=%s "
            "ORDER BY fetched_at, content_sha256 LIMIT 1", (RECEIPT, url)).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT content_sha256 FROM papersim.snapshots "
                "WHERE kind='football_retrospective_reception' AND "
                "convert_from(content,'UTF8')::jsonb->>'url'=%s "
                "ORDER BY fetched_at, content_sha256 LIMIT 1", (url,)).fetchone()
        return receipt_metadata(conn, row[0]) if row else None


def register_csv(conn, url):
    if url not in URLS.values():
        raise ValueError("Unregistered Football-Data URL")
    old = _prior_receipt(conn, url)
    if old:
        return old
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, headers={"Accept": "text/csv,*/*;q=0.5", "Accept-Encoding": "identity",
                                    "User-Agent": "polymarket-alpha-lab/OPT-15 research"})
    started = datetime.now(UTC)
    try:
        response = opener.open(request, timeout=20)
    except HTTPError as error:
        response = error
    with response:
        if response.geturl() != url:
            raise ValueError("Unregistered redirect")
        status = response.status
        try:
            raw = read_public_body(response, 4 * 1024 * 1024)
        except PublicBodyError:
            if status == 200:
                raise
            raw = b""
    received = datetime.now(UTC)
    with conn.transaction():
        digest = None
        if raw:
            digest = snapshots.register_snapshot(conn, snapshots.SnapshotRegistration(
                raw, RAW, url, received))["content_sha256"]
        rec = {"url": url, "requested_at": started.isoformat(), "received_at": received.isoformat(),
               "body_sha256": digest, "byte_length": len(raw), "status": status}
        receipt = snapshots.register_snapshot(conn, snapshots.SnapshotRegistration(
            new_five.canon(rec), RECEIPT, url, received))
        return receipt_metadata(conn, receipt["content_sha256"])


def collect(root):
    manifest = previous_sources()
    with closing(connect_managed(root)) as conn:
        # A previous rejection at the publisher stops requests on every invocation.
        for url in URLS.values():
            old = _prior_receipt(conn, url)
            if old and old["status"] != 200:
                raise RuntimeError(f"Publisher stopped: HTTP {old['status']} receipt {old['receipt_sha256']}")
        for code, url in URLS.items():
            meta = register_csv(conn, url)
            if meta["status"] != 200:
                raise RuntimeError(f"Publisher stopped: HTTP {meta['status']} receipt {meta['receipt_sha256']}")
            manifest["csv-" + code] = meta
        for entry in manifest.values():
            read_original(conn, entry)
    return manifest
