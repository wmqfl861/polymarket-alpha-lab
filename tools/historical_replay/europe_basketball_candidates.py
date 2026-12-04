"""Run the registered VTB and EuroCup comparisons against pinned center publications."""

import argparse
from collections import Counter
from datetime import timedelta
from functools import partial
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

from polymarket_alpha_lab.papersim.basketball_study.models import EURO_OT_RESULT_DELAY, stamp, utc_iso
from tools.historical_replay import basketball_official, europe_candidate_eurocup, europe_candidate_vtb
from tools.historical_replay import europe_candidate_sources as sources


def history_clock(history):
    entries = []
    for row in history:
        if row["season_year"] == 2025 or row["state"] != "final":
            raise ValueError("Unexpected season or unfinished game in the replay history")
        played = stamp(row["kickoff"])
        available = stamp(row.get("available_at")) or played + EURO_OT_RESULT_DELAY
        if available < played:
            raise ValueError("Basketball result available before tip")
        entries.append((available, played, row))
    return sorted(entries, key=lambda entry: (entry[0], entry[1], entry[2]["id"]))


def known_at(entries, fixture_id, cutoff):
    known = []
    latest = None
    for available, _, row in entries:
        if available > cutoff:
            break
        if row["id"] != fixture_id:
            known.append(row)
            latest = available
    return known, {"finals": len(known), "latest_available_at": utc_iso(latest) if latest else None}


def unavailable_reason(fixture, known, prediction):
    if prediction is not None:
        return None
    current = [row for row in known if row["season_year"] == fixture["season_year"]]
    counts = Counter(team for row in current for team in (row["home_code"], row["away_code"]))
    home, away = (counts[fixture[key]] for key in ("home_code", "away_code"))
    if not current or min(home, away) < 3:
        return f"current_season_known_finals_home={home},away={away};minimum_each=3"
    raise ValueError("Unexpected unavailable forecast with sufficient team histories")


def compare_rows(league, inputs, forecast):
    targets, old_history, candidate_history, audit = inputs
    is_cup = league == "bkeurocup"
    old_entries = history_clock(old_history)
    candidate_entries = old_entries if is_cup else history_clock(candidate_history)
    if is_cup and old_history != candidate_history:
        raise ValueError("EuroCup arms require identical histories")
    forecast = partial(forecast, league)
    rows = []
    checks = Counter()
    for fixture in sorted(targets, key=lambda row: (stamp(row["kickoff"]), row["id"])):
        tip = stamp(fixture["kickoff"])
        day = tip.replace(hour=0, minute=0, second=0, microsecond=0)
        earlier = None
        for offset in ((1, 0) if is_cup else (0,)):
            cutoff = day - timedelta(days=offset)
            old_known, old_basis = known_at(old_entries, fixture["id"], cutoff)
            if is_cup:
                candidate_known, candidate_basis = old_known, old_basis
                old, candidate = europe_candidate_eurocup.compare_rest(forecast, fixture, old_known, cutoff)
                if (old is None) != (candidate is None) or (old and old["home_win"] != candidate["home_win"]):
                    raise ValueError("EuroCup rest change altered winner probability or forecast availability")
                if offset == 0:
                    if old != candidate:
                        raise ValueError("EuroCup fixture-day control differs")
                    checks["day_controls_paired"] += int(old is not None)
                    if old_known == earlier[0]:
                        checks["identical_history_targets"] += 1
                        if candidate != earlier[1]:
                            raise ValueError("EuroCup candidate changed with identical historical inputs")
                        checks["identical_history_paired"] += int(candidate is not None)
                else:
                    earlier = (old_known, candidate)
            else:
                candidate_known, candidate_basis = known_at(candidate_entries, fixture["id"], cutoff)
                old = forecast(fixture, old_known, cutoff)
                candidate = forecast(fixture, candidate_known, cutoff)
            rows.append({
                "league": league, "fixture": fixture["id"], "home": fixture["home_code"], "away": fixture["away_code"],
                "kickoff": fixture["kickoff"], "horizon": "previous_day" if offset else "fixture_day",
                "cutoff": utc_iso(cutoff), "home_score": fixture["home_score"], "away_score": fixture["away_score"],
                "old": old, "candidate": candidate, "old_basis": old_basis, "candidate_basis": candidate_basis,
                "old_missing": unavailable_reason(fixture, old_known, old),
                "candidate_missing": unavailable_reason(fixture, candidate_known, candidate),
            })
    return rows, {"inputs": audit, "controls": dict(checks)}


def losses(row, arm):
    forecast = row[arm]
    home, away = row["home_score"], row["away_score"]
    outcome = int(home > away)
    p = forecast["home_win"]
    if not 0 <= p <= 1:
        raise ValueError("Invalid win probability")
    clipped = max(1e-6, min(1 - 1e-6, p))
    return {"home_brier": (clipped - outcome) ** 2,
            "home_log_loss": -math.log(clipped) if outcome else -math.log1p(-clipped),
            "total_mae": abs(forecast["total"] - home - away), "margin_mae": abs(forecast["margin"] - (home - away))}


def summarize(rows, week_ci):
    paired = [row for row in rows if row["old"] is not None and row["candidate"] is not None]
    days = [stamp(row["kickoff"]).date() for row in paired]
    arm_losses = {arm: [losses(row, arm) for row in paired] for arm in ("old", "candidate")}
    metrics = {}
    for key in ("home_brier", "home_log_loss", "total_mae", "margin_mae"):
        old = [item[key] for item in arm_losses["old"]]
        candidate = [item[key] for item in arm_losses["candidate"]]
        delta = [c - o for c, o in zip(candidate, old, strict=True)]
        metrics[key] = {"old": fmean(old) if paired else None, "candidate": fmean(candidate) if paired else None,
                        "candidate_minus_old": fmean(delta) if paired else None, "paired_week_ci95": week_ci(delta, days)}
    return {"targets": len(rows), "old_available": sum(r["old"] is not None for r in rows),
            "candidate_available": sum(r["candidate"] is not None for r in rows), "paired": len(paired),
            "paired_utc_weeks": len({day.isocalendar()[:2] for day in days}), "losses": metrics}


def run(output):
    if output.exists():
        raise FileExistsError("Choose a fresh results directory")
    bodies, publications = sources.season_inputs()
    forecast = sources.frozen_forecast()
    week_ci = basketball_official.frozen_backtest().week_ci
    rows, evidence, scores = [], {}, {}
    for league, module in (("bkvtb", europe_candidate_vtb), ("bkeurocup", europe_candidate_eurocup)):
        league_rows, evidence[league] = compare_rows(league, module.build_inputs(bodies), forecast)
        rows.extend(league_rows)
        scores[league] = {horizon: summarize([r for r in league_rows if r["horizon"] == horizon], week_ci)
                          for horizon in sorted({r["horizon"] for r in league_rows})}
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    packed = gzip.compress(raw, compresslevel=9, mtime=0)
    result = {"registration_commit": sources.REGISTRATION, "research_only": True,
              "publications": publications, "parameter_sha256": sources.PARAMETERS, "model_file_sha256": sources.SCAN_MODEL,
              "study_model_file_sha256": sources.STUDY_MODEL, "source_manifest_sha256": basketball_official.SOURCE_MANIFEST,
              "rows": len(rows), "rows_gzip_sha256": sha256(packed).hexdigest(), "rows_json_sha256": sha256(raw).hexdigest(),
              "bootstrap": {"unit": "UTC ISO kickoff week", "draws": 4000, "seed": 1119, "minimum_weeks": 4},
              "audit": evidence, "scores": scores}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "results"
        stage.mkdir()
        (stage / "rows.json.gz").write_bytes(packed)
        (stage / "scores.json").write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n")
        stage.rename(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = run(args.output)
    print(json.dumps({"rows": result["rows"], "rows_gzip_sha256": result["rows_gzip_sha256"]}))


if __name__ == "__main__":
    main()
