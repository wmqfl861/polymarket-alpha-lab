"""Compare two operational forecasts with the frozen November 19 basketball backtest offline."""

from collections import Counter
import csv
from datetime import timedelta
from hashlib import sha256
import json
import tarfile

from polymarket_alpha_lab.papersim.basketball_scan.models import _euro_forecast
from polymarket_alpha_lab.papersim.basketball_study import models


def _probability_and_points(league, fixture, history, as_of):
    info = {"league": league, "id": fixture["id"], "kickoff": fixture["kickoff"]}
    model = _euro_forecast(info, fixture, history, as_of)
    return {"home_win": model["moneyline"][-1], "total": model["expected_total"], "margin": model["expected_margin"]}


def _vtb_comparison(archive, published):
    # backtest.vtb_games selects the league code in both VTB API seasons.
    off_scope = {}
    with tarfile.open(archive) as source:
        for member in ("VTB-api-2026.json", "VTB-api-2027.json"):
            with source.extractfile(member) as raw:
                for game in json.load(raw)["data"]:
                    if game["competition"] != "vtb":
                        off_scope[str(game["matchId"])] = game["competition"]
    rows = models.euro_archive("bkvtb")
    league_rows = [r for r in rows if r["id"] not in off_scope]
    # backtest.source_games applies the same final-score eligibility to every league.
    registered = [r for r in league_rows if r["home_code"] != r["away_code"] and r["home_score"] != r["away_score"]
                  and 30 <= min(r["home_score"], r["away_score"]) and max(r["home_score"], r["away_score"]) <= 200]
    fixture = next(r for r in rows if r["id"] == "1081887")
    cutoff = models.stamp(published["prediction_time_utc"])
    reference = {"home_win": float(published["candidate_p_home"]), "total": float(published["candidate_total"]),
                 "margin": float(published["candidate_margin"])}
    excluded = Counter(off_scope[r["id"]] for r in rows if r["id"] in off_scope)
    return {"game_id": fixture["id"], "prediction_time_utc": cutoff.isoformat(), "archive_finals": len(rows),
            "other_competitions": dict(excluded), "league_finals": len(league_rows), "eligible_finals": len(registered),
            "published": reference, "operational_replay": _probability_and_points("bkvtb", fixture, rows, cutoff),
            "registered_scope_replay": _probability_and_points("bkvtb", fixture, registered, cutoff)}


def _rest_comparison(published):
    # No EuroCup results became available between these two consecutive cutoffs.
    rows = models.euro_archive("bkeurocup")
    fixture = next(r for r in rows if r["id"] == published["game_key"])
    day = models.stamp(published["prediction_time_utc"])
    before = day - timedelta(days=1)
    times = [models.stamp(r.get("available_at")) or models.stamp(r["kickoff"]) + models.EURO_OT_RESULT_DELAY for r in rows]
    if any(before < available <= day for available in times):
        raise ValueError("The archived rest comparison requires identical available results at both cutoffs")
    early = _probability_and_points("bkeurocup", fixture, rows, before)
    on_day = _probability_and_points("bkeurocup", fixture, rows, day)
    minimum_rest_coefficient = models.euro_parameters()[0]["EuroCup"]["total_candidate"]["coefficients"][3]
    return {"game_id": fixture["id"], "prediction_times_utc": [before.isoformat(), day.isoformat()],
            "known_finals_at_both_cutoffs": sum(at <= before for at in times), "early_replay": early,
            "fixture_day_replay": on_day, "published_total": float(published["candidate_total"]),
            "frozen_minimum_rest_coefficient": minimum_rest_coefficient}


def report():
    directory = models.ARCHIVE / "europe-basketball"
    archive = directory / "frozen_inputs.tar.gz"
    digest = sha256(archive.read_bytes()).hexdigest()
    if digest != json.loads((directory / "source_manifest.json").read_bytes())["archive_sha256"]:
        raise ValueError("Frozen basketball inputs differ from their published manifest")
    forecasts = directory / "game_predictions.csv"
    with forecasts.open(newline="", encoding="utf-8") as source:
        published = {row["game_key"]: row for row in csv.DictReader(source)
                     if row["game_key"] in {"vtb-1081887", "U2026_120"}}
    return {"research_only": True, "frozen_inputs_sha256": digest,
            "published_predictions_sha256": sha256(forecasts.read_bytes()).hexdigest(),
            "vtb_scope": _vtb_comparison(archive, published["vtb-1081887"]),
            "eurocup_rest": _rest_comparison(published["U2026_120"])}


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, allow_nan=False))
