"""Settle a sealed one-share handicap research scenario from two registered final responses."""

import argparse
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

from polymarket_alpha_lab.papersim import bbl_calendar, euro_soccer_store as study, snapshots
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import bbl, models, public_data as common, research
from polymarket_alpha_lab.papersim.football_admission.calendar import details_url
from polymarket_alpha_lab.papersim.football_evidence import clubs, collect
from polymarket_alpha_lab.papersim.operating_sports_capture import MarketStore
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

from .handicap_review import preview
from .sports_handicap_quotes import registered


def _stored(lookup, digest, kind):
    row = lookup(digest)
    if row is None:
        raise ValueError("study snapshot missing")
    raw = bytes(row["content"])
    if (row["kind"] != kind or row["content_sha256"] != digest
            or sha256(raw).hexdigest() != digest or len(raw) != row["byte_length"]):
        raise ValueError("study snapshot kind, digest or length mismatch")
    return row


def _verified_pregame(directory, lookup):
    fixtures = json.loads((directory / "fixtures.json").read_bytes())
    manifest = json.loads((directory / "manifest.json").read_bytes())
    review = preview(directory, fixtures)
    if review != json.loads((directory / "review.json").read_bytes()):
        raise ValueError("exported decision differs from pregame replay")
    seals = json.loads((directory / "research-receipt.json").read_bytes())
    times = []
    base = ("spread-research/v1/" + manifest["books"]["receipt_sha256"] if "books" in manifest else
            "spread-research/v1/discovery/" + common.document_digest([manifest, fixtures]))
    for suffix, value in (("inputs", {"fixtures": fixtures, "manifest": manifest}), ("review", review)):
        key = f"{base}/{suffix}"
        canonical = study.document_bytes(key, value)
        digest = sha256(canonical).hexdigest()
        if seals[suffix] != {"key": key, "sha256": digest}:
            raise ValueError("pregame file differs from research seal")
        row = _stored(lookup, digest, study._DOCUMENT)
        if row["source"] != study._document_source(key) or row["content"] != canonical:
            raise ValueError("research seal source or content mismatch")
        times.append(row["fetched_at"])
    reference_time = common.stamp(review["received_at"])
    if times[1] < times[0] or reference_time is not None and reference_time > times[0]:
        raise ValueError("research seal times precede inputs")
    return fixtures, manifest, review, times[1]


def _response(lookup, digest, urls, earliest, as_of):
    row = _stored(lookup, digest, study._RECEIPT)
    receipt = json.loads(bytes(row["content"]))
    request = receipt["request"]
    url = request.get("url")
    source = study._NAMESPACE + "/requests/" + common.document_digest(request)
    if (url not in urls or request != MarketStore.validate_request(url, None)
            or receipt["namespace"] != study._NAMESPACE or row["source"] != source
            or receipt["request_key"] != source):
        raise ValueError("final receipt is for a different source or fixture")
    requested, received = common.stamp(receipt["requested_at"]), common.stamp(receipt["received_at"])
    if (requested is None or received is None or row["fetched_at"] != received
            or not earliest <= requested <= received <= as_of):
        raise ValueError("final receipt time outside observation window")
    body = _stored(lookup, receipt["body_sha256"], study._RAW)
    # Identical public bytes can first have been registered by a different request.
    if body["fetched_at"] > received:
        raise ValueError("final body first registered after receipt")
    raw = bytes(body["content"])
    if request.get("response_media_type") == "text/html":
        return bbl_calendar._page(SimpleNamespace(raw=raw)), received, url
    return json.loads(raw), received, url


def _official_urls(fixture):
    if fixture.get("sport", "football") == "football":
        return (details_url(fixture["fixture_id"]),)
    ref = fixture["basketball_official"]
    league = fixture["league"]
    if league == "nba" and ref["provider"] == "espn:nba" and common.numeric_id(ref["id"]):
        return (f"{research.ESPN}/nba/summary?event={ref['id']}",)
    if league in models.EURO_CODES and ref["provider"] == "euroleague":
        code = models.EURO_CODES[league]
        match = re.fullmatch(code + r"(\d{4})_([1-9]\d{0,3})", ref["id"])
        if match and ref.get("season_year", int(match[1])) == int(match[1]):
            base = f"{research.EUROLEAGUE}/{code}/seasons/{code}{match[1]}/games"
            return (f"{base}/{match[2]}", base)
    if league == "bkvtb" and ref["provider"] == "vtb" and type(ref.get("season_year")) is int:
        return (f"{research.VTB}/{ref['season_year'] + 1}/matches?limit=1000",)
    if league == "bkbbl" and ref["provider"] == bbl.PROVIDER and type(ref.get("season_year")) is int:
        return tuple(bbl_calendar.CLUB + ref[k] for k in ("home_id", "away_id") if common.numeric_id(ref[k]))
    return ()


def _bbl_result(ref, page, url):
    # The club's official results page exposes Q1 through the last overtime period.
    club = common.record(page.get("seasonTeam"))
    if (str(club.get("teamId")) != url.removeprefix(bbl_calendar.CLUB)
            or club.get("seasonId") != ref["season_year"]):
        return None
    games = common.rows(common.record(page.get("games")).get("items"))
    rows = [game for game in games if common.numeric_id(game.get("id")) == ref["id"]]
    if len(rows) != 1:
        return None
    game = rows[0]
    if (game.get("competition") != "BBL" or game.get("status") != "OFFICIAL" or game.get("seasonId") != ref["season_year"]
            or any(type(game.get(key)) not in (int, bool) or game[key] != 0 for key in ("isHidden", "isTBD"))
            or any(common.record(game.get(k)).get("isForeign") is not False for k in ("homeTeam", "guestTeam"))):
        return None
    score = bbl._full_time(game)
    if score is None:
        return None
    return {"id": ref["id"], "provider": bbl.PROVIDER, "state": "final", "kickoff": game.get("scheduledTime"),
            "home_id": common.numeric_id(game["homeTeam"].get("teamId")),
            "away_id": common.numeric_id(game["guestTeam"].get("teamId")),
            "home_score": score[0], "away_score": score[1], "overtime": score[2]}


def _nba_cancelled_before_play(payload):
    """ESPN also maps abandoned games to 'cancelled'. Only an explicit zero-period cancellation qualifies."""
    header = payload["header"]
    game, = header["competitions"]  # _espn_fixture already verified the game and both participants.
    status = game["status"]
    state = status["type"]
    if (state.get("name") not in ("STATUS_CANCELED", "STATUS_CANCELLED")
            or state.get("state") not in ("pre", "post") or type(state.get("completed")) is not bool
            or type(status.get("period")) is not int or status["period"] != 0
            or any(payload.get(field) for field in ("plays", "scoringPlays", "keyEvents"))):
        return False
    flags = ("awarded", "forfeit", "forfeited", "forfeiting", "winner")
    parties = [header, game, status, state, *game["competitors"]]
    if any(item.get(flag) for item in parties for flag in flags):
        return False
    descriptions = [str(item.get(field, "")) for item in [payload, *parties]
                    for field in ("notes", "description", "detail", "shortDetail", "reason")]
    if re.search(r"abandon|postpon|suspend|delay|award|forfeit|adjudicat", " ".join(descriptions), re.I):
        return False
    return all(team.get("linescores") in (None, []) and team.get("score") in (None, "0", 0)
               and not isinstance(team.get("score"), bool) for team in game["competitors"])


def _official_result(fixture, payload, at, url):
    kickoff = common.stamp(fixture["kickoff"])
    if not isinstance(payload, dict):
        return None
    if fixture.get("sport", "football") == "football":
        general, status, identity = clubs._prematch_identity(payload)
        if not all(identity) or identity != collect._foot_id(fixture):
            return None
        score = collect._regulation_result((payload, general, status, at), kickoff)
        if score is not None:
            return {"state": "final", "home_score": score[0], "away_score": score[1]}
        if (common.stamp(general.get("matchTimeUTCDate")) == kickoff and common.stamp(status.get("utcTime")) == kickoff
                and status.get("cancelled") is True and status.get("started") is False
                and status.get("awarded") is not True and not status.get("scoreStr")
                and payload.get("ongoing") is False):
            return {"state": "cancelled"}
        return None

    ref = fixture["basketball_official"]
    if fixture["league"] == "nba":
        official = research._espn_fixture(common.record(payload.get("header")), summary=True)
    elif fixture["league"] == "bkbbl":
        official = _bbl_result(ref, payload, url)
    else:
        parser = models.vtb_fixture if fixture["league"] == "bkvtb" else models.eurocl_fixture
        if url.endswith("/games") or fixture["league"] == "bkvtb":
            games = payload.get("data")
            count = payload.get("total", common.record(payload.get("meta")).get("count"))
            if not isinstance(games, list) or type(count) is not int or len(games) != count:
                return None
            key = "matchId" if fixture["league"] == "bkvtb" else "identifier"
            matching = [game for game in common.rows(games) if str(game.get(key)) == ref["id"]]
            if len(matching) != 1:
                return None
            payload = matching[0]
        official = parser(payload)
    if (not official or any(official[key] != ref[key] for key in ("id", "provider", "home_id", "away_id"))
            or common.stamp(official["kickoff"]) != kickoff):
        return None
    if official["state"] == "cancelled" and fixture["league"] == "nba" and _nba_cancelled_before_play(payload):
        return {"state": "cancelled"}
    if at <= kickoff or official["state"] != "final" or type(official["overtime"]) is not bool:
        return None
    return {key: official[key] for key in ("state", "home_score", "away_score", "overtime")}


def _same_teams(original, terminal):
    keys = ("ordering", "id", "name")
    def sides(event):
        return [tuple(team.get(k) for k in keys) for team in common.rows(event.get("teams"))]
    first, last = sides(original), sides(terminal)
    return len(last) == len(first) and all(team in last for team in first)


def _terminal_price(original, event, fill, received, earliest_close):
    if (not isinstance(event, dict) or any(original.get(key) != event.get(key) for key in ("id", "slug", "gameId"))
            or common.stamp(original["startTime"]) != common.stamp(event.get("startTime"))
            or not _same_teams(original, event)):
        return None
    market_id = fill["market_id"]
    previous, = (m for m in original["markets"] if m["id"] == market_id)
    matching = [m for m in common.rows(event.get("markets")) if m.get("id") == market_id]
    if len(matching) != 1:
        return None
    final = matching[0]
    keys = ("conditionId", "slug", "question", "description", "resolutionSource", "line", "sportsMarketType")
    if (any(previous.get(key) != final.get(key) for key in keys)
            or common.stamp(previous["gameStartTime"]) != common.stamp(final.get("gameStartTime"))):
        return None
    try:
        pairs = common._contract_pairs(final)
    except (TypeError, ValueError):
        return None
    if dict(pairs) != dict(common._contract_pairs(previous)):
        return None
    terminal = research._terminal(final, received)
    if terminal is None or terminal[1] < earliest_close:
        return None
    index = pairs.index((fill["team"], fill["token_id"]))
    return terminal[0][index], previous["description"]


def _settled_payout(fill, official, description):
    if official["state"] == "cancelled":
        # Only the explicit pre-start cancellation clause. Abandonment and delay remain pending.
        if re.search(r"If the game is cancel(?:l)?ed(?:, [^.\n]*?)?, this market will resolve 50-50\.",
                     description, flags=re.I):
            return 0.5
        return None
    margin = official["home_score"] - official["away_score"]
    if fill["side"] == "away":
        margin = -margin
    return float(margin + fill["handicap"] > 0)


def settle(directory, market_id, side, *, lookup, gamma_receipt_sha256=None, official_receipt_sha256=None, as_of):
    """Read the sealed study observation and return net units per share only on independent agreement."""
    if side not in ("home", "away") or not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("expected home or away and a timezone-aware observation cutoff")
    fixtures, manifest, review, sealed_at = _verified_pregame(directory, lookup)
    matches = [row for row in review["markets"] if row["market_id"] == market_id]
    if len(matches) != 1:
        raise ValueError("market absent or ambiguous in pregame observation")
    market = matches[0]
    if not sealed_at < common.stamp(market["kickoff"]) or as_of < sealed_at:
        raise ValueError("pregame decision registered too late or after observation cutoff")
    selected = next((row for row in market["sides"] if row.get("side") == side), {})
    fill = selected.get("hypothetical_fill")
    result = {"schema": "spread-research-outcome/v1", "market_id": market_id, "side": side,
              "research_only": True, "amount_cny": 0, "formal_entry": False, "fill": fill,
              "as_of": common.utc_iso(as_of), "status": "pending", "reason": None,
              "gamma_receipt_sha256": gamma_receipt_sha256, "official_receipt_sha256": official_receipt_sha256,
              "payout_per_share": None, "gross_pnl_per_share": None, "net_pnl_per_share": None}
    if fill is None:
        return dict(result, status="no_entry", reason=market["blockers"] or selected.get("price_checks_failed"))
    if not (gamma_receipt_sha256 and official_receipt_sha256):
        return dict(result, reason="requires_registered_official_result_and_terminal_market")
    fixture, = (row["fixture"] for row in fixtures if row["sha256"] == fill["fixture_snapshot_sha256"])
    entry, = (row for row in manifest["markets"] if row["market_id"] == market_id)
    original, _ = registered(directory, entry)
    urls = _official_urls(fixture)
    if not urls:
        return dict(result, reason="unsupported_official_result_source")
    kickoff = common.stamp(fill["kickoff"])
    gamma, gamma_at, _ = _response(lookup, gamma_receipt_sha256, (pm.GAMMA_EVENTS_URL + "/" + original["id"],),
                                  sealed_at, as_of)
    payload, official_at, official_url = _response(lookup, official_receipt_sha256, urls, sealed_at, as_of)
    official = _official_result(fixture, payload, official_at, official_url)
    earliest_close = sealed_at if official and official["state"] == "cancelled" else kickoff
    terminal = _terminal_price(original, gamma, fill, gamma_at, earliest_close)
    if not official or terminal is None:
        return dict(result, reason="unverified_official_result" if not official else "unverified_terminal_contract")
    payout = _settled_payout(fill, official, terminal[1])
    if payout != terminal[0]:
        return dict(result, reason="official_result_and_terminal_payout_disagree", official_result=official)
    gross = Decimal(str(payout)) - Decimal(str(fill["entry_price"]))
    return dict(result, status="settled", outcome={1: "win", 0: "loss", 0.5: "split"}[payout],
                official_result=official, payout_per_share=payout, gross_pnl_per_share=float(gross),
                net_pnl_per_share=float(gross - Decimal(str(fill["fee_per_share"]))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="sealed export from handicap_capture")
    parser.add_argument("--study-root", type=Path, required=True, help="operator's managed study checkout")
    parser.add_argument("--market-id", required=True)
    parser.add_argument("--side", choices=("home", "away"), required=True)
    parser.add_argument("--gamma-receipt", help="registered terminal Gamma event receipt SHA-256")
    parser.add_argument("--official-receipt", help="registered independent result receipt SHA-256")
    parser.add_argument("--as-of", help="timezone-aware evidence cutoff (default now)")
    args = parser.parse_args()
    as_of = common.stamp(args.as_of) if args.as_of else datetime.now(UTC)
    with closing(connect_managed(args.study_root)) as conn:
        conn.read_only = True
        result = settle(args.directory, args.market_id, args.side, lookup=lambda digest: snapshots.read_snapshot(conn, digest),
                        gamma_receipt_sha256=args.gamma_receipt, official_receipt_sha256=args.official_receipt, as_of=as_of)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
