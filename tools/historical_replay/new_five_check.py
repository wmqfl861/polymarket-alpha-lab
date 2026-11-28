"""Check per-fixture information cutoffs and Brier scores independently of the replay scoring code."""

import argparse
import gzip
import json
from collections import Counter
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from new_five import LEAGUES, PUBLISHED, calendars, cases, raw_loader

from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def check(db, outputs):
    manifest = json.loads(
        gzip.decompress((PUBLISHED / "new-five-sources.json.gz").read_bytes())
    )
    raw = gzip.decompress((outputs / "new-five-fixtures.json.gz").read_bytes())
    rows = json.loads(raw)["reconstructed_rows"]
    summary = json.loads((outputs / "new-five.json").read_bytes())
    row_digest = sha256(raw).hexdigest()
    if row_digest != summary["historical_rows_sha256"]:
        raise ValueError("Reconstructed fixtures and summary disagree")
    confirmed = 0
    comparable = Counter()
    with closing(connect_managed(db)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        get, _ = raw_loader(conn, manifest)
        for league in LEAGUES:
            cutoffs = {
                target.fixture_id: (
                    end.score,
                    cutoff,
                    {game.fixture_id for game in recent},
                )
                for target, end, _, recent, cutoff in cases(
                    calendars(get, league), league
                )
            }
            batch = [row for row in rows if row["league"] == league]
            if (
                len(batch) != len(cutoffs)
                or {r["fixture_id"] for r in batch} != cutoffs.keys()
            ):
                raise ValueError("Registered target fixtures disagree")
            sums = {family: [[], []] for family in ("match_winner", "total_2_5")}
            for row in batch:
                ft, cutoff, recent = cutoffs[row["fixture_id"]]
                if (
                    tuple(row["score"]) != ft
                    or datetime.fromisoformat(row["reconstruction_cutoff"]) != cutoff
                    or set(row["historical_details"]) != recent
                    or row["fixture_id"] in recent
                    or len(recent) > 10
                ):
                    raise ValueError(
                        "Outcome, cutoff, or previous fixtures disagree for "
                        + row["fixture_id"]
                    )
                if not row["probabilities"]:
                    continue
                label = 0 if ft[0] > ft[1] else 2 if ft[0] < ft[1] else 1
                for family, prob in row["probabilities"].items():
                    quote = row["archived_bookmaker_close"].get(family)
                    if quote is None:
                        continue
                    for i, (source, values) in enumerate(
                        (("model_scores", prob), ("market_scores", quote))
                    ):
                        brier = (
                            sum((p - (label == j)) ** 2 for j, p in enumerate(values))
                            if family == "match_winner"
                            else (values[0] - (sum(ft) > 2)) ** 2
                        )
                        if abs(brier - row[source][family]["brier"]) >= 1e-12:
                            raise ValueError(
                                "Individual Brier mismatch for " + row["fixture_id"]
                            )
                        sums[family][i].append(brier)
                    comparable[family] += 1
                confirmed += 1
            for family, (models, markets) in sums.items():
                previous = summary["leagues"][league]["metrics"][family]
                if len(models) != previous["paired_n"] or (
                    models
                    and (
                        abs(fmean(models) - previous["paired"]["model_brier"]) >= 1e-12
                        or abs(fmean(markets) - previous["paired"]["market_brier"])
                        >= 1e-12
                    )
                ):
                    raise ValueError("League aggregation differs for " + league)
    return {
        "target_rows": len(rows),
        "independently_verified_predictions": confirmed,
        "independent_sums_and_counts": dict(comparable),
        "all_eligible_historical_fixture_sets_exact": True,
        "registered_rows_sha256": row_digest,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research_checkout", type=Path)
    parser.add_argument("reconstructed_exports", type=Path)
    args = parser.parse_args()
    result = check(args.research_checkout, args.reconstructed_exports)
    data = (json.dumps(result, indent=2) + "\n").encode()
    dest = args.reconstructed_exports / "new-five-check.json"
    with dest.open("xb") as stream:
        stream.write(data)
    print(f"{sha256(data).hexdigest()}  {dest.name}")
    if data != (PUBLISHED / dest.name).read_bytes():
        raise SystemExit("Independent validation differs from publication")
