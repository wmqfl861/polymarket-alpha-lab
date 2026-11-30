"""Freeze the two registered study inputs from previously archived HTTP bytes only."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tools.analysis import polymarket_public_history as http
from tools.analysis import sports_history_closes as closes
from tools.analysis import sports_history_contracts as contracts
from tools.analysis import sports_history_inventory as inventory


def score_outcomes(score):
    home, away = score
    return {
        "home": int(home > away),
        "draw": int(home == away),
        "away": int(home < away),
        "over": int(home + away >= 3),
        "under": int(home + away < 3),
    }


def gate_fixtures(rows):
    """When more than one contract claims the same fixture-direction, do not choose one."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["fixture_id"], row["market"], row["direction"]].append(row)
    kept, ambiguous = [], []
    for key, values in sorted(groups.items()):
        if len(values) == 1:
            kept.append(values[0])
        else:
            ambiguous.append(
                {
                    "fixture_id": key[0],
                    "market": key[1],
                    "direction": key[2],
                    "tokens": sorted(v["token_id"] for v in values),
                }
            )
    return kept, ambiguous


def coverage(reader, rows, registered):
    """Read only already delivered pages. Confirm every bounded market-tag interval terminated."""
    reg, _ = reader.get(http.REGISTRY)
    tags = inventory.league_tags(reg)
    observed = Counter(r["league"] for r in rows)
    by_series = {str(x["series"]): x["sport"] for x in reg if x["sport"] in tags}
    listed = defaultdict(set)
    for url in reader.receipts:
        if not url.startswith(http.EVENTS + "?"):
            continue
        query = parse_qs(urlsplit(url).query)
        league = by_series.get(query.get("series_id", [None])[0])
        if league is None:
            continue
        for event in reader.get(url)[0]:
            m = contracts.BASE_SLUG.fullmatch(str(event.get("slug", "")))
            kickoff = contracts.soccer._utc(event.get("startTime"))
            if m and m[1] == league and kickoff and http.START <= kickoff < http.END:
                listed[league].add("-".join(m.groups()[:4]))
    fixture_keys = {row["fixture_id"] for row in rows}
    counters = {}
    for league, tag in tags.items():
        complete = missing = 0
        families = (
            ("moneyline",)
            if league in inventory.operating.BASKETBALL
            else ("moneyline", "totals")
        )
        for first, last in inventory.periods():
            for family in families:
                for _, ref in inventory.pages(reader, league, tag, family, first, last):
                    if ref is None:
                        missing += 1
                    else:
                        complete += 1
        counters[league] = {
            "catalog_tag": tag,
            "archived_pages": complete,
            "missing_pages": missing,
            "verified_directions": observed[league],
            "registered_bookmaker_fixtures": registered[league],
            "season_fixture_ids_seen_on_available_series_pages": len(listed[league]),
            "known_series_fixtures_without_verified_direction": len(
                listed[league] - fixture_keys
            ),
        }
    return counters


def transport_records(connection, cutoff):
    output = defaultdict(list)
    with connection.transaction():
        for digest, data in connection.execute(
            "SELECT content_sha256,content FROM papersim.snapshots "
            "WHERE kind=%s AND starts_with(source,%s) ORDER BY fetched_at,content_sha256",
            (http.TRANSPORT_KIND, http.NAMESPACE + "/transport/"),
        ):
            raw = bytes(data)
            if sha256(raw).hexdigest() != digest:
                raise ValueError("Historical transport record changed")
            record = json.loads(raw)
            if datetime.fromisoformat(record["finished_at"]) <= cutoff:
                output[record["request"]["url"]].append(digest)
    return output


def freeze(connection, cutoff):
    reader = inventory.ArchivedReader(connection, collect=False, cutoff=cutoff)
    cases, catalog_exclusions, pages, registry = contracts.catalog(reader)
    cases, ambiguous = gate_fixtures(cases)
    odds = closes.build_index(connection)
    transports = transport_records(connection, cutoff)
    matched = {}
    output = []
    for row in cases:
        url = contracts.price_url(row)
        price, ref = reader.get(url)
        obs, count = (
            contracts.points_at_windows(price, row["kickoff"])
            if price is not None
            else ({"30": None, "5": None}, 0)
        )
        key = row["league"], row["kickoff"], row["home"], row["away"]
        if key not in matched:
            matched[key] = (
                odds.lookup(*key) if row["league"] in inventory.FIVE else None
            )
        bookmaker = matched[key]
        if bookmaker and bookmaker["status"] == "matched":
            if score_outcomes(bookmaker["score"])[row["direction"]] != row["outcome"]:
                bookmaker = closes._unmatched(
                    "settlement_disagrees_with_registered_score"
                )
        output.append(
            row
            | {
                "windows": obs,
                "trace_points": count,
                "history_receipt": ref,
                "history_body": reader.receipts[url]["body_sha256"] if ref else None,
                "transport_receipts": transports.get(url, []),
                "bookmaker": bookmaker,
            }
        )
    registered = Counter(lg for lg, _ in odds.fixture_rows)
    refs = {record["receipt_sha256"]: record for record in reader.receipts.values()}
    page_receipts = sorted(
        set(pages)
        | {registry}
        | {
            r["receipt_sha256"]
            for u, r in reader.receipts.items()
            if u.startswith(http.EVENTS + "?")
        }
    )
    rejections = [
        {
            "endpoint": key[1],
            "status": r["status"],
            "received_at": r["received_at"],
            "receipt_sha256": r["receipt_sha256"],
            "body_sha256": r["body_sha256"],
        }
        for key, r in sorted(reader.rejected.items())
    ]
    return {
        "schema": "registered-sports-market-history-v1",
        "reception_cutoff_utc": cutoff.isoformat(),
        "start": http.START.isoformat(),
        "end_exclusive": http.END.isoformat(),
        "market_catalog_exclusions": catalog_exclusions,
        "ambiguous_direction_contracts": ambiguous,
        "endpoint_rejections": rejections,
        "catalog_receipts": [
            {"receipt": i, "body": refs[i]["body_sha256"]} for i in page_receipts
        ],
        "league_coverage": coverage(reader, cases, registered),
        "bookmaker_fixtures": [
            odds.fixture_rows[key] for key in sorted(odds.fixture_rows)
        ],
        "rows": output,
    }


def compressed(document):
    data = json.dumps(
        document,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    # mtime=0, with a fixed OS byte across portable Python gzip builds.
    packed = bytearray(gzip.compress(data, mtime=0))
    packed[9] = 255
    return bytes(packed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--cutoff", required=True, help="Last eligible HTTP/transport receipt, ISO UTC"
    )
    args = parser.parse_args()
    cutoff = contracts.soccer._utc(args.cutoff)
    if cutoff is None or cutoff > http._utc_now():
        parser.error("--cutoff must be a past timestamp with an explicit UTC offset")
    with closing(inventory.connect_managed(args.study_root)) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            document = freeze(conn, cutoff)
    frozen = compressed(document)
    with args.output.open("xb") as out:
        out.write(frozen)
    print(
        f"directions={len(document['rows'])} bytes={len(frozen)} sha256={sha256(frozen).hexdigest()}"
    )
