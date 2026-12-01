"""Load the six registered Understat seasons from their sealed acquisition receipts."""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.adapters import understat
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


SEASONS = range(2020, 2026)


def load_seasons(conn):
    seasons = {}
    missing = []
    for year in SEASONS:
        source = understat._league_source_reference("EPL", str(year))
        with conn.transaction():
            records = conn.execute(
                "SELECT content, content_sha256 FROM papersim.snapshots "
                "WHERE kind = %s AND source = %s ORDER BY fetched_at, content_sha256",
                ("opt18_epl_xg_receipt", source),
            ).fetchall()
        if not records:
            missing.append(year)
            continue
        data, digest = records[0]
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Understat EPL {year}: receipt digest mismatch")
        receipt = json.loads(bytes(data))
        if receipt["source"] != source or receipt["status"] != 200:
            raise ValueError(f"Understat EPL {year}: receipt origin or status mismatch")
        raw = snapshots.read_snapshot(conn, receipt["sha256"])
        if (raw is None or raw["kind"] != "opt18_epl_xg_raw" or raw["source"] != source
                or raw["byte_length"] != receipt["bytes"] or len(raw["content"]) != receipt["bytes"]
                or sha256(raw["content"]).hexdigest() != receipt["sha256"]):
            raise ValueError(f"Understat EPL {year}: raw bytes do not match acquisition receipt")
        acquired = datetime.fromisoformat(receipt["received_utc"])
        if acquired.tzinfo is None:
            raise ValueError(f"Understat EPL {year}: acquisition time lacks UTC offset")
        payload = understat._parse_league_payload(raw["content"])
        understat._validate_league_payload("EPL", str(year), payload, now=acquired)
        seasons[year] = payload
    return seasons, missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    args = parser.parse_args()
    with closing(connect_managed(args.study)) as conn:
        conn.read_only = True
        seasons, missing = load_seasons(conn)
    print(json.dumps({
        "available_season_start_years": sorted(seasons),
        "missing_season_start_years": missing,
        "status": "missing_verified_season_files" if missing else "available",
    }))
    return 2 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
