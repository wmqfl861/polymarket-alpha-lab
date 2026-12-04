"""Match current spread contracts to their registered fixtures and deduplicate event listings."""
from collections import Counter

from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.football_evidence import public_data as football

from .sports_handicap_quotes import handicap


ROOT_EVENT_METHOD = "registered-events-and-root/v2"


def fixture_event_view(fixture, method):
    """Resolve the separately registered parent without modifying the retained fixture or its model."""
    if method is None:
        return fixture
    if method != ROOT_EVENT_METHOD:
        raise ValueError("unknown spread fixture event method")
    if fixture.get("root_event_id") in (None, ""):
        return fixture
    root, base = common.numeric_id(fixture["root_event_id"]), fixture.get("base_slug")
    if not root or root == "0" or not isinstance(base, str) or not base:
        raise ValueError("invalid registered root event identity")
    events = common.rows(fixture.get("events"))
    matched = [ref for ref in events if common.numeric_id(ref.get("id")) == root or ref.get("slug") == base]
    if any(common.numeric_id(ref.get("id")) != root or ref.get("slug") != base for ref in matched):
        raise ValueError("conflicting registered root event identity")
    if matched:
        return fixture
    return dict(fixture, events=[{"id": root, "slug": base}, *events])


def check_fixture_event(fixture, ref, event, *, legacy_selection=False):
    # Historical explicit selections may only retain the fixture's base slug and Gamma event ID.
    slug = event.get("slug")
    base = fixture.get("base_slug")
    kickoff = common.stamp(event.get("startTime"))
    game_id = common.numeric_id(event.get("gameId"))
    teams = common.rows(event.get("teams"))
    if (not isinstance(base, str) or not base or slug not in (base, base + "-more-markets")
            or ("slug" in ref or not legacy_selection) and ref.get("slug") != slug
            or ("league" in fixture or not legacy_selection) and slug.partition("-")[0] != fixture.get("league")
            or common.record(event.get("sport")).get("sport", slug.partition("-")[0]) != slug.partition("-")[0]
            or ("state" in fixture or not legacy_selection) and fixture.get("state") != "scheduled"
            or not kickoff or ("kickoff" in fixture or not legacy_selection) and common.stamp(fixture.get("kickoff")) != kickoff
            or not game_id or ("game_id" in fixture or not legacy_selection) and common.numeric_id(fixture.get("game_id")) != game_id
            or common._gamma_state(event) != "scheduled" or event.get("active") is not True
            or event.get("closed") is not False or event.get("archived") is True
            or not isinstance(event.get("markets"), list) or len(teams) != 2 or teams != event.get("teams")
            or {team.get("ordering") for team in teams} != {"home", "away"}):
        raise ValueError("registered Gamma event and scheduled fixture disagree")
    for team in teams:
        side = team["ordering"]
        team_id = fixture.get(side + "_id")
        if (not team.get("name") or (team_id is not None and (
                not common.numeric_id(team_id) or common.numeric_id(team.get("id")) != common.numeric_id(team_id)))
                or (side in fixture or not legacy_selection) and (not fixture.get(side) or not football._same_gamma_team(
                    {"id": team_id, "name": fixture[side]}, team))):
            raise ValueError("registered Gamma event and fixture teams disagree")


def _line_signature(fixture_id, market):
    # Mirrored events may have different volume, prices or update times. Compare the contract and tradability.
    fields = ("conditionId", "slug", "sportsMarketType", "question", "line", "description", "gameStartTime",
              "resolutionSource", "feesEnabled", "feeType", "feeSchedule", "active", "closed", "archived",
              "acceptingOrders", "enableOrderBook", "cancelled", "canceled", "postponed", "live", "ended")
    try:
        pairs = sorted(common._contract_pairs(market))
    except ValueError:
        pairs = [market.get("outcomes"), market.get("clobTokenIds")]
    return common.document_digest([fixture_id, {k: market.get(k) for k in fields}, pairs])


def discover(fixture_rows, fixture_ids, get_event, *, event_method=None):
    picks, coverage, conditions, market_ids = [], {}, {}, {}
    for fixture_id in sorted(set(fixture_ids)):
        fixture = fixture_event_view(fixture_rows[fixture_id]["fixture"], event_method)
        base = fixture["base_slug"]
        detail = {"events": [], "market_ids": [], "unverified_market_ids": []}
        coverage[fixture_id] = detail
        refs = {}
        for ref in common.rows(fixture.get("events")):
            if ref.get("slug") in (base, base + "-more-markets"):
                event_id = common.numeric_id(ref.get("id"))
                if not event_id or refs.setdefault(event_id, ref)["slug"] != ref["slug"]:
                    raise ValueError("invalid or conflicting registered fixture event")
        if len({ref["slug"] for ref in refs.values()}) != len(refs):
            raise ValueError("conflicting Gamma event IDs for the same fixture slug")
        selected_conditions = set()
        for event_id, ref in refs.items():
            event, archive = get_event(event_id)
            if common.numeric_id(event.get("id")) != event_id:
                raise ValueError("registered Gamma event and response ID disagree")
            check_fixture_event(fixture, ref, event)
            detail["events"].append(archive)
            listed_ids = Counter(common.numeric_id(m.get("id")) for m in common.rows(event["markets"]))
            for market in common.rows(event["markets"]):
                if market.get("sportsMarketType") != "spreads":
                    continue
                market_id = common.numeric_id(market.get("id"))
                condition = market.get("conditionId")
                signature = _line_signature(fixture_id, market)
                if market_id and market_ids.setdefault(market_id, signature) != signature:
                    raise ValueError("conflicting records for a Gamma spread market")
                if isinstance(condition, str) and condition and conditions.setdefault(condition.casefold(), signature) != signature:
                    raise ValueError("conflicting records for a spread condition")
                if not common._open_market(market):
                    continue
                try:
                    if (not isinstance(market.get("id"), str) or not market_id or listed_ids[market_id] != 1
                            or common.stamp(market.get("gameStartTime")) != common.stamp(fixture["kickoff"])):
                        raise ValueError("ambiguous market or game time")
                    handicap(event, market, fixture.get("sport", "football"))
                except (ValueError, KeyError, TypeError, AttributeError):
                    detail["unverified_market_ids"].append(market_id)
                    continue
                if condition not in selected_conditions:
                    picks.append((fixture_id, event_id, market_id))
                    detail["market_ids"].append(market_id)
                    selected_conditions.add(condition)
        detail["status"] = ("spreads_found" if detail["market_ids"] else
                            "no_supported_open_spread" if refs else "no_registered_fixture_event")
    return picks, coverage


def replay_coverage(manifest, snapshots, read_registered):
    """Recover the selected or absent fixture lines from each registered Gamma response."""
    coverage = manifest["fixture_discovery"]
    fixtures = {row.get("registered_fixture_id", row["fixture"]["id"]): row for row in snapshots}
    if not coverage or set(coverage) != set(fixtures) or len(fixtures) != len(snapshots):
        raise ValueError("discovered fixtures and registered fixture inputs differ")
    events = {}
    for detail in coverage.values():
        for ref in detail["events"]:
            event, receipt = read_registered(ref)
            event_id = common.numeric_id(event.get("id"))
            url = pm.GAMMA_EVENTS_URL + "/" + event_id if event_id else None
            if (not event_id or receipt["request"] != {"url": url, "method": "GET", "body": None}
                    or events.setdefault(event_id, (event, ref))[1] != ref):
                raise ValueError("fixture discovery evidence disagrees with its registered event")
    try:
        picks, rebuilt = discover(fixtures, sorted(coverage), events.__getitem__, event_method=manifest.get("fixture_event_method"))
    except KeyError as error:
        raise ValueError("fixture discovery is missing a registered event") from error
    market_refs = [{**events[event][1], "market_id": market, "sport": fixtures[fixture]["fixture"].get("sport", "football")}
                   for fixture, event, market in picks]
    if rebuilt != coverage or market_refs != manifest["markets"]:
        raise ValueError("fixture discovery output differs from registered events")
    return rebuilt
