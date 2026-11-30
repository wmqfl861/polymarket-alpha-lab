"""Export paired FX-63 and original OPT-2 weekly measurements from the same sealed schedules."""

from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit
import json
import re

from . import euro_soccer_markets as european
from . import euro_soccer_sources as sources
from . import operating_basketball_sources as basketball
from . import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as operating
from polymarket_alpha_lab.papersim import sports_focus_coverage as focus
from polymarket_alpha_lab.papersim import snapshots
from .euro_soccer_store import ArchivedResponse, _RECEIPT, _NAMESPACE, _encode
from polymarket_alpha_lab.papersim.football_evidence import public_data as football
from polymarket_alpha_lab.papersim.sports_capture_windows import NAMESPACE, WINDOWS, capture_window, week_records
from .sports_market_coverage_assessment import LEAGUE_WEEK_PREFIX, WEEKLY_PREFIX

PART_PREFIX = "sports-focus-coverage-league-v1/"
WEEK_PREFIX = "sports-focus-coverage-week-v1/"


def stamp(value):
    return european._utc(value)


class Originals:
    def __init__(self, connection):
        self.connection = connection
        self.raw = lru_cache(maxsize=24)(self._raw)
        self.body = lru_cache(maxsize=24)(lambda digest: json.loads(self.raw(digest)))
        self.body_at = lru_cache(maxsize=32)(self._body_at)
        self.gamma_near = lru_cache(maxsize=12)(self._gamma_near)

    def _raw(self, digest):
        snapshot = snapshots.read_snapshot(self.connection, digest)
        if snapshot is None or sha256(snapshot["content"]).hexdigest() != digest:
            raise ValueError("focus_raw_snapshot_missing_or_changed")
        return bytes(snapshot["content"])

    def receipt(self, ref):
        receipt = self.body(ref["receipt_sha256"])
        if (
            receipt["namespace"] != _NAMESPACE
            or receipt["body_sha256"] != ref["sha256"]
            or stamp(receipt["received_at"]) != stamp(ref["received_at"])
            or receipt["request_key"]
            != _NAMESPACE + "/requests/" + sha256(_encode(receipt["request"])).hexdigest()
            or stamp(receipt["requested_at"]) > stamp(receipt["received_at"])
        ):
            raise ValueError("focus_raw_receipt_binding_invalid")
        return receipt

    def response(self, ref):
        return self.receipt(ref), self.body(ref["sha256"])

    def references(self, predicate, parameters):
        # predicate is a fixed internal SQL clause; all external values are bound as parameters.
        with self.connection.transaction():
            rows = self.connection.execute(
                "SELECT content_sha256, content, fetched_at FROM papersim.snapshots WHERE kind=%s AND "
                + predicate
                + " ORDER BY fetched_at, content_sha256",
                (_RECEIPT, *parameters),
            ).fetchall()
        refs = []
        for digest, wire, received in rows:
            if sha256(wire).hexdigest() != digest:
                raise ValueError("focus_raw_receipt_digest_invalid")
            rc = json.loads(bytes(wire))
            ref = {"receipt_sha256": digest, "sha256": rc["body_sha256"], "received_at": received.isoformat()}
            if (
                rc["namespace"] != _NAMESPACE
                or stamp(rc["received_at"]) != received
                or rc["request_key"] != _NAMESPACE + "/requests/" + sha256(_encode(rc["request"])).hexdigest()
                or stamp(rc["requested_at"]) > received
            ):
                raise ValueError("focus_acquisition_binding_invalid")
            refs.append((ref, rc))
        return refs

    def by_request(self, request, start, end):
        source = _NAMESPACE + "/requests/" + sha256(_encode(request)).hexdigest()
        return self.references("source=%s AND fetched_at >= %s AND fetched_at < %s", (source, start, end))

    def _body_at(self, when):
        return [(r["receipt_sha256"], c) for r, c in self.references("fetched_at=%s", (when,))]

    def _gamma_near(self, start, end):
        return self.references(
            "fetched_at >= %s AND fetched_at < %s AND "
            "(convert_from(content,'UTF8')::jsonb #>> '{request,url}') LIKE %s",
            (start, end, operating.pm.GAMMA_BASE_URL + "/%"),
        )

    def book(self, document):
        digest, at = document.get("book_sha256"), stamp(document["received_at"])
        if digest is None:
            return None, []
        if "references" in document:
            refs = [r for r in document["references"] if r["sha256"] == digest and stamp(r["received_at"]) == at]
        else:
            refs = [
                {"sha256": digest, "receipt_sha256": h, "received_at": at.isoformat()}
                for h, rc in self.body_at(at)
                if rc["body_sha256"] == digest and rc["request"]["method"] == "POST"
            ]
        if len(refs) != 1:
            raise ValueError("focus_batch_receipt_not_unique")
        ref = refs[0]
        receipt, rows = self.response(ref)
        request = receipt["request"]
        if request["method"] != "POST" or request["url"] != operating.pm.CLOB_BASE_URL + "/books":
            raise ValueError("focus_batch_receipt_wrong_endpoint")
        requested = [r["token_id"] for r in request["body"]]
        if len(requested) != len(set(requested)):
            raise ValueError("focus_batch_duplicate_requested_token")
        # The raw response may hold other legitimate markets. Only returned tokens that
        # were requested can supply a required leg.
        selected = (
            [row for row in rows if isinstance(row, dict) and row.get("asset_id") in set(requested)]
            if isinstance(rows, list)
            else rows
        )
        return ref, selected


def operating_contracts(originals, doc):
    contracts = []
    by_id = {r["market_id"]: r for r in doc["contracts"]}
    sources = []
    for ref in doc["references"]:
        if ref["sha256"] == doc["book_sha256"]:
            break
        receipt = originals.receipt(ref)
        if receipt["request"]["method"] != "GET" or not receipt["request"]["url"].startswith(
            operating.pm.GAMMA_EVENTS_URL + "/"
        ):
            continue
        payload = originals.body(ref["sha256"])
        sources.append(ref["receipt_sha256"])
        for raw in payload.get("markets") or []:
            item = by_id.get(str(raw.get("id")))
            if item is None or item["gamma_sha256"] != ref["sha256"]:
                continue
            if item["condition"] != raw.get("conditionId"):
                raise ValueError("focus_market_identity_mismatch")
            kind = item["kind"]
            if kind in {
                "moneyline",
                "both_teams_to_score",
                "soccer_both_teams_to_score",
                "totals",
                "soccer_team_totals",
                "team_totals",
                "spreads",
            }:
                kind = {
                    "moneyline": "match_winner",
                    "totals": "total",
                    "soccer_team_totals": "team_total",
                    "team_totals": "team_total",
                    "spreads": "spread",
                }.get(kind, "btts")
            side = re.search(r"-team-total-(home|away)-", raw.get("slug", ""))
            terms = raw.get("description")
            valid = (
                bool(item["directions"])
                and isinstance(terms, str)
                and bool(terms)
                and sha256(terms.encode()).hexdigest() == item["terms_sha256"]
                and football._fee_rate(raw) is not None
            )
            if doc["league"] in operating.FOOTBALL:
                valid = valid and football._regulation(raw)
            overtime = None
            if doc["league"] in operating.BASKETBALL and kind in {"total", "spread"}:
                overtime = (
                    "verified"
                    if isinstance(terms, str) and basketball._market_scope(terms) == basketball.EXPLICIT_OT
                    else "unverified"
                )
                if overtime != item["overtime_included"]:
                    raise ValueError("focus_overtime_terms_mismatch")
            original_tokens = dict(football._contract_pairs(raw))
            if original_tokens != item["tokens"]:
                raise ValueError("focus_raw_contract_tokens_mismatch")
            contracts.append(
                {
                    "kind": kind,
                    "team_side": side[1] if side else None,
                    "line": item["line"],
                    "directions": item["directions"],
                    "condition": item["condition"],
                    "tokens": list(original_tokens.values()),
                    "overtime_included": overtime,
                    "terms_valid": valid,
                    "id": item["market_id"],
                    "opened": raw.get("acceptingOrdersTimestamp"),
                    "gamma_receipt": ref["receipt_sha256"],
                    "gamma_at": ref["received_at"],
                }
            )
    return contracts, sources


def european_contracts(originals, doc):
    league, kickoff, received = doc["league"], stamp(doc["kickoff"]), stamp(doc["received_at"])
    fixture = doc["markets"]["fixture"]
    candidates = []
    digests = set(doc["gamma_and_book_sha256s"]) - {doc["book_sha256"]}
    if not digests:
        return [], []
    period = capture_window(kickoff, received)
    begin = kickoff - timedelta(minutes={"lineup": 75, "forward": 30, "closing": 3}[period])
    term_receipts = {}
    for ref, acquisition in originals.gamma_near(begin, received + timedelta(microseconds=1)):
        if ref["sha256"] in digests and acquisition["request"]["url"].startswith(
            european.pm.GAMMA_MARKETS_BY_CONDITION_URL + "?"
        ):
            term_receipts[ref["sha256"]] = ref
    if set(term_receipts) != digests:
        raise ValueError("focus_window_terms_receipt_missing")
    for digest, ref in sorted(term_receipts.items()):
        raw_body = originals.body(digest)
        # A page has an immutable digest. Match the exact registered league, fixture, sides and kickoff.
        for raw in raw_body:
            kind = raw.get("sportsMarketType")
            if kind not in ("moneyline", "totals"):
                continue
            response = european.PublicResponse(raw_body, stamp(ref["received_at"]), digest)
            item = european._listing(league, raw, kind, kickoff, kickoff + timedelta(microseconds=1), response)
            if (
                not item
                or not european._names(league, [item.home]) & european._names(league, [fixture["home"]])
                or not european._names(league, [item.away]) & european._names(league, [fixture["away"]])
            ):
                continue
            candidates.append((item, raw))
    identities = {(item.game_id, item.event_slug) for item, _ in candidates}
    if len(identities) > 1:
        return [], sorted(r["receipt_sha256"] for r in term_receipts.values())
    contracts = []
    for item, raw in candidates:
        goal = item.leg == "total_2_5"
        contracts.append(
            {
                "kind": "total" if goal else "match_winner",
                "line": 2.5 if goal else None,
                "team_side": None,
                "condition": item.condition,
                "tokens": [v for _, v in item.tokens],
                "directions": ["over", "under"] if goal else [item.leg, item.leg + "_no"],
                "terms_valid": True,
                "id": item.market_id,
                "opened": raw["acceptingOrdersTimestamp"],
                "gamma_body": item.source_sha256,
                "gamma_at": term_receipts[item.source_sha256]["received_at"],
                "gamma_receipt": term_receipts[item.source_sha256]["receipt_sha256"],
            }
        )
    return contracts, sorted(r["receipt_sha256"] for r in term_receipts.values())


def contract_set(doc, originals):
    return (european_contracts if "markets" in doc else operating_contracts)(originals, doc)


def _base_seen(league, contracts):
    if league not in operating.BASKETBALL:
        return {
            s
            for c in contracts
            if c["kind"] == "match_winner"
            for s in c["directions"]
            if s in {"home", "draw", "away"}
        } | ({"ou2.5"} if any(c["kind"] == "total" and c["line"] == 2.5 for c in contracts) else set())
    return {"winner"} if any(c["kind"] == "match_winner" for c in contracts) else set()


def independent_schedule(originals, league, week, references):
    """Re-read the exact dated calendar sources used by the sealed legacy report."""
    by_url = {}
    for ref in references:
        receipt = originals.receipt(ref)
        request = receipt["request"]
        if request["method"] != "GET" or request["url"] in by_url:
            raise ValueError("focus_calendar_request_identity_invalid")
        wire = originals.raw(ref["sha256"])
        payload = (
            json.loads(wire)
            if request.get("response_media_type", "application/json") == "application/json"
            else None
        )
        by_url[request["url"]] = ArchivedResponse(
            payload, stamp(ref["received_at"]), ref["sha256"], wire, ref["receipt_sha256"]
        )
    if league in sources.LEAGUES:
        games = []
        for ref in references:
            calendar = by_url[sources.calendar_url(league, ref["season"])]
            for game in sources.parse_calendar(
                league, ref["season"], calendar.raw, observed_at=calendar.received_at
            ):
                if game.phase == "regular" and week <= game.kickoff.date() < week + timedelta(days=7):
                    games.append(
                        {
                            "league": league,
                            "fixture_id": game.fixture_id,
                            "home_id": game.home_id,
                            "away_id": game.away_id,
                            "kickoff": game.kickoff.isoformat(),
                            "home_names": [game.home_name],
                            "away_names": [game.away_name],
                        }
                    )
    else:

        class ArchivedCalendar:
            @staticmethod
            def fetch(url, *, max_age=None):
                return by_url[url]

        games, used, missing = calendars.for_week(ArchivedCalendar(), week, football, basketball, leagues={league})
        if missing or {r["receipt_sha256"] for r in used[league]} != {r["receipt_sha256"] for r in references}:
            raise ValueError("focus_calendar_replay_incomplete")
    return {tuple(g[k] for k in ("fixture_id", "home_id", "away_id", "kickoff")): g for g in games}


def _sides_match(game, home, away):
    league = game["league"]
    if league in sources.LEAGUES:
        return bool(
            european._names(league, [home]) & european._names(league, game["home_names"])
            and european._names(league, [away]) & european._names(league, game["away_names"])
        )
    if league in operating.FOOTBALL:
        return all(
            any(football.same_team(label, name) for name in game[side + "_names"])
            for side, label in (("home", home), ("away", away))
        )
    info = {"league": league, "home": home, "away": away}
    return all(
        any(basketball._side_matches(info, side, name) for name in game[side + "_names"])
        for side in ("home", "away")
    )


def raw_listings(game, originals, cutoff):
    """Use raw market discovery even when no CLOB request, slot or modeled fixture ever existed."""
    league = game["league"]
    kickoff = stamp(game["kickoff"])
    supported = []
    sources_used = set()
    # The existing collectors can return listing evidence throughout the first pregame window,
    # including kickoff-time evidence that an exchange contract first opened after T-30.
    start, end = cutoff - timedelta(minutes=45), kickoff
    for ref, acquisition in originals.gamma_near(start, end):
        url = acquisition["request"]["url"]
        if league in sources.LEAGUES:
            if not url.startswith(european.pm.GAMMA_MARKETS_BY_CONDITION_URL + "?"):
                continue
            query = parse_qs(urlsplit(url).query)
            if query.get("tag_id") != [european.LEAGUE_TAGS[league]]:
                continue
            payload = originals.body(ref["sha256"])
            if not isinstance(payload, list):
                continue
            candidates = []
            for row in payload:
                if not isinstance(row, dict) or stamp(row.get("gameStartTime")) != kickoff:
                    continue
                events = [
                    e
                    for e in row.get("events") or []
                    if e.get("seriesSlug") == european.SERIES_SLUGS[league]
                    and stamp(e.get("startTime")) == kickoff
                    and str(e.get("slug")).startswith(league + "-")
                ]
                if len(events) == 1:
                    event = events[0]
                    labels = str(event.get("title", "")).removesuffix(" - More Markets").split(" vs. ")
                    if len(labels) == 2 and _sides_match(game, *labels):
                        candidates.append((row, event))
        elif url.startswith(operating.pm.GAMMA_EVENTS_URL + "/"):
            event = originals.body(ref["sha256"])
            if (
                not isinstance(event, dict)
                or not str(event.get("slug")).startswith(league + "-")
                or stamp(event.get("startTime")) != kickoff
                or football._gamma_state(event) != "scheduled"
            ):
                continue
            if league in operating.FOOTBALL:
                teams = football._gamma_teams(event)
            else:
                exact = basketball._event_identity(event, {basketball.SPORT_TAG}, {league: {}})
                if exact is None:
                    continue
                teams = exact["home"], exact["away"]
            if not _sides_match(game, *(t.get("name") for t in teams)):
                continue
            candidates = [(r, event) for r in event.get("markets") or [] if isinstance(r, dict)]
        else:
            continue
        for row, event in candidates:
            if (
                stamp(row.get("gameStartTime")) != kickoff
                or not football._open_market(row)
                or row.get("tradingEligible") is False
                or event.get("active") is not True
                or event.get("closed") is not False
                or event.get("archived") is True
            ):
                continue
            opened = stamp(row.get("acceptingOrdersTimestamp"))
            received = stamp(ref["received_at"])
            if opened is not None and opened > received:
                continue
            kind = row.get("sportsMarketType")
            slug = str(row.get("slug"))
            base = str(event.get("slug", "")).removesuffix("-more-markets")
            if not slug.startswith(base) or not str(row.get("id", "")).isdecimal():
                continue
            if league in operating.BASKETBALL:
                if kind != "moneyline" or slug != base:
                    continue
                leg = "winner"
            elif kind == "totals" and row.get("line") == 2.5 and slug == base + "-total-2pt5":
                leg = "ou2.5"
            elif kind == "moneyline" and len(base.split("-")) >= 3:
                sides = base.split("-")[1:3]
                leg = {base + "-" + sides[0]: "home", base + "-" + sides[1]: "away", base + "-draw": "draw"}.get(
                    slug
                )
                if not leg:
                    continue
            else:
                continue
            sources_used.add(ref["receipt_sha256"])
            supported.append((leg, str(row["id"]), opened, received, ref["receipt_sha256"]))
    return supported, sources_used


def listing(league, cutoff, acquisitions, independent):
    required = {"winner"} if league in operating.BASKETBALL else {"home", "draw", "away", "ou2.5"}
    observations, refs = independent
    observations = list(observations)
    refs = set(refs)
    for contracts, references in acquisitions.values():
        refs.update(references)
        for contract in contracts:
            legs = _base_seen(league, [contract])
            for leg in legs:
                observations.append(
                    (
                        leg,
                        contract["id"],
                        stamp(contract["opened"]),
                        stamp(contract["gamma_at"]),
                        contract.get("gamma_receipt"),
                    )
                )
    timely = {
        leg
        for leg, _, opened, received, _ in observations
        if (opened is not None and opened <= cutoff) or (opened is None and received <= cutoff)
    }
    # A missing observation is never proof of no listing. The opening timestamp of every
    # observed contract for a required family must affirmatively put that family after T-30.
    late = set()
    for leg in required - timely:
        group = [(opened, received) for candidate, _, opened, received, _ in observations if candidate == leg]
        if group and all(opened is not None and cutoff < opened <= received for opened, received in group):
            late.add(leg)
    status = "listed" if required <= timely else "unlisted" if late else "unknown"
    return {
        "status": status,
        "at": cutoff.isoformat(),
        "base_evidenced": sorted(timely),
        "explicitly_opened_late": sorted(late),
        "gamma_sources": sorted(refs),
    }


def lineup_status(game, originals):
    if game["league"] in operating.BASKETBALL:
        return {"status": "not_applicable"}
    cutoff = stamp(game["kickoff"]) - timedelta(minutes=30)
    url = sources.match_url(game["fixture_id"])
    request = operating._request(url, None)
    evidence = originals.by_request(request, cutoff - timedelta(minutes=45), cutoff + timedelta(minutes=10))
    first_negative_after_cutoff = None
    for ref, receipt in evidence:
        body = originals.body(ref["sha256"])
        observed = stamp(ref["received_at"])
        general = body.get("general") or {}
        status = (body.get("header") or {}).get("status") or {}
        if (
            receipt["request"] != request
            or str(general.get("matchId")) != game["fixture_id"]
            or stamp(general.get("matchTimeUTCDate")) != stamp(game["kickoff"])
            or general.get("started") is not False
            or general.get("finished") is not False
            or status.get("started") is not False
        ):
            continue
        home_id, away_id = game["home_id"], game["away_id"]
        teams = (body.get("header") or {}).get("teams") or []
        if [str(t.get("id")) for t in teams] != [home_id, away_id]:
            continue
        content = (body.get("content") or {}).get("lineup")
        if content is not None and not isinstance(content, dict):
            continue
        content = content or {}
        if content and str(content.get("matchId")) != game["fixture_id"]:
            continue
        confirmed = (
            content.get("lineupType") in {"standard", "confirmed"}
            and content.get("source") != "lastStartingLineups"
        )
        if confirmed:
            sides = [content.get(side + "Team") or {} for side in ("home", "away")]
            ids = [[str(p.get("id")) for p in t.get("starters") or []] for t in sides]
            if (
                [str(t.get("id")) for t in sides] == [home_id, away_id]
                and [len(s) for s in ids] == [11, 11]
                and all(v.isdecimal() for v in ids[0] + ids[1])
                and len(set(ids[0] + ids[1])) == 22
                and observed < cutoff
            ):
                return {"status": "confirmed", "original": ref}
        elif observed >= cutoff and first_negative_after_cutoff is None:
            first_negative_after_cutoff = ref
    if first_negative_after_cutoff is not None:
        return {"status": "unpublished", "original": first_negative_after_cutoff}
    return {"status": "unknown"}


def evaluate_fixture(league, row, slots, originals):
    kickoff = stamp(row["kickoff"])
    acquisitions = {s: contract_set(d, originals) for s, d in slots.items()}
    cutoff = kickoff - timedelta(minutes=30)
    listed = listing(league, cutoff, acquisitions, raw_listings(row, originals, cutoff))
    lineup = lineup_status(row, originals)
    opening_contracts = {}
    for contracts, _ in acquisitions.values():
        _, selected = focus.required_contracts(league, contracts)
        for contract in selected:
            when_open = stamp(contract["opened"]) or stamp(contract["gamma_at"])
            if when_open <= cutoff and "gamma_receipt" in contract:
                opening_contracts[contract["id"]] = (when_open, contract["gamma_receipt"])
    history = []
    windows = {}
    for name in WINDOWS:
        doc = slots.get(name)
        if not doc:
            windows[name] = {"complete": False, "gaps": ["window_missing"]}
            continue
        ref, book = originals.book(doc)
        if not ref:
            windows[name] = {
                "complete": False,
                "gaps": ["missing_edge"],
                "slot_receipt": doc["slot_record_sha256"],
            }
            continue
        base_gaps, contracts = focus.required_contracts(league, acquisitions[name][0])
        when = stamp(ref["received_at"])
        value = focus.assess_window(kickoff, name, when, contracts, book, history)
        present = {c["id"] for c in contracts}
        absent = {
            mid: evidence
            for mid, (opened, evidence) in opening_contracts.items()
            if opened <= when and mid not in present
        }
        if base_gaps or absent:
            value["complete"] = False
            value["gaps"] = sorted(set(value["gaps"]) | base_gaps | ({"missing_edge"} if absent else set()))
        if absent:
            value["previously_listed_missing"] = absent
        requested = set(token for c in contracts for token in c["tokens"])
        windows[name] = value | {
            "slot_receipt": doc["slot_record_sha256"],
            "book_receipt": ref["receipt_sha256"],
            "book_sha256": ref["sha256"],
            "received_at": when.isoformat(),
            "counted_contracts": len(contracts),
            "counted_tokens": len(requested),
        }
        for raw in book if isinstance(book, list) else []:
            if not isinstance(raw, dict) or raw.get("asset_id") not in requested:
                continue
            try:
                observed = operating.pm._parse_order_book(raw["asset_id"], raw).book_observed_at
            except (ValueError, TypeError, operating.pm._MarketRejected):
                continue
            if observed is not None:
                history.append(
                    {
                        "received_at": when.isoformat(),
                        "token": raw["asset_id"],
                        "condition": raw.get("market"),
                        "quote_at": observed.isoformat(),
                        "signature": focus.quote_signature(raw),
                        "receipt": ref["receipt_sha256"],
                    }
                )
    return focus.summarize_fixture(league, listed, lineup, windows) | {
        "identity": {k: row[k] for k in ("fixture_id", "home_id", "away_id", "kickoff")}
    }


def league_part(store, league, old, week):
    row = old.get("leagues", {}).get(league, {})
    fixtures = row.get("fixture_receipts")
    if not isinstance(fixtures, list) or row.get("scheduled") != len(fixtures):
        return {"status": "insufficient_evidence", "reason": "independent_schedule_unavailable", "league": league}
    prefix = NAMESPACE if league in european.LEAGUE_TAGS else operating.NAMESPACE
    by_fixture = defaultdict(dict)
    for d in week_records(store, prefix, [league], week, include_receipts=True):
        identity = tuple(d[k] for k in ("fixture_id", "home_id", "away_id", "kickoff"))
        if d["slot"] in by_fixture[identity]:
            raise ValueError("focus_duplicate_window")
        by_fixture[identity][d["slot"]] = d
    originals = Originals(store.conn)
    scheduled = independent_schedule(originals, league, week, old["calendars"][league])
    indexed = {tuple(f[k] for k in ("fixture_id", "home_id", "away_id", "kickoff")) for f in fixtures}
    if scheduled.keys() != indexed or len(indexed) != len(fixtures):
        raise ValueError("focus_legacy_schedule_index_changed")
    games = []
    for fixture in fixtures:
        data = {k: fixture[k] for k in ("fixture_id", "home_id", "away_id", "kickoff")}
        docs = by_fixture[tuple(data.values())]
        # Replay the exact original window set which the old table indexed.
        expected = {s: v["slot_record_sha256"] for s, v in fixture["windows"].items()}
        actual = {s: v["slot_record_sha256"] for s, v in docs.items()}
        if expected != actual:
            raise ValueError("focus_legacy_seal_index_changed")
        games.append(evaluate_fixture(league, scheduled[tuple(data.values())], docs, originals))
    return {
        "league": league,
        "calendar_receipts": old["calendars"][league],
        "old": {k: row[k] for k in ("scheduled", "books_received", "same_batch_complete", "all_three_complete")},
        "new": focus.summarize_league(games),
        "fixtures": games,
    }


def week_result(parts, week):
    policy, digest = focus.registration()
    leagues = {l: parts[l] for l in policy["focus_leagues"] if l in parts}
    available = [r["new"] for r in leagues.values() if "new" in r]
    listed = sum(r["listed"] for r in available)
    completed = sum(r["complete_games"] for r in available)
    statuses = {r["status"] for r in available}
    status = (
        "insufficient_evidence"
        if len(available) != len(policy["focus_leagues"]) or "insufficient_evidence" in statuses
        else "no_listed_games"
        if not listed
        else "below_target"
        if (10 * completed < 9 * listed or "below_target" in statuses)
        else "passed"
    )
    return {
        "week_start_utc": week.isoformat(),
        "policy_sha256": digest,
        "focus_leagues": policy["focus_leagues"],
        "target_total": "90%",
        "target_per_league": "75%",
        "status": status,
        "listed": listed,
        "complete_games": completed,
        "leagues": leagues,
    }


def render(report):
    rows = [
        f"# FX-63 重点盘口覆盖（{report['week_start_utc']} 开始的 UTC 周）",
        "",
        "| 联赛 | 独立赛历 | 开窗已挂牌 | 未挂牌 | 挂牌未知 | 新口径齐全 | 旧三窗齐全 | 缺边 / 时间旧 / 无效 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for league in report["focus_leagues"]:
        doc = report["leagues"].get(league, {})
        if "new" not in doc:
            rows.append(f"| {league} | — | — | — | — | — | — | 赛历证据不足 |")
            continue
        r = doc["new"]
        gaps = " / ".join(str(r["gap_windows"][k]) for k in focus.GAPS)
        rows.append(
            f"| {league} | {r['scheduled']} | {r['listed']} | {r['unlisted']} | {r['listing_unknown']} | "
            f"{r['complete_games']} | {doc['old']['all_three_complete']} | {gaps} |"
        )
    rows.extend((
        "", "## 新口径的时点和缺口", "",
        "| 联赛 | 首发 / 前向 / 收盘齐全 | 确认首发 / 未公布 / 未知 | 已证盘口未变 / 已证旧版 / 无证据的旧报价 |",
        "| --- | --- | --- | --- |",
    ))
    for league in report["focus_leagues"]:
        current = report["leagues"].get(league, {}).get("new")
        if current is None:
            rows.append(f"| {league} | — | — | — |")
            continue
        slots = " / ".join(str(current["by_slot"][name]["complete"]) for name in WINDOWS)
        lineups = " / ".join(str(current[k]) for k in ("lineups_confirmed", "lineups_unpublished", "lineups_unknown"))
        stale = current["old_quote_classifications"]
        old_counts = " / ".join(str(stale.get(k, 0)) for k in ("same_exchange_book", "older_than_known_update", "unproved"))
        rows.append(f"| {league} | {slots} | {lineups} | {old_counts} |")
    if "legacy_all_leagues" in report:
        rows.extend(("", "## 原口径全部联赛", "", "| 联赛 | 独立赛历 | 三窗齐全 |", "| --- | ---: | ---: |"))
        for code, old in sorted(report["legacy_all_leagues"].items()):
            total, complete = old["scheduled"], old["all_three_complete"]
            rows.append(
                f"| {code} | {total if total is not None else '—'} | {complete if complete is not None else '—'} |"
            )
    rows.extend(("", f"重点联赛合计 {report['complete_games']} / {report['listed']}。周判定 {report['status']}。"))
    if paired := report.get("two_complete_weeks"):
        statuses = "、".join(f"{week} 为 {status}" for week, status in zip(paired["weeks"], paired["weekly_status"], strict=True))
        rows.extend(("", f"连续两个完整周的判定为 {paired['status']}。{statuses}。"))
    return "\n".join(rows) + "\n"


def seal_next(archive, at):
    """Independently index each original sealed week, resuming a league at a time."""
    first = date.fromisoformat(focus.FIRST_WEEK)
    second = first + timedelta(weeks=1)
    for week in (first, second):
        if at.date() < week + timedelta(days=7):
            return None
        stamp = week.isoformat()
        key = WEEK_PREFIX + stamp
        if archive.keys(key):
            continue
        old_key = WEEKLY_PREFIX + stamp
        if not archive.keys(old_key):
            return None
        policy, _ = focus.registration()
        prefix = PART_PREFIX + stamp + "/"
        saved = archive.keys(prefix)
        for league in policy["focus_leagues"]:
            if prefix + league not in saved:
                old = archive.latest(LEAGUE_WEEK_PREFIX + stamp + "/" + league)
                if old is None:
                    raise ValueError("focus_original_league_seal_missing")
                archive.save(prefix + league, league_part(archive, league, old, week))
                return None
        parts = archive.records(prefix, with_sha256=True)
        report = week_result({k.removeprefix(prefix): part for k, part, _ in parts}, week)
        report["league_report_sha256"] = {k.removeprefix(prefix): digest for k, _, digest in parts}
        [(old_source, old_report, old_digest)] = archive.records(old_key, with_sha256=True)
        if old_source != old_key or old_report["week_start_utc"] != stamp:
            raise ValueError("focus_wrong_legacy_week")
        report["legacy_week_sha256"] = old_digest
        report["legacy_all_leagues"] = {}
        for code, value in old_report["leagues"].items():
            row = value["leagues"][code]
            report["legacy_all_leagues"][code] = {
                k: row.get(k)
                for k in (
                    "scheduled",
                    "books_received",
                    "same_batch_complete",
                    "all_three_complete",
                    "schedule_gap",
                )
            }
        report["sealed_at_utc"] = at.isoformat()
        if week == second:
            previous_key = WEEK_PREFIX + first.isoformat()
            [(previous_source, previous, previous_digest)] = archive.records(previous_key, with_sha256=True)
            if (previous_source != previous_key or previous["week_start_utc"] != first.isoformat()
                    or previous["policy_sha256"] != report["policy_sha256"]):
                raise ValueError("focus_prior_week_identity_mismatch")
            statuses = [previous["status"], report["status"]]
            if all(s == "passed" for s in statuses):
                outcome = "passed"
            elif "below_target" in statuses:
                outcome = "below_target"
            else:
                outcome = "insufficient_evidence"
            report["two_complete_weeks"] = {
                "weeks": [first.isoformat(), stamp],
                "first_week_sha256": previous_digest,
                "weekly_status": statuses,
                "status": outcome,
            }
        archive.save(key, report)
        return stamp
    return None
