"""Replay eight published forward windows against their retained full-market responses."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


PUBLISHED = Path("docs/paper-sim/research/market-windows-20261128/epl-nba-windows-20261129/historical-forward-comparison")
COHORT = ("epl-forward-sample-20261128.json.gz", "epl-forward-heldout-20261129.json.gz")


def digest(raw):
    return sha256(raw).hexdigest()


def checked_json(raw, key):
    assert digest(raw) == key, key
    return json.loads(raw)


def utc(value):
    return datetime.fromisoformat(value)


def verified_book(fixture, envelope, portable):
    key = fixture["book_receipt_sha256"]
    receipt = checked_json(portable[key].encode(), key)
    url = urlsplit(receipt["request"]["url"])
    assert receipt["request"]["method"] == "POST" and url.netloc == "clob.polymarket.com" and url.path == "/books"
    key = receipt["body_sha256"]
    assert envelope["book_sha256"] == key
    book = checked_json(portable[key].encode(), key)
    assets = {row["asset_id"] for row in book}
    assert len(assets) == len(book)
    return receipt, assets


def mapped_spreads(event):
    from tools.analysis.sports_handicap_quotes import handicap

    result = []
    for market in event["markets"]:
        if market.get("sportsMarketType") != "spreads":
            continue
        giver, amount, tokens, _, scope = handicap(event, market, "football")
        if scope != "90_minutes_plus_stoppage" or utc(market["gameStartTime"]) != utc(event["startTime"]):
            raise ValueError("Spread period or kickoff mismatch")
        side, = (team["ordering"] for team in event["teams"] if team["name"] == giver)
        result.append((side, -amount, market["conditionId"], set(tokens.values())))
    return result


def analyze(repo, read_blob):
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled to verify the retained evidence.")
    cohort = []
    league_lines = Counter()
    conditions = set()
    asset_total = set()
    source_files = {}
    for name in COHORT:
        path = repo / PUBLISHED / name
        package = path.read_bytes()
        source_files[name] = digest(package)
        archive = json.loads(gzip.decompress(package))
        portable = archive["raw_utf8_by_sha256"]
        for fixture in archive["fixtures"]:
            sealed = fixture["study_envelope_sha256"]
            envelope = checked_json(portable[sealed].encode(), sealed)["document"]
            assert envelope["league"] == "epl" and envelope["slot"] == "forward"
            assert envelope["fixture_id"] == fixture["fixture_id"] and utc(envelope["kickoff"]) == utc(fixture["kickoff"])
            book_receipt, book_assets = verified_book(fixture, envelope, portable)
            quoted_in_batch = {token for contract in envelope["contracts"] for token in contract["tokens"].values()}
            assert book_assets <= quoted_in_batch
            projections = [e for e in fixture["gamma_event_projections"] if e["event_slug"].endswith("-more-markets")]
            assert len(projections) == 1
            proj = projections[0]
            receipt_hash = proj["receipt_sha256"]
            receipt = checked_json(portable[receipt_hash].encode(), receipt_hash)
            assert any(r["receipt_sha256"] == receipt_hash and r["sha256"] == proj["body_sha256"] for r in envelope["references"])
            assert receipt["body_sha256"] == proj["body_sha256"]
            url = urlsplit(receipt["request"]["url"])
            assert receipt["request"]["method"] == "GET" and url.netloc == "gamma-api.polymarket.com" and url.path == f"/events/{proj['event_id']}"
            assert utc(receipt["received_at"]) <= utc(book_receipt["received_at"]) < utc(fixture["kickoff"])
            event = checked_json(read_blob(proj["body_sha256"]), proj["body_sha256"])
            assert (event["id"], event["slug"]) == (proj["event_id"], proj["event_slug"])
            assert utc(event["startTime"]) == utc(fixture["kickoff"])
            spreads = mapped_spreads(event)
            sides = {side: sorted([float(line) for label, line, _, _ in spreads if label == side], reverse=True)
                     for side in ("home", "away")}
            by_asset = set()
            for _, line, condition, tokens in spreads:
                assert re.fullmatch(r"0x[0-9a-f]{64}", condition)
                assert condition not in conditions and tokens.isdisjoint(asset_total)
                conditions.add(condition)
                league_lines[str(line)] += 1
                asset_total.update(tokens)
                by_asset.update(tokens)
            cohort.append({"fixture_id": fixture["fixture_id"], "home": fixture["home"], "away": fixture["away"],
                           "kickoff_utc": fixture["kickoff"], "forward_envelope_sha256": sealed,
                           "gamma_event": {"slug": event["slug"], "id": event["id"], "url": receipt["request"]["url"],
                                           "received_at_utc": receipt["received_at"], "body_sha256": proj["body_sha256"],
                                           "receipt_sha256": receipt_hash},
                           "spread_contracts": len(spreads), "named_team_handicaps": sides, "spread_assets": len(by_asset),
                           "forward_book": {"received_at_utc": book_receipt["received_at"], "receipt_sha256": fixture["book_receipt_sha256"],
                                            "body_sha256": book_receipt["body_sha256"], "returned_assets": len(book_assets),
                                            "spread_assets_returned": len(by_asset & book_assets),
                                            "spread_assets_in_sealed_contracts": len(by_asset & quoted_in_batch)}})
    assert len({f["fixture_id"] for f in cohort}) == len(cohort)
    return {"cohort": "all eight fixtures in the two published English Premier League forward-window exports",
            "published_archive_file_sha256": source_files,
            "fixtures": sorted(cohort, key=lambda f: (f["kickoff_utc"], f["fixture_id"])),
            "totals": {"fixture_count": len(cohort), "spread_contracts": len(conditions), "spread_assets": len(asset_total),
                       "contract_count_by_named_team_line": dict(sorted(league_lines.items())),
                       "same_batch_spread_assets_returned": sum(f["forward_book"]["spread_assets_returned"] for f in cohort),
                       "sorted_condition_ids_sha256_no_trailing_newline": digest("\n".join(sorted(conditions)).encode())}}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo", type=Path, default=Path("."), help="Repository root containing the two published forward windows")
    cli.add_argument("--study", type=Path, help="Optional root of the registered research database for an independent readback")
    args = cli.parse_args()
    if args.study:
        from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
        with closing(connect_managed(args.study)) as connection:
            connection.read_only = True
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                assert connection.execute("SHOW transaction_read_only").fetchone() == ("on",)
                def read_blob(key):
                    record = connection.execute("SELECT content FROM papersim.snapshots WHERE content_sha256=%s", (key,)).fetchone()
                    if record is None:
                        raise ValueError(f"Unresolved archived SHA-256 {key}")
                    return bytes(record[0])
                report = analyze(args.repo, read_blob)
    else:
        export = Path(__file__).with_name("epl-gamma-originals.json.gz")
        originals = json.loads(gzip.decompress(export.read_bytes()))
        report = analyze(args.repo, lambda key: originals[key].encode("utf-8"))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
