"""OPT-17c(2) and OPT-19b on registered, sealed exchange-book batches."""

import argparse
from collections import defaultdict
from contextlib import closing
import gzip
from hashlib import sha256
import json
from math import exp, floor
from pathlib import Path
from statistics import fmean

from polymarket_alpha_lab.papersim import gates, store_psycopg, strategy_diagnostics
from tools.analysis import sports_handicap_quotes
from tools.historical_replay import handicap_ceiling, sealed_book_sources as sources

REGISTRATION = "afb28e2c0a09836a8b812bd7feb34bbe6b20d018"
RESEARCH = Path("docs/paper-sim/research")
PRIMARY = {"match_winner": ("home", "draw", "away"), "total_2_5": ("over", "under")}


def primary_family(quote):
    if quote["kind"] == "match_winner" and quote["side"] in PRIMARY["match_winner"]:
        return "match_winner"
    if quote["kind"] == "total" and quote["line"] == 2.5:
        return "total_2_5"
    return None


def primary_quotes(window, family, *, require_prices=True):
    quotes = defaultdict(list)
    for quote in window["quotes"]:
        if primary_family(quote) == family:
            quotes[quote["side"]].append(quote)
    sides = PRIMARY[family]
    if any(len(quotes[side]) != 1 for side in sides):
        return []
    legs = [quotes[side][0] for side in sides]
    if len({q["token"] for q in legs}) != len(legs):
        return []
    return legs if not require_prices or all(q["two_sided"] for q in legs) else []


def market_probabilities(legs):
    prices = [(q["bid"] + q["ask"])/2 for q in legs]
    return [q / sum(prices) for q in prices]


def matched_forecast(legs, models, received):
    if not legs:
        return []
    grouped = defaultdict(dict)
    keys = ("market_id", "condition", "token", "kind", "line", "side")
    by_identity = {tuple(q[k] for k in keys): q["side"] for q in legs}
    for prediction in models:
        side = by_identity.get(tuple(prediction[k] for k in keys))
        if side and sources.archive.stamp(prediction["observed_at"]) <= received:
            snapshot = tuple(prediction[k] for k in
                             ("observed_at", "model_at", "model_sha256", "fixture_key", "fixture_revision"))
            if side in grouped[snapshot]:
                raise ValueError("A forecast has two rows for the same leg")
            grouped[snapshot][side] = prediction
    complete = [key for key, group in grouped.items() if len(group) == len(legs)]
    if not complete:
        return []
    latest = max(sources.archive.stamp(k[0]) for k in complete)
    chosen, = (key for key in complete if sources.archive.stamp(key[0]) == latest)
    return [grouped[chosen][q["side"]] for q in legs]


def select_production(game, forecasts):
    selected = {f: None for f in PRIMARY}
    coverage = {f: {"complete_book": False, "forecast_pre_kickoff": False,
                    "timely_bound_forecast": False, "with_score": bool(game["results"])} for f in PRIMARY}
    scores = {tuple(row["score"]) for row in game["results"]}
    if len(scores) > 1:
        raise ValueError("Final scores disagree")
    score = next(iter(scores), None)
    for window in game["windows"]:
        received = sources.archive.stamp(window["received_at"])
        window["production_coverage"] = {}
        for family, sides in PRIMARY.items():
            legs = primary_quotes(window, family, require_prices=False)
            executable = bool(legs and all(q["two_sided"] for q in legs))
            timely = matched_forecast(legs, forecasts, received)
            expected_kind = "total" if family == "total_2_5" else "match_winner"
            forecast_pre_kickoff = {f["side"] for f in forecasts if f["kind"] == expected_kind} >= set(sides)
            coverage[family]["forecast_pre_kickoff"] |= forecast_pre_kickoff
            coverage[family]["timely_bound_forecast"] |= bool(timely)
            coverage[family]["complete_book"] |= executable
            window["production_coverage"][family] = {"complete_book": executable, "timely_bound_forecast": bool(timely)}
            if not (executable and timely and score is not None):
                continue
            h, a = score
            outcome = ("home" if h > a else "away" if h < a else "draw") if family == "match_winner" else (
                "over" if h+a > 2.5 else "under")
            selected[family] = {
                "fixture_id": game["fixture_id"], "league": game["league"], "kickoff": game["kickoff"],
                "block": strategy_diagnostics.kickoff_week(game["kickoff"]), "outcome": sides.index(outcome),
                "directions": sides, "entry": [q["ask"] for q in legs], "fee_rates": [q["fee_rate"] for q in legs],
                "model": [m["probability"] for m in timely], "market": market_probabilities(legs),
                "slot": window["slot"], "book_sha256": window["book_sha256"], "forecast": timely,
            }
    return selected, coverage


def secondary_fair(quote, home, away):
    kind, line, side = (quote[k] for k in ("kind", "line", "side"))
    if kind == "btts" and side in ("yes", "no"):
        positive = (1 - exp(-home)) * (1 - exp(-away))
        return positive if side == "yes" else 1 - positive
    if kind in ("total", "team_total") and line is not None and line % 1 == 0.5 and side in ("over", "under"):
        if kind == "total":
            rate = home + away
        elif quote["team_side"] in ("home", "away"):
            rate = home if quote["team_side"] == "home" else away
        else:
            return None
        under = sum(handicap_ceiling.probabilities(rate)[:floor(line)+1])
        return 1 - under if side == "over" else under
    # A spread may be measured only if the archived rule specifies each team's own signed line.
    if kind == "spread" and quote.get("home_handicap") is not None and side in ("home", "away"):
        home_fair = handicap_ceiling.fair_handicap(home, away, quote["home_handicap"])
        return home_fair if side == "home" else 1 - home_fair
    return None


def measure_secondary(window, margin):
    primary = {family: primary_quotes(window, family) for family in PRIMARY}
    window["complete_primary"] = {family: bool(legs) for family, legs in primary.items()}
    window["secondary_candidates"] = sum(primary_family(q) is None for q in window["quotes"])
    window["secondary_asks"] = sum(primary_family(q) is None and q["usable_ask"] for q in window["quotes"])
    window["measured"] = []
    if not all(primary.values()):
        return
    try:
        home, away = handicap_ceiling.intensities(market_probabilities(primary["match_winner"]),
                                                   market_probabilities(primary["total_2_5"])[0])
    except ValueError:
        window["conversion_gap"] = "primary_prices_outside_independent_poisson_range"
        return
    window["implied_goals"] = [home, away]
    for q in window["quotes"]:
        if primary_family(q) or not q["usable_ask"]:
            continue
        fair = secondary_fair(q, home, away)
        if fair is None:
            continue
        fee = gates.fee_cost(q["ask"], q["fee_rate"])
        window["measured"].append({
            **{k: q[k] for k in ("market_id","condition","token","kind","line","team_side","side","ask","ask_size")},
            "fair": fair, "fee_rate": q["fee_rate"], "fee": fee, "margin": margin,
            "net_difference": fair-q["ask"]-fee-margin, "visible_ask_usd": q["ask"]*q["ask_size"],
        })


def aggregate(windows):
    measurements = [row for window in windows for row in window["measured"]]
    positive = [row for row in measurements if row["net_difference"] > 0]
    differences = sorted(row["net_difference"] for row in measurements)
    return {
        "windows": len(windows), "both_primary_complete": sum(all(w["complete_primary"].values()) for w in windows),
        "with_secondary_ask": sum(bool(w["secondary_asks"]) for w in windows),
        "both_primary_and_secondary_ask": sum(all(w["complete_primary"].values()) and bool(w["secondary_asks"]) for w in windows),
        "measured_windows": sum(bool(w["measured"]) for w in windows), "measured_directions": len(measurements),
        "difference_5_50_95_per_share": [strategy_diagnostics.percentile(differences,p) for p in (.05,.5,.95)] if differences else None,
        "positive_directions": len(positive), "positive_visible_ask_usd_sum": sum(r["visible_ask_usd"] for r in positive),
        "positive_average_difference_per_share": fmean(r["net_difference"] for r in positive) if positive else None,
        "positive_range_per_share": [min(r["net_difference"] for r in positive), max(r["net_difference"] for r in positive)] if positive else None,
    }


def supplemental_handicap():
    data = sports_handicap_quotes.replay(RESEARCH / "handicap-markets-20261130")
    if not sources.START <= sources.archive.stamp(data["received_at"]) <= sources.END:
        raise ValueError("Supplemental handicap evidence outside the registered cutoff")
    return {"book_sha256": data["batch_sha256"], "received_at": data["received_at"], "markets": [
        {"sport": r["sport"], "market_id": r["market_id"], "event": r["event"], "sides": len(r["sides"]),
         "exclusion": "no_primary_in_same_request" if r["sport"] == "football" else "basketball_outside_football_conversion"}
        for r in data["markets"]], "included_in_fixed_window_denominators": False}


def save_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n")


def report(study, output, *, study_originals=sources.archive.Originals):
    benchmark_bytes = (RESEARCH/"full-review-20261201"/"handicap-ceiling.json").read_bytes()
    benchmark = json.loads(benchmark_bytes)
    if benchmark["registration"] != REGISTRATION or not 0 <= benchmark["absolute_error_90"] < 1:
        raise ValueError("Missing the registered OPT-19a error allowance")
    margin = benchmark["absolute_error_90"]
    with closing(store_psycopg.connect_managed(study)) as conn:
        conn.read_only = True
        originals = study_originals(conn)
        docs, excluded = sources.window_documents(conn)
        if hasattr(originals, "prefetch_windows"):
            originals.prefetch_windows(doc for group in docs.values() for doc in group)
        results = sources.study_results(conn, originals, docs)
        with closing(store_psycopg.connect_sports_paper_peer(read_only=True)) as peer:
            models = sources.operating_observations(peer, docs, results)
        games = []
        for identity, slots in sorted(docs.items()):
            if len({s["slot"] for s in slots}) != len(slots):
                raise ValueError("Duplicate fixture and fixed window")
            history = []
            windows = [sources.extract_window(doc, originals, history) for doc in
                       sorted(slots, key=lambda s: sources.archive.stamp(s["received_at"]))]
            game = dict(zip(sources.IDENTITY, identity, strict=True))
            game.update(windows=windows, results=results[identity])
            game["production"], game["production_coverage"] = select_production(game, models[identity])
            for w in windows:
                measure_secondary(w, margin)
            games.append(game)

    registers = {"registration": REGISTRATION, "registration_main_received_at": "2026-12-01T11:42:48Z",
                 "fx63_scope_commit": "94a046f4", "fixed_window_start": sources.START.isoformat(),
                 "sealed_through": sources.END.isoformat(), "football_fixtures": len(games),
                 "excluded_basketball_by_league": excluded}
    raw = gzip.compress(json.dumps(games, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(), mtime=0)
    (output/"book-windows.json.gz").write_bytes(raw)
    registers["fixture_file_sha256"] = sha256(raw).hexdigest()
    all_windows = [w for g in games for w in g["windows"]]
    strata = defaultdict(list)
    for g in games:
        for w in g["windows"]:
            strata[g["league"],w["slot"]].append(w)
    report19 = {**registers, "opt19a_report_sha256": sha256(benchmark_bytes).hexdigest(), "opt19a_abs_error_90": margin,
                "overall": aggregate(all_windows), "by_league_window": {
                    f"{league}/{slot}": aggregate(values) for (league,slot),values in sorted(strata.items())},
                "unique_fixtures_with_measurable_directions": sum(any(w["measured"] for w in g["windows"]) for g in games),
                "supplemental_spread_batch": supplemental_handicap()}
    save_json(output/"book-ceiling.json", report19)
    report17 = dict(registers)
    for family in PRIMARY:
        selected = [g["production"][family] for g in games if g["production"][family]]
        coverage = [g["production_coverage"][family] for g in games]
        report17[family] = {
            "fixtures": len(coverage), "windows": len(all_windows),
            "complete_executable_book_fixtures": sum(c["complete_book"] for c in coverage),
            "missing_complete_book": sum(not c["complete_book"] for c in coverage),
            "missing_pre_kickoff_model": sum(not c["forecast_pre_kickoff"] for c in coverage),
            "missing_timely_bound_model": sum(not c["timely_bound_forecast"] for c in coverage),
            "missing_result": sum(not c["with_score"] for c in coverage), "intersection": len(selected),
            "selected_fixtures": [{"league": r["league"], "fixture_id": r["fixture_id"], "slot": r["slot"],
                                   "book_sha256": r["book_sha256"]} for r in selected],
            "by_league_window": {f"{league}/{slot}": {
                "windows": len(values), "complete_book": sum(w["production_coverage"][family]["complete_book"] for w in values),
                "timely_bound_model": sum(w["production_coverage"][family]["timely_bound_forecast"] for w in values)}
                for (league, slot), values in sorted(strata.items())},
            "tables": strategy_diagnostics.tables(selected)}
    save_json(output/"book-production-tables.json", report17)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--study-books", choices=("origin", "center"), default="center")
    args = parser.parse_args()
    if args.study_books == "center":
        from tools.historical_replay.book_history_inputs import StudyPolymarketOriginals
        report(args.study, args.output, study_originals=StudyPolymarketOriginals)
    else:
        report(args.study, args.output)
