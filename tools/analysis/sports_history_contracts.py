"""Project settled Gamma contracts onto the two registered price-history studies."""

from collections import Counter
from datetime import timedelta
import json
import math
import re
from urllib.parse import parse_qs, urlsplit

from polymarket_alpha_lab.papersim import euro_soccer_markets as soccer
from tools.analysis import polymarket_public_history as http
from tools.analysis import sports_history_inventory as inventory

BASE_SLUG = re.compile(
    r"([a-z0-9]+)-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})(?:-(.*))?"
)


def _list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def contracts(row, league, registry):
    """Return eligible token directions or a specific accounting reason."""
    match = BASE_SLUG.fullmatch(str(row.get("slug")))
    if not match or match[1] != league:
        return [], "other_or_unidentified_league"
    basketball = league in inventory.operating.BASKETBALL
    family = row.get("sportsMarketType")
    if family not in ("moneyline", "totals") or (
        family == "totals" and (basketball or row.get("line") != 2.5)
    ):
        return [], "outside_registered_market"
    kickoff = soccer._utc(row.get("gameStartTime"))
    if not kickoff:
        return [], "kickoff_missing"
    if not http.START <= kickoff < http.END:
        return [], "outside_registered_season"
    if not row.get("closed") or row.get("umaResolutionStatus") != "resolved":
        return [], "unconfirmed_resolution"
    sides = _list(row.get("outcomes"))
    prices = _list(row.get("outcomePrices"))
    tokens = _list(row.get("clobTokenIds"))
    try:
        prices = [float(p) for p in prices]
    except (TypeError, ValueError):
        return [], "unconfirmed_settlement"
    if (
        len(sides) != 2
        or not all(isinstance(s, str) for s in sides)
        or sides[0] == sides[1]
        or len(tokens) != 2
        or tokens[0] == tokens[1]
        or not all(http._number(t, 78) for t in tokens)
        or sorted(prices) != [0, 1]
    ):
        return [], "unconfirmed_settlement"
    base = "-".join(match.groups()[:4])
    event_options = [
        e
        for e in row.get("events") or []
        if isinstance(e, dict) and e.get("slug") in (base, base + "-more-markets")
    ]
    if len(event_options) != 1:
        return [], "event_identity_unverified"
    event = event_options[0]
    if soccer._utc(event.get("startTime")) != kickoff:
        return [], "event_start_mismatch"
    series = {
        str(s.get("id")) for s in event.get("series") or [] if isinstance(s, dict)
    }
    if series and registry[league]["series"] not in series:
        return [], "event_series_mismatch"
    title = (event.get("title") or "").removesuffix(" - More Markets")
    teams = title.split(" vs. ")
    if (
        len(teams) != 2
        or not all(teams)
        or teams[0] == teams[1]
        or match[2] == match[3]
    ):
        return [], "team_identity_unverified"
    label = row.get("groupItemTitle") or ""
    rule = row.get("description") or ""
    suffix = match[5]
    if basketball:
        if suffix is not None or set(sides) != set(teams):
            return [], "basketball_directions_unverified"
        if registry[league]["ordering"] not in ("home", "away"):
            return [], "basketball_ordering_unknown"
        if registry[league]["ordering"] == "away":
            teams.reverse()
        leg_by_label = {teams[0]: "home", teams[1]: "away"}
        family = "basketball_moneyline"
    elif family == "totals":
        if suffix != "total-2pt5" or set(sides) != {"Over", "Under"}:
            return [], "total_directions_unverified"
        if not soccer._matches_rules(rule, *teams, "total_2_5"):
            return [], "regulation_terms_unverified"
        leg_by_label = {"Over": "over", "Under": "under"}
        family = "total_2_5"
    else:
        options = {
            match[2]: ("home", teams[0]),
            match[3]: ("away", teams[1]),
            "draw": ("draw", f"Draw ({title})"),
        }
        if (
            suffix not in options
            or set(sides) != {"Yes", "No"}
            or label != options[suffix][1]
        ):
            return [], "winner_direction_unverified"
        leg = options[suffix][0]
        if not soccer._matches_rules(rule, *teams, leg):
            return [], "regulation_terms_unverified"
        leg_by_label = {"Yes": leg}
        family = "match_winner"
    condition = row.get("conditionId")
    if not isinstance(condition, str) or not re.fullmatch(
        "0x[0-9a-fA-F]{64}", condition
    ):
        return [], "condition_identity_unverified"
    result = []
    for name, price, token in zip(sides, prices, tokens, strict=True):
        if name in leg_by_label:
            result.append(
                {
                    "league": league,
                    "sport": "basketball" if basketball else "football",
                    "market": family,
                    "direction": leg_by_label[name],
                    "fixture_id": base,
                    "home": teams[0],
                    "away": teams[1],
                    "kickoff": kickoff.isoformat(),
                    "condition_id": condition.lower(),
                    "token_id": token,
                    "outcome": int(price),
                }
            )
    return result, None


def catalog(reader):
    reg, registry_receipt = reader.get(http.REGISTRY)
    tags = inventory.league_tags(reg)
    registry = {
        row["sport"]: {"series": str(row["series"]), "ordering": row.get("ordering")}
        for row in reg
        if row.get("sport") in tags
    }
    by_tag = {tag: league for league, tag in tags.items()}
    if len(by_tag) != len(tags):
        raise ValueError("Ambiguous registered league tag")
    result, rejected, pages, counted = {}, Counter(), [], set()

    def record(league, market, receipt):
        family = market.get("sportsMarketType")
        if family not in ("moneyline", "totals") or (
            league in inventory.operating.BASKETBALL and family == "totals"
        ):
            return
        key = (league, str(market["id"]))
        if key in counted:
            return
        counted.add(key)
        candidates, reason = contracts(market, league, registry)
        if reason:
            rejected[league, family, reason] += 1
            return
        for candidate in candidates:
            token = candidate["token_id"]
            if token in result:
                raise ValueError("Duplicate token under multiple registered contracts")
            result[token] = {**candidate, "gamma_receipt": receipt}

    for url in sorted(reader.receipts):
        if url.startswith(http.MARKETS + "?tag_id="):
            params = parse_qs(urlsplit(url).query)
            league = by_tag.get(params["tag_id"][0])
            if league is None:
                continue
            payload, receipt = reader.get(url)
            pages.append(receipt)
            for market in payload:
                record(league, market, receipt)
        elif url.startswith(http.EVENTS + "/"):
            event, receipt = reader.get(url)
            league = str(event.get("slug", "")).partition("-")[0]
            if league in registry:
                pages.append(receipt)
                for market in event.get("markets") or []:
                    record(league, {**market, "events": [event]}, receipt)
    return (
        list(result.values()),
        [
            {"league": k[0], "market_type": k[1], "reason": k[2], "count": n}
            for k, n in sorted(rejected.items())
        ],
        sorted(set(pages)),
        registry_receipt,
    )


def price_url(contract):
    k = soccer._utc(contract["kickoff"])
    return http.prices_history_url(
        contract["token_id"],
        int((k - timedelta(minutes=36)).timestamp()),
        int((k - timedelta(minutes=5)).timestamp()),
    )


def points_at_windows(payload, kickoff):
    if not isinstance(payload, dict) or not isinstance(payload.get("history"), list):
        raise ValueError("Invalid official price-history response")
    samples = {}
    for point in payload["history"]:
        t, p = point.get("t"), point.get("p")
        if (
            type(t) is not int
            or type(p) not in (float, int)
            or not math.isfinite(p)
            or not 0 <= p <= 1
        ):
            raise ValueError("Invalid official price-history sample")
        if t in samples and p != samples[t]:
            raise ValueError("Conflicting prices at the same time")
        samples[t] = p
    k = int(soccer._utc(kickoff).timestamp())
    windows = {}
    for minutes in (30, 5):
        at = k - minutes * 60
        t = max((t for t in samples if 0 <= at - t <= 300), default=None)
        windows[str(minutes)] = {"p": samples[t], "t": t} if t is not None else None
    return windows, len(samples)
