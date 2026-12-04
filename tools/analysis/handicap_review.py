"""Review a registered, pregame two-sided handicap book and its fixture revisions."""

import argparse
from datetime import timedelta
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import fees, sports_paper_pricing
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.basketball_study.research import EXPLICIT_OT
from polymarket_alpha_lab.papersim.football_admission.inputs import BOOK_AGE as FOOTBALL_BOOK_AGE

from .handicap_discovery import fixture_event_view, replay_coverage
from .handicap_probabilities import fixture_probabilities
from .sports_handicap_quotes import registered_reader, replay


BOOK_AGE = {"football": FOOTBALL_BOOK_AGE, "basketball": timedelta(minutes=2)}


def _snapshot_index(snapshots):
    if not isinstance(snapshots, (list, tuple)):
        raise ValueError("expected fixture snapshot list")
    by_event = {}
    for row in snapshots:
        fixture = row["fixture"]
        observed = common.stamp(row["observed_at"])
        signed = {"fixture": fixture, "observed_at": row["observed_at"]}
        if "registered_fixture_id" in row:
            signed["registered_fixture_id"] = row["registered_fixture_id"]
        if observed is None or not isinstance(fixture, dict) or common.document_digest(signed) != row["sha256"]:
            raise ValueError("fixture snapshot time or digest invalid")
        key = (fixture.get("sport", "football"), fixture["base_slug"])
        revisions = by_event.setdefault(key, {})
        if observed in revisions and revisions[observed]["sha256"] != row["sha256"]:
            raise ValueError("conflicting fixture snapshots at same time")
        revisions[observed] = row
    return by_event


def _priced_side(market, side, forecast, fixture, cutoff, batch_digest, snapshot_digest):
    prediction = forecast["sides"][side]
    book, = (row for row in market["sides"] if row["token_id"] == prediction["token_id"])
    if prediction["team"] != book["team"] or prediction["handicap"] != book["handicap"]:
        raise ValueError("model and book disagree on the team or handicap")
    quote = sports_paper_pricing.evaluate_candidate(
        prediction, [(book["ask"], book["ask_size"])], news=None, fee_rate=market["taker_fee_rate"])
    if quote is None:
        raise ValueError("invalid model probabilities, best ask or fee")
    blockers = [name for name in quote.decision.failed if name != "news_concordant"]
    if book["ask_size"] < 1:
        blockers.append("less_than_one_share_at_best_ask")
    unit_fee = fees.fee_per_share(quote.entry_price, market["taker_fee_rate"])
    result = {
        **book, **prediction, "side": side, "worst_edge": quote.worst_variant_edge,
        "variant_spread": quote.variant_spread, "adjusted_net_edge": quote.exec_edge_haircut,
        "fee_per_share": unit_fee, "price_checks_failed": blockers,
        "news_check": "not_assessed", "hypothetical_fill": None,
    }
    if not blockers:
        official = fixture.get("basketball_official", {}) if market["sport"] == "basketball" else {
            "id": fixture["fixture_id"], "home_id": fixture["fotmob_home_id"], "away_id": fixture["fotmob_away_id"]}
        result["hypothetical_fill"] = {
            "schema": "spread-research-fill/v1", "sport": market["sport"], "fixture_id": forecast["fixture_id"],
            "fixture_home": fixture["home"], "fixture_away": fixture["away"], "team": prediction["team"],
            "side": side, "handicap": prediction["handicap"], "token_id": prediction["token_id"],
            "kickoff": market["kickoff"], "settlement_scope": market["settlement_scope"],
            "official_fixture_id": official["id"], "official_home_id": official["home_id"],
            "official_away_id": official["away_id"], "condition_id": forecast["condition_id"],
            "market_id": market["market_id"], "event_slug": market["event"], "market_slug": market["market"],
            "entry_as_of": common.utc_iso(cutoff), "entry_price": quote.entry_price, "fee_per_share": unit_fee,
            "batch_sha256": batch_digest, "model_sha256": forecast["model_sha256"],
            "fixture_snapshot_sha256": snapshot_digest, "quantity_shares": 1, "amount_cny": 0,
        }
    return result


def preview(directory, snapshots=()):
    """Recompute one-share price-screen scenarios and every omitted market from original bytes."""
    manifest = json.loads((directory / "manifest.json").read_bytes())
    by_event = _snapshot_index(snapshots)
    read_registered = registered_reader(directory)
    coverage = replay_coverage(manifest, snapshots, read_registered) if "fixture_discovery" in manifest else None
    if "books" not in manifest:
        if not coverage or manifest["markets"]:
            raise ValueError("market selections require a registered book batch")
        return {"received_at": None, "batch_sha256": None, "markets": [], "research_only": True,
                "amount_cny": 0, "formal_entries": 0, "one_share_scenarios": 0, "fixture_discovery": coverage}
    archive = replay(directory, allow_missing_books=True, read_registered=read_registered)
    cutoff = common.stamp(archive["received_at"])
    markets = []
    for listing, entry in zip(archive["markets"], manifest["markets"], strict=True):
        sport = listing["sport"]
        blockers = []
        row = {**listing, "blockers": blockers, "sides": [
            dict(book, hypothetical_fill=None) for book in listing["sides"]],
            "formal_entry": False, "amount_cny": 0,
            "admission": "football_spread_flagged_only" if sport == "football" else "no_basketball_spread_admission"}
        markets.append(row)
        if listing["settlement_scope"] != ("90_minutes_plus_stoppage" if sport == "football" else EXPLICIT_OT):
            blockers.append(listing["settlement_scope"])
        if listing["taker_fee_rate"] is None:
            blockers.append("unverified_fee")
        if any("quote_error" in s for s in listing["sides"]):
            blockers.append("unavailable_two_sided_book")
        elif any(cutoff - common.stamp(s["exchange_time"]) > BOOK_AGE[sport] for s in listing["sides"]):
            blockers.append("stale_two_sided_book")
        revisions = by_event.get((sport, listing["event"].removesuffix("-more-markets")), {})
        observed = max((at for at in revisions if at <= cutoff), default=None)
        if observed is None:
            blockers.append("no_pregame_fixture_snapshot_at_quote")
            continue
        snapshot = revisions[observed]
        fixture = fixture_event_view(snapshot["fixture"], manifest.get("fixture_event_method"))
        if not fixture.get("model"):
            blockers.append("missing_pregame_model")
            continue
        model_at = common.stamp(fixture["model"].get("observed_at"))
        if model_at is None or model_at > observed:
            blockers.append("model_unavailable_at_fixture_snapshot")
            continue
        event, _ = read_registered(entry)
        market, = (m for m in event["markets"] if m["id"] == listing["market_id"])
        try:
            forecast = fixture_probabilities(fixture, event, market, as_of=cutoff, include_conditional=True)
        except ValueError as error:
            if str(error) not in blockers:
                blockers.append(str(error))
            continue
        if "registered_fixture_id" in snapshot:
            forecast["fixture_id"] = snapshot["registered_fixture_id"]
        if "assumed_score_scope" in forecast:
            row["conditional_forecast"] = forecast
        else:
            row["forecast"] = forecast
        row["fixture_snapshot_sha256"] = snapshot["sha256"]
        row["fixture_observed_at"] = snapshot["observed_at"]
        if not blockers:
            row["sides"] = [_priced_side(listing, side, forecast, fixture, cutoff, archive["batch_sha256"],
                                         snapshot["sha256"]) for side in ("home", "away")]
    report = {"received_at": archive["received_at"], "batch_sha256": archive["batch_sha256"],
              "markets": markets, "research_only": True, "amount_cny": 0, "formal_entries": 0,
              "one_share_scenarios": sum(s["hypothetical_fill"] is not None for m in markets for s in m["sides"])}
    if coverage:
        report["fixture_discovery"] = coverage
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="registered market and batch export")
    parser.add_argument("--fixture-snapshots", type=Path, help="use a separate fixture revision export")
    args = parser.parse_args()
    source = args.fixture_snapshots or args.directory / "fixtures.json"
    snapshots = json.loads(source.read_bytes()) if args.fixture_snapshots or source.exists() else []
    print(json.dumps(preview(args.directory, snapshots), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
