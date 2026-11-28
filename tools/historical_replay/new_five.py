"""Regenerate the November 28 event-time fixture export using registered original bytes."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import random
import subprocess
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim import (
    euro_soccer_model as model,
)
from polymarket_alpha_lab.papersim import (
    euro_soccer_sources as sources,
)
from polymarket_alpha_lab.papersim import euro_soccer_store as store
from polymarket_alpha_lab.papersim import (
    snapshots,
)
from polymarket_alpha_lab.papersim.euro_soccer_report import summarize
from polymarket_alpha_lab.papersim.optimize import metrics
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

PIN = "eaf6e8149f83a708d09158529ec774f4fbed8b9d"
LEAGUES = ("por", "scop", "bel1", "nor", "tur")
PUB_LAG = timedelta(hours=48)
HORIZON = timedelta(minutes=30)
_CODES = {"por": "P1", "scop": "SC0", "bel1": "B1", "nor": "NOR", "tur": "T1"}
PUBLISHED = (
    Path(__file__).resolve().parents[2]
    / "docs/paper-sim/research/sports-historical-20261128"
)


def odds_name(code):
    return "csv-" + code


def seasons(league):
    return ("2024", "2025") if league == "nor" else ("2024/2025", "2025/2026")


def calendar_name(league, season):
    return "calendar-" + league + "-" + season.replace("/", "-")


def calendars(get, league):
    historic = []
    for season in seasons(league):
        name = calendar_name(league, season)
        raw, received = get(name)
        rows = sources.parse_calendar(league, season, raw, observed_at=received)
        historic.extend(
            row for row in rows if row.phase == "regular" and row.status == "finished"
        )
    return sorted(historic, key=lambda row: (row.kickoff, row.fixture_id))


def cases(calendar, league):
    logical = [replace(r, observed_at=r.kickoff + PUB_LAG) for r in calendar]
    targets = [r for r in logical if r.season == seasons(league)[1]]
    for outcome in targets:
        cutoff = outcome.kickoff - HORIZON
        target = replace(outcome, status="scheduled", score=None, observed_at=cutoff)
        eligible = [
            r
            for r in logical
            if r.observed_at <= cutoff and r.fixture_id != target.fixture_id
        ]
        recent = sources.recent_fixtures(target, eligible, as_of=cutoff)
        yield target, outcome, eligible, recent, cutoff


FOOTBALL_DATA_NAMES = {
    "scop": {
        "Dundee FC": "Dundee",
        "Heart of Midlothian": "Hearts",
        "St. Mirren": "St Mirren",
    },
    "bel1": {
        "FCV Dender EH": "Dender",
        "KV Mechelen": "Mechelen",
        "OH Leuven": "Oud-Heverlee Leuven",
        "Royal Antwerp": "Antwerp",
        "Sporting Charleroi": "Charleroi",
        "St.Truiden": "St Truiden",
        "Standard Liège": "Standard",
        "Union St.Gilloise": "St. Gilloise",
        "Zulte Waregem": "Waregem",
    },
    "nor": {
        "FK Haugesund": "Haugesund",
        "Hamarkameratene": "HamKam",
        "KFUM": "KFUM Oslo",
    },
    "por": {
        "AVS Futebol SAD": "AVS",
        "Braga": "Sp Braga",
        "Casa Pia AC": "Casa Pia",
        "Estrela da Amadora": "Estrela",
        "FC Porto": "Porto",
        "Sporting CP": "Sp Lisbon",
        "Vitória de Guimarães": "Guimaraes",
    },
    "tur": {
        "Başakşehir": "Buyuksehyr",
        "Fatih Karagümrük": "Karagumruk",
        "Gaziantep FK": "Gaziantep",
        "Göztepe": "Goztep",
    },
}
FAMILIES = ("match_winner", "total_2_5")


def normalized(league, name):
    alias = FOOTBALL_DATA_NAMES.get(league, {}).get(name, name)
    alias = alias.casefold().translate(str.maketrans({"ø": "o", "ı": "i"}))
    return "".join(c for c in unicodedata.normalize("NFKD", alias) if c.isalnum())


def canon(x):
    return json.dumps(
        x, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def raw_loader(conn, manifest):
    seen = set()
    registered = {r["name"]: r for r in manifest["inputs"]}
    if len(registered) != len(manifest["inputs"]):
        raise ValueError("ambiguous raw manifest")

    def get(name):
        rec = registered[name]
        raw_row = snapshots.read_snapshot(conn, rec["sha256"])
        receipt_row = snapshots.read_snapshot(conn, rec["reception_sha256"])
        if raw_row is None or receipt_row is None:
            raise ValueError(f"Missing registered body or reception record: {name}")
        raw, receipt = raw_row["content"], receipt_row["content"]
        if (
            len(raw) != rec["bytes"]
            or sha256(raw).hexdigest() != rec["sha256"]
            or sha256(receipt).hexdigest() != rec["reception_sha256"]
        ):
            raise ValueError("raw evidence failed verification")
        msg = json.loads(receipt)
        if (
            msg["received_utc"],
            msg["url"],
            msg["body_sha256"],
            msg["byte_length"],
        ) != (rec["received_utc"], rec["url"], rec["sha256"], len(raw)):
            raise ValueError("reception mismatch")
        seen.add(name)
        return raw, datetime.fromisoformat(rec["received_utc"])

    return get, seen


def odds_rows(get, league):
    code = _CODES[league]
    raw, _ = get(odds_name(code))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    sourced = {}
    for r in csv.DictReader(text.splitlines()):
        if league == "nor":
            if (
                r["Country"] != "Norway"
                or r["League"] != "Eliteserien"
                or r["Season"] != "2025"
            ):
                continue
        elif r["Div"] != code:
            continue
        home = (r.get("HomeTeam") or r["Home"]).strip()
        away = (r.get("AwayTeam") or r["Away"]).strip()
        rawdate = r["Date"]
        fmt = "%d/%m/%Y" if len(rawdate.rsplit("/", 1)[-1]) == 4 else "%d/%m/%y"
        day = datetime.strptime(rawdate, fmt).date()
        key = day, normalized(league, home), normalized(league, away)
        if key in sourced:
            raise ValueError("ambiguous bookmaker match")
        sourced[key] = r
    return sourced


def compare_quotes(league, game, rows):
    key = (
        game.kickoff.date(),
        normalized(league, game.home_name),
        normalized(league, game.away_name),
    )
    row = rows.get(key)
    if row is None:
        return {}, "date_or_team_unmatched", None
    score = (int(row.get("FTHG") or row["HG"]), int(row.get("FTAG") or row["AG"]))
    if score != game.score:
        return {}, "different_final_score", None
    timing = None
    if row.get("Time"):
        local = datetime.combine(
            key[0],
            datetime.strptime(row["Time"], "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/London"),
        )
        timing = int((local - game.kickoff).total_seconds() // 60)
    out = {}
    for fam, fields in (
        ("match_winner", ("AvgCH", "AvgCD", "AvgCA")),
        ("total_2_5", ("AvgC>2.5", "AvgC<2.5")),
    ):
        try:
            prices = [float(row[f]) for f in fields]
        except (KeyError, TypeError, ValueError):
            continue
        if any(not math.isfinite(p) or p <= 1 for p in prices):
            continue
        inverse = [1 / p for p in prices]
        out[fam] = [p / sum(inverse) for p in inverse]
    return out, "matched", timing


def scores(probabilities, score):
    output = {}
    home, away = score
    result = 0 if home > away else 2 if home < away else 1
    for family, p in probabilities.items():
        assert abs(sum(p) - 1) < 1e-9 and all(0 <= n <= 1 for n in p)
        if family == "match_winner":
            output[family] = {
                "brier": metrics.multiclass_brier(tuple(p), result),
                "log_loss": metrics.multiclass_log_loss(tuple(p), result, floor=1e-15),
            }
        else:
            output[family] = {
                "brier": metrics.binary_brier(p[0], home + away > 2),
                "log_loss": metrics.binary_log_loss(
                    p[0], home + away > 2, floor=1e-15, clamp="realized"
                ),
            }
    return output


def team_baseline(forecast):
    p = forecast.get("baseline")
    if p is None:
        return {}
    return {
        "match_winner": [p[x] for x in ("home_win", "draw", "away_win")],
        "total_2_5": [p["over_2_5"], p["under_2_5"]],
    }


def interval(weeks):
    rng = random.Random(20261128)
    blocks = [(sum(delta), len(delta)) for _, delta in sorted(weeks.items())]
    data = []
    for _ in range(3000):
        sample = rng.choices(blocks, k=len(blocks))
        data.append(sum(p[0] for p in sample) / sum(p[1] for p in sample))
    data.sort()
    return [data[int((len(data) - 1) * q)] for q in (0.025, 0.975)]


def aggregate(records):
    res = {}
    for family in FAMILIES:
        predicted = [r for r in records if family in r["model_scores"]]
        paired = [r for r in predicted if family in r["market_scores"]]
        summary = {
            "all_model_n": len(predicted),
            "paired_n": len(paired),
            "all_model_brier": None,
            "paired": None,
        }
        if predicted:
            summary["all_model_brier"] = fmean(
                r["model_scores"][family]["brier"] for r in predicted
            )
            summary["all_model_log_loss"] = fmean(
                r["model_scores"][family]["log_loss"] for r in predicted
            )
        if paired:
            z = {}
            for metric in ("brier", "log_loss"):
                z["model_" + metric] = fmean(
                    r["model_scores"][family][metric] for r in paired
                )
                z["market_" + metric] = fmean(
                    r["market_scores"][family][metric] for r in paired
                )
                z["delta_" + metric] = z["model_" + metric] - z["market_" + metric]
            weeks = defaultdict(list)
            for r in paired:
                week = datetime.fromisoformat(r["kickoff"]).isocalendar()[:2]
                weeks[week].append(
                    r["model_scores"][family]["brier"]
                    - r["market_scores"][family]["brier"]
                )
            z["iso_weeks"] = len(weeks)
            z["week_paired_brier_delta_ci95"] = interval(weeks)
            summary["paired"] = z
        res[family] = summary
    return res


def replay_league(get, league):
    calendar = calendars(get, league)
    by_fixture = {r.fixture_id: r for r in calendar}
    if len(by_fixture) != len(calendar):
        raise ValueError("ambiguous calendar identity")
    staged = list(cases(calendar, league))
    detail_ids = {f.fixture_id for _, __, ___, recent, ____ in staged for f in recent}
    details = {}
    rejects = Counter()
    for key in sorted(detail_ids):
        raw, stamp = get(key)
        try:
            detail = sources.parse_history_detail(
                by_fixture[key], raw, observed_at=stamp
            )
        except (KeyError, TypeError, ValueError) as exc:
            rejects[
                str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            ] += 1
            continue
        # The actual original-byte receipt remains parked in the PG manifest.
        logical_time = detail.fixture.kickoff + PUB_LAG
        details[key] = replace(
            detail,
            observed_at=logical_time,
            fixture=replace(detail.fixture, observed_at=logical_time),
        )
    prices = odds_rows(get, league)
    stats = Counter()
    rejection_reasons = Counter()
    alignment = Counter()
    price_clock = Counter()
    recordset = []
    for target, outcome, eligible, recent, cutoff in staged:
        assert all(
            r.observed_at <= cutoff
            and r.kickoff + PUB_LAG <= cutoff
            and r.fixture_id != target.fixture_id
            for r in eligible
        )
        assert (
            target.score is None
            and target.status == "scheduled"
            and target.observed_at == cutoff
        )
        recent_ids = {r.fixture_id for r in recent}
        available = {k: details[k] for k in recent_ids if k in details}
        history = sources.team_history(target, eligible, available, as_of=cutoff)
        assert all(
            h.observed_at <= cutoff and h.fixture.fixture_id != target.fixture_id
            for h in history
        )
        predicted = model.forecast(target, history, news=None, as_of=cutoff)
        assert predicted["context"] is None
        probabilities = team_baseline(predicted)
        if not probabilities:
            rejection_reasons.update(
                reason
                for reason in predicted["reasons"]
                if reason != "news_not_collected"
            )
        if probabilities:
            stats["forecast_n"] += 1
            if (
                min(
                    predicted["teams"][t].get("matches_with_xg", 0)
                    for t in ("home", "away")
                )
                >= 1
            ):
                stats["both_with_xg"] += 1
            if (
                min(
                    predicted["teams"][t].get("matches_with_xg", 0)
                    for t in ("home", "away")
                )
                >= 5
            ):
                stats["both_with_five_xg"] += 1
        market, match_reason, price_offset = compare_quotes(league, outcome, prices)
        alignment[match_reason] += 1
        if price_offset is not None:
            price_clock[str(price_offset)] += 1
        fallback = model.forecast(
            target,
            sources.team_history(target, eligible, {}, as_of=cutoff),
            news=None,
            as_of=cutoff,
        )
        recordset.append(
            {
                "league": league,
                "fixture_id": target.fixture_id,
                "kickoff": target.kickoff.isoformat(),
                "reconstruction_cutoff": cutoff.isoformat(),
                "historical_details": sorted(available),
                "venue_history": predicted["teams"],
                "probabilities": probabilities,
                "archived_bookmaker_close": market,
                "score": outcome.score,
                "model_scores": scores(probabilities, outcome.score),
                "market_scores": scores(market, outcome.score),
                "bookmaker_utc_minute_offset": price_offset,
                "same_model_goals_only_scores": scores(
                    team_baseline(fallback), outcome.score
                ),
            }
        )
    res = {
        "league": league,
        "season": seasons(league)[-1],
        "warmup_regular": sum(r.season == seasons(league)[0] for r in calendar),
        "normal_regular_targets": len(staged),
        "first_target": staged[0][0].kickoff.isoformat(),
        "last_target": staged[-1][0].kickoff.isoformat(),
        "historical_details_selected": len(detail_ids),
        "details_bound_to_scores": len(details),
        "detail_rejections": dict(rejects),
        "details_with_both_xg": sum(
            x.home_xg is not None and x.away_xg is not None for x in details.values()
        ),
        "details_with_both_xis": sum(
            bool(x.home_starters and x.away_starters) for x in details.values()
        ),
        "forecasts": stats["forecast_n"],
        "both_teams_some_xg_in_model": stats["both_with_xg"],
        "both_teams_five_xg_in_model": stats["both_with_five_xg"],
        "missing_forecasts": dict(rejection_reasons),
        "strictly_historical_news_eligible_n": 0,
        "rows_matched": dict(alignment),
        "book_clock_delta_minutes_if_assuming_london": dict(price_clock),
        "metrics": aggregate(recordset),
        "paired_exact_kickoff_minute_sensitivity": aggregate(
            [r for r in recordset if r["bookmaker_utc_minute_offset"] == 0]
        ),
    }
    res["within_model_xg_ablation"] = {}
    for family in FAMILIES:
        both = [
            r
            for r in recordset
            if family in r["model_scores"]
            and family in r["same_model_goals_only_scores"]
        ]
        with_xg = fmean(r["model_scores"][family]["brier"] for r in both)
        goals_only = fmean(
            r["same_model_goals_only_scores"][family]["brier"] for r in both
        )
        res["within_model_xg_ablation"][family] = {
            "paired_n": len(both),
            "normal_model_brier": with_xg,
            "same_model_goals_only_brier": goals_only,
            "with_xg_minus_goals_only": with_xg - goals_only,
        }
    return res, recordset


def check_code():
    repo = Path(model.__file__).resolve().parents[3]
    relative = (
        "euro_soccer_model.py",
        "euro_soccer_sources.py",
        "euro_soccer_team_news.py",
        "soccer_model.py",
        "fotmob.py",
        "optimize/metrics.py",
        "euro_soccer_report.py",
        "euro_soccer_outcomes.py",
        "euro_soccer_markets.py",
    )
    for name in relative:
        source = Path("src/polymarket_alpha_lab/papersim") / name
        pinned = subprocess.check_output(["git", "show", f"{PIN}:{source}"], cwd=repo)
        if pinned != (repo / source).read_bytes():
            raise ValueError(
                "model dependency differs from its pinned release: " + name
            )


def forward_status(conn, cutoff):
    prefix = store._document_source(model.MODEL_VERSION + "/", prefix=True)
    rows = conn.execute(
        "SELECT source, content FROM papersim.snapshots WHERE kind = %s "
        "AND starts_with(source, %s) AND fetched_at <= %s ORDER BY source",
        (store._DOCUMENT, prefix, cutoff),
    ).fetchall()
    records = []
    for source, raw in rows:
        key = source.removeprefix(store._SOURCE_PREFIX)
        records.append((key, store._document(key, raw)))
    status = summarize(records)["leagues"]
    return {
        code: {
            "unique": v["observed_fixtures"],
            "context": v["context_fixtures"],
            "both_markets": v["both_market_fixtures"],
            "outcomes": v["result_fixtures"],
            "slots": {slot: row["observations"] for slot, row in v["slots"].items()},
        }
        for code, v in status.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "research_checkout",
        type=Path,
        help="Checkout owning the registered study database",
    )
    parser.add_argument(
        "output", type=Path, help="New directory for reconstructed exports"
    )
    args = parser.parse_args()
    check_code()
    encoded = gzip.decompress((PUBLISHED / "new-five-sources.json.gz").read_bytes())
    manifest = json.loads(encoded)
    if len(manifest["inputs"]) != 1637:
        raise ValueError("Source registry does not match the original study")
    manifest_hash = sha256(encoded).hexdigest()
    summary_ref = PUBLISHED / "new-five.json"
    status_cutoff = json.loads(summary_ref.read_bytes())["actual_forward_readback"][
        "at_utc"
    ]
    records = []
    summaries = {}
    with closing(connect_managed(args.research_checkout)) as conn, conn.transaction():
        conn.execute("set transaction isolation level repeatable read, read only")
        get, seen = raw_loader(conn, manifest)
        for league in LEAGUES:
            summaries[league], rows = replay_league(get, league)
            records.extend(rows)
        forward = forward_status(conn, datetime.fromisoformat(status_cutoff))
        if len(seen) != len(manifest["inputs"]):
            raise ValueError("Replay did not consume every registered input")
    payload = canon(
        {
            "evidence_class": "RETROSPECTIVE_EVENT_TIME_NO_ADMISSION",
            "code": PIN,
            "model_version": model.MODEL_VERSION,
            "input_manifest_sha256": manifest_hash,
            "reconstructed_rows": records,
        }
    )
    args.output.mkdir(parents=True, exist_ok=True)
    dest = args.output / "new-five-fixtures.json.gz"
    with dest.open("xb") as stream:
        stream.write(gzip.compress(payload, compresslevel=9, mtime=0))
    print(f"{len(seen)} registered inputs and receptions, {len(records)} fixtures")
    print(f"{sha256(dest.read_bytes()).hexdigest()}  {dest.name}")
    if dest.read_bytes() != (PUBLISHED / dest.name).read_bytes():
        raise SystemExit("Fixture export differs from publication")
    result = {
        "repository_commit": PIN,
        "model_version": model.MODEL_VERSION,
        "kind": "event_time_retro_reconstruction",
        "input_manifest_sha256": manifest_hash,
        "registered_input_count": len(seen),
        "definitely_contemporaneous_historical_news_rows": 0,
        "new_admission_eligible_count": 0,
        "historical_rows_sha256": sha256(payload).hexdigest(),
        "leagues": summaries,
        "actual_forward_readback": {"at_utc": status_cutoff, "leagues": forward},
    }
    encoded = (
        json.dumps(
            result, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
        )
        + "\n"
    ).encode()
    with (args.output / summary_ref.name).open("xb") as stream:
        stream.write(encoded)
    print(f"{sha256(encoded).hexdigest()}  {summary_ref.name}")
    if encoded != summary_ref.read_bytes():
        raise SystemExit("Reconstructed historical summary differs from publication")


if __name__ == "__main__":
    main()
