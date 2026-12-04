"""Discover settled fixed-scope markets from the official sports registry and Gamma.

The catalog is replayable from persisted HTTP receipts and is independent of the
price samples. A rejected endpoint stays stopped across restarts.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from polymarket_alpha_lab.papersim import operating_sports_capture as operating
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.analysis import polymarket_public_history as http
from tools.historical_replay.new_five import LEAGUES as FIVE


def endpoint(url):
    parts = urlsplit(url)
    return parts.netloc, parts.path.split("/")[1]


def receipt_index(conn, *, cutoff=None):
    with conn.transaction(), conn.cursor(name="public_history_receipts") as cursor:
        # Stream original bodies only for legacy receipts without a recorded JSON verdict.
        cursor.itersize = 32
        cursor.execute(
            """
            WITH observations AS MATERIALIZED (
                SELECT content_sha256, content, fetched_at,
                       convert_from(content,'UTF8')::jsonb AS receipt
                  FROM papersim.snapshots WHERE kind=ANY(%s) AND starts_with(source,%s)
            )
            SELECT r.content_sha256, r.content,
                   (SELECT b.content FROM papersim.snapshots b
                     WHERE b.content_sha256 = r.receipt->>'body_sha256'
                       AND r.receipt->>'status'='200' AND NOT (r.receipt ? 'stop_reason')
                       AND NOT (r.receipt ? 'json_status'))
              FROM observations r
             WHERE (%s::timestamptz IS NULL OR (r.receipt->>'received_at')::timestamptz <= %s)
             ORDER BY fetched_at,content_sha256
            """,
            ([http.RECEIPT_KIND, http.BODYLESS_REFUSAL_KIND], http.NAMESPACE + "/receipts/", cutoff, cutoff),
        )
        receipts, rejected = {}, {}
        for digest, data, legacy_body in cursor:
            raw = bytes(data)
            if sha256(raw).hexdigest() != digest:
                raise ValueError("Public history receipt digest mismatch")
            rec = json.loads(raw)
            if (
                cutoff is not None
                and datetime.fromisoformat(rec["received_at"]) > cutoff
            ):
                continue
            url = rec["request"]["url"]
            if rec["request"]["method"] != "GET" or rec["namespace"] != http.NAMESPACE:
                raise ValueError("Inconsistent public history receipt")
            rec["receipt_sha256"] = digest
            legacy_body = bytes(legacy_body) if legacy_body is not None else None
            stop = rec.get("stop_reason") or http.response_stop(
                rec["status"], rec["response_headers"]["content_type"], legacy_body
            )
            if stop:
                rec["stop_reason"] = stop
                rejected[endpoint(url)] = rec
                continue
            verdict = rec.get("json_status")
            if verdict is None:
                if legacy_body is None or sha256(legacy_body).hexdigest() != rec["body_sha256"]:
                    raise ValueError("Public history body missing or changed")
                try:
                    json.loads(legacy_body)
                except (ValueError, RecursionError):
                    continue
            elif verdict != "valid":
                continue
            receipts.setdefault(url, rec)
    return receipts, rejected


class ArchivedReader:
    def __init__(self, conn, *, collect, cutoff=None):
        if collect and cutoff is not None:
            raise ValueError("Cannot collect against a frozen readback cutoff")
        self.conn = conn
        self.collect = collect
        self.receipts, self.rejected = receipt_index(conn, cutoff=cutoff)

    def get(self, url):
        if url in self.receipts:
            rec = self.receipts[url]
            digest = rec["body_sha256"]
            with self.conn.transaction():
                row = self.conn.execute(
                    "SELECT content FROM papersim.snapshots WHERE content_sha256=%s",
                    (digest,),
                ).fetchone()
            if row is None or sha256(bytes(row[0])).hexdigest() != digest:
                raise ValueError("Public history body missing or changed")
            return json.loads(bytes(row[0])), rec["receipt_sha256"]
        if not self.collect:
            return None, None
        key = endpoint(url)
        if key in self.rejected:
            rec = self.rejected[key]
            raise http.Rejected(
                rec["status"], {"receipt_sha256": rec["receipt_sha256"]}
            )
        try:
            got = http.fetch_and_archive(self.conn, url)
        except http.Rejected as exc:
            self.rejected[key] = {"status": exc.status, **exc.evidence}
            raise
        self.receipts[url] = {
            "body_sha256": got["body_sha256"],
            "receipt_sha256": got["receipt_sha256"],
        }
        return got["payload"], got["receipt_sha256"]


def league_tags(registry):
    tags = {}
    for league in sorted(operating.SCOPE | set(FIVE)):
        rows = [s for s in registry if s.get("sport") == league]
        if len(rows) != 1 or not str(rows[0].get("primaryTagId", "")).isdigit():
            raise ValueError(
                f"Official registry lookup ambiguous or absent for {league}"
            )
        tags[league] = str(rows[0]["primaryTagId"])
    return tags


def periods():
    # Gamma dates describe contract expiry. Inspect both open ends as well as the season.
    months = [date(2025, m, 1).isoformat() for m in range(7, 13)]
    months.extend(date(2026, m, 1).isoformat() for m in range(1, 8))
    return [*zip(months, months[1:]), (None, months[0]), (months[-1], None)]


def pages(reader, league, tag, family, first, last):
    seen = set()
    offset = 0
    while True:
        url = http.market_page_url(tag, family, offset, first, last)
        data, receipt = reader.get(url)
        if data is None:
            yield [], None
            return
        if not isinstance(data, list) or len(data) > http.MARKET_PAGE_SIZE:
            raise ValueError("Invalid Gamma catalog page")
        ids = [str(row["id"]) for row in data]
        if len(set(ids)) != len(ids) or seen.intersection(ids):
            raise ValueError(
                f"Ambiguous catalog pagination for {league} {family} at offset {offset}"
            )
        seen.update(ids)
        yield data, receipt
        if len(data) < http.MARKET_PAGE_SIZE:
            return
        offset += len(data)


def capture(conn):
    reader = ArchivedReader(conn, collect=True)
    registry, _ = reader.get(http.REGISTRY)
    tags = league_tags(registry)
    totals = {}
    for first, last in periods():
        count = 0
        for league, tag in tags.items():
            for family in (
                ("moneyline",)
                if league in operating.BASKETBALL
                else ("moneyline", "totals")
            ):
                for rows, _ in pages(reader, league, tag, family, first, last):
                    count += len(rows)
        totals[str((first, last))] = count
        print(
            json.dumps(
                {"period_start": first, "period_end": last, "catalog_entries": count}
            ),
            flush=True,
        )
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    args = parser.parse_args()
    with closing(connect_managed(args.study_root)) as connection:
        try:
            capture(connection)
        except http.Rejected as error:
            print(
                json.dumps(
                    {
                        "stopped_http": error.status,
                        "receipt": error.evidence["receipt_sha256"],
                    }
                ),
                flush=True,
            )
            raise SystemExit(2)
