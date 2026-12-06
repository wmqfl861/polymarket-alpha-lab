"""The original scan and settlement assertions on the seven project entry points."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio
from polymarket_alpha_lab.papersim.basketball_scan import forward, league_feed, service as scan
from polymarket_alpha_lab.papersim.basketball_study import daily as study, research
from polymarket_alpha_lab.papersim.basketball_study.cache import cached
from polymarket_alpha_lab.papersim.football_scan import basketball as basketball_baselines, public_data as football_data, service as fixtures
from polymarket_alpha_lab.papersim.sports_settlement import basketball, database as store, service as settle
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_cny_portfolio import account


def add_fixtures(connection, sports):
    now = store.db_now(connection)
    kickoff = now.replace(second=0, microsecond=0) + timedelta(minutes=90)
    for seed, sport in enumerate(sports, 1):
        league = "nba" if sport == "basketball" else "epl"
        info = {
            "id": f"{sport}-{seed}", "sport": sport, "watch": True, "state": "scheduled",
            "kickoff": basketball.utc_iso(kickoff), "league": league, "league_name": "NBA" if league == "nba" else "英超",
            "home": "Home " + chr(64 + seed), "away": "Away " + chr(64 + seed),
            "home_id": str(seed + 10), "away_id": str(seed + 30), "game_id": str(100 + seed),
        }
        if sport == "basketball":
            slug = f"nba-away-home-{seed}"
            info.update(base_slug=slug, events=[{"id": str(4000 + seed), "slug": slug}])
            info["basketball_official"] = {"provider": "espn:nba", "id": str(3000 + seed),
                                           "home_id": str(seed + 50), "away_id": str(seed + 70),
                                           "kickoff": basketball.utc_iso(kickoff), "state": "scheduled"}
        fixtures.replace_fixture(connection, info, kickoff, now)
    return store.db_now(connection)


def test_basketball_scan_keeps_football_and_preserves_incomplete_sources(connect, monkeypatch):
    with connect() as db:
        db.execute("SET search_path=football_notify,pg_catalog")
        now = store.db_now(db)
        kickoff = now + timedelta(hours=10)
        common = {"kickoff": basketball.utc_iso(kickoff), "state": "scheduled", "home": "Home", "away": "Away",
                  "watch": True, "league": "nba", "league_name": "NBA", "sport": "basketball"}
        football = common | {"id": "football-match", "league": "epl", "sport": "football"}
        hoops = common | {"id": "basketball-match"}
        with db.transaction():
            fixtures.replace_fixture(db, football, kickoff, now)
        snapshot = {"fixtures": [hoops], "partial": False}
        report = {"status": "evaluated"}
        scope = ("nba", "total", 201.5, None, "hoops-v1")
        monkeypatch.setattr(league_feed, "discover", lambda *args, **kwargs: (
            snapshot["fixtures"], {"partial": snapshot["partial"], "sources": {},
                                   "source_cache": {"research_report": report}}))
        monkeypatch.setattr(research, "refresh_research", lambda *args, **kwargs: (
            report, {"research_report": report}))
        monkeypatch.setattr(forward, "active_scopes", lambda *args, **kwargs: frozenset({scope}))
        assert study.study(db)["state"] == "complete"
        assert scan.scan(db)["leagues"] == {"nba": 1}
        assert cached(db, study.CACHE)["research_report"] == report
        snapshot.update(fixtures=[], partial=True)
        assert scan.scan(db)["state"] == "partial"
        assert cached(db, scan.LATEST_SCAN)["last_complete_at"]
        snapshot.update(partial=False)
        scan.scan(db)
        scan.scan(db)
        rows = db.execute("SELECT id,missing_scans FROM fixture ORDER BY id").fetchall()
        assert rows == [{"id":"basketball-match", "missing_scans":2},{"id":"football-match", "missing_scans":0}]
        assert not db.execute("SELECT id FROM fixture WHERE info->>'sport'='basketball' AND missing_scans<2").fetchall()


def test_scan_forwards_only_current_european_total_permission(connect, monkeypatch):

    scope = ("bkbbl", "total", Decimal("167.5"), None, league_feed.models.EURO_VERSION)
    current = {scope}
    monkeypatch.setattr(forward, "active_scopes", lambda connection, *, now: frozenset(current))
    with connect() as db:
        db.execute("SET search_path=football_notify,pg_catalog")
        kickoff = store.db_now(db) + timedelta(hours=3)
        fixture = {"id": "bbl-next", "league": "bkbbl", "league_name": "BBL", "sport": "basketball",
                   "home": "Bonn", "away": "Ulm", "state": "scheduled", "watch": True,
                   "kickoff": basketball.utc_iso(kickoff)}
        report = {"status": "evaluated", "approved_families": []}

        observed_scopes = []

        def discover(now, hours, source_cache, *, managed_scopes):
            observed_scopes.append(managed_scopes)
            return [fixture], {"sources": {}, "partial": False, "source_cache": {"research_report": report}}

        monkeypatch.setattr(league_feed, "discover", discover)
        first = scan.scan(db)
        assert first["acquisition_state"] == "complete" and first["state"] == "blocked"
        assert first["model_coverage"] == {"required": 1, "modeled": 0, "missing": 1, "status": "blocked"}
        current.clear()
        second = scan.scan(db)
        assert second["acquisition_state"] == "complete" and second["state"] == "blocked"
        assert observed_scopes == [frozenset({scope}), frozenset()]


def test_confirmed_football_scan_cannot_age_basketball(connect, monkeypatch):
    with connect() as connection:
        connection.execute("INSERT INTO binding (target_digest, marker_digest, legacy_receipt_prefix) VALUES (%s,%s,%s)",
                           ("a" * 64, "b" * 64, "c" * 16))
        add_fixtures(connection, ["basketball", "football"])
        monkeypatch.setattr(football_data, "discover", lambda *_, **__: ([], {"partial": False}))
        assert fixtures.scan(connection)["state"] == "complete"
        rows = connection.execute("SELECT id,missing_scans FROM fixture ORDER BY id").fetchall()
        assert [(row["id"], row["missing_scans"]) for row in rows] == [("basketball-1", 0), ("football-2", 1)]


@pytest.mark.parametrize("separate_root", [False, True], ids=["explicit_root", "separately_registered_root"])
def test_saved_basketball_contract_settles_with_espn_overtime_and_gamma(account, monkeypatch, separate_root):
    connection, account_key = account
    connection.execute("SET search_path = football_notify,pg_catalog")
    observed = add_fixtures(connection, ["basketball"])
    original = connection.execute("SELECT * FROM fixture").fetchone()
    kickoff = original["kickoff"]
    info = dict(original["info"], home="Boston Celtics", away="Los Angeles Lakers", home_abbr="BOS", away_abbr="LAL")
    event, = info["events"]
    if separate_root:
        info = dict(info, root_event_id=event["id"], events=[{"id": "4999", "slug": info["base_slug"] + "-exact-margin"}])
    official = info["basketball_official"]
    official.update(home_id="2", away_id="13")
    fixture = fixtures.replace_fixture(connection, info, kickoff, observed, old=original)
    raw = {
        "id": "1001", "conditionId": f"0x{1:064x}", "slug": info["base_slug"] + "-total-228pt5",
        "active": True, "closed": False, "acceptingOrders": True, "enableOrderBook": True,
        "sportsMarketType": "totals", "outcomes": ["Over", "Under"], "clobTokenIds": ["2001", "2999"],
        "gameStartTime": info["kickoff"], "line": 228.5, "question": "Celtics vs. Lakers: O/U 228.5",
        "resolutionSource": "https://www.nba.com/",
        "description": ('This market will resolve to "Over" if the Celtics and Lakers combine to score 229 or more points in this game.\n'
                        'If the combined total is less than 229, this market will resolve to "Under".\n'
                        'Official total includes overtime.'),
    }
    def registered_market(url, _, clock):
        assert url == basketball.GAMMA + "/events/" + event["id"]
        return event | {"gameId": info["game_id"], "startTime": info["kickoff"], "active": True, "closed": False,
                        "teams": [{"name": info[side], "id": info[side + "_id"], "ordering": side} for side in ("home", "away")],
                        "markets": [raw]}, clock()

    monkeypatch.setattr(basketball, "_get_safe", registered_market)
    state, _, (contract,), partial = basketball._fixture_markets(fixture["info"], lambda: observed, float("inf"))
    assert (state, partial, contract.scope) == ("scheduled", False, basketball.EXPLICIT_OT)
    signal = contract.document() | {
        "model_version": "nba-mock-v2", "outcome": "Over", "side": "over", "token_id": "2001",
        "fixture_key": info["id"], "event_id": event["id"], "event_slug": event["slug"],
        "independent_fixture": official, "variants": [.649, *([.69] * 9)],
    }
    quote = portfolio.Quote(
        "basketball", info["id"], "1001", "Over", Decimal(".69"), Decimal(".50"), Decimal(".05"),
        observed, observed + timedelta(minutes=2), kickoff, signal["token_id"], fixture["revision"],
        signal["model_version"], signal["condition_id"], settlement_evidence={"fixture": info, "signal": signal},
    )
    assert len(portfolio.enter(connection, [quote], round_key="overtime", restart_key=account_key)) == 1
    position, = portfolio.open_positions(connection, restart_key=account_key)

    closed_at = kickoff + timedelta(hours=3)
    now = closed_at + timedelta(seconds=10)
    raw |= {"closed": True, "umaResolutionStatus": "resolved", "closedTime": basketball.utc_iso(closed_at),
            "outcomePrices": ["1", "0"]}
    competitors = [
        {"homeAway": side, "id": team_id, "team": {"id": team_id, "abbreviation": code},
         "linescores": [{"value": score} for score in points], "score": str(sum(points))}
        for side, team_id, code, points in (
            ("home", "2", "BOS", [28, 27, 25, 26, 14]),
            ("away", "13", "LAL", [26, 27, 29, 24, 5]),
        )
    ]
    competition = {"id": official["id"], "date": info["kickoff"], "competitors": competitors,
                   "status": {"type": {"name": "STATUS_FINAL", "state": "post", "completed": True}, "period": 5}}
    response = {"header": {"id": official["id"], "competitions": [competition],
                           "season": {"type": 2, "year": 2027}}}

    def public(url, _, clock):
        return (raw if url.startswith(basketball.GAMMA) else response), clock()

    monkeypatch.setattr(basketball, "_get_safe", public)
    resolved = settle.basketball_result(position, now)
    assert resolved["result"] == "win"
    assert resolved["evidence"]["official_overtime"] is True and resolved["evidence"]["final_total"] == 231
    legacy_ref = {"id": "4170", "slug": info["base_slug"] + "-more-markets"}
    legacy = dict(info, events=[legacy_ref], root_event_id=None)
    legacy_signal = signal | {"event_id": legacy_ref["id"], "event_slug": legacy_ref["slug"]}
    assert basketball._fixture_markets(legacy, lambda: observed, float("inf"))[0] == "independent_fixture_missing"
    assert basketball.result(legacy, legacy_signal, now)["result"] == "win"
    for changed in ({"event_slug": "another-event"}, {"event_id": "4999"}, {"token_id": "2999"},
                    {"condition_id": "0x" + "e" * 64}, {"market_id": "1002"}):
        assert basketball.result(info, signal | changed, now) is None
    old_team_id = competitors[0]["id"]
    competitors[0]["team"]["id"] = competitors[0]["id"] = "777"
    assert settle.basketball_result(position, now) is None
    competitors[0]["team"]["id"] = competitors[0]["id"] = old_team_id
    competition["date"] = basketball.utc_iso(kickoff + timedelta(minutes=5))
    assert settle.basketball_result(position, now) is None
    competition["date"] = info["kickoff"]
    monkeypatch.setattr(store, "db_now", lambda _: now)
    monkeypatch.setattr(portfolio.store, "db_now", lambda _: now)
    assert settle.settle(connection, restart_key=account_key)["outcomes"] == {"win": 1}
    assert settle.settle(connection, restart_key=account_key)["due"] == 0
    settled = portfolio.status(connection, restart_key=account_key)
    assert settled["by_sport"]["basketball"]["realized_pnl_fen"] == 14_268
    assert settled["available_cash_fen"] == 1_014_268


@pytest.mark.parametrize(("root_id", "events", "event_id"), [
    (None, [("103", "base-exact-margin")], "101"),
    ("101", [("104", "base")], "101"),
    ("101", [("101", "base-more-markets")], "101"),
    (None, [("101", "base"), ("101", "base")], "101"),
    (None, [("101", "base"), ("101", "base-more-markets")], "101"),
    ("101", [("102", "base-more-markets"), ("104", "base-more-markets")], "102"),
    ("101", [("103", "base-exact-margin")], "103"),
])
def test_settlement_refuses_missing_or_conflicting_frozen_market_registration(monkeypatch, root_id, events, event_id):
    kickoff = datetime(2026, 11, 1, tzinfo=UTC)
    info = {"kickoff": kickoff.isoformat(), "base_slug": "base", "root_event_id": root_id,
            "events": [{"id": identity, "slug": slug} for identity, slug in events]}
    signal = {"market_id": "500", "settlement_scope": basketball.EXPLICIT_OT, "event_id": event_id,
              "independent_fixture": {"id": "201"}}

    def unexpected_source_call(*_):
        pytest.fail("unverified fixture reached an external result request")

    monkeypatch.setattr(basketball, "_market_direct", unexpected_source_call)
    monkeypatch.setattr(basketball, "_official_summary", unexpected_source_call)
    assert basketball.result(info, signal, kickoff + timedelta(hours=3)) is None


def test_baseline_survives_scan_and_ignores_wrong_fixture_revision(connect):
    with connect() as connection:
        observed = add_fixtures(connection, ["basketball"])
        row = connection.execute("SELECT * FROM fixture").fetchone()
        info = row["info"]
        official = info["basketball_official"]
        baseline = {
            "fixture_key": info["id"], "kickoff": info["kickoff"], "provider": "espn:nba",
            "source": f"{basketball.ESPN}/nba/summary?event={official['id']}",
            "source_fixture_id": official["id"], "team_ids": [official["home_id"], official["away_id"]],
            "observed_at": basketball.utc_iso(observed), "reports": [],
        }
        baseline["sha256"] = basketball.document_digest(baseline)
        assert basketball_baselines.validate_news_baseline(info, dict(baseline, sha256="b" * 64)) is None
        assert basketball_baselines.validate_news_baseline(info, baseline) == baseline
        connection.execute("UPDATE fixture SET info = info || %s WHERE id = %s",
                           (jsonb({fixtures.BASKETBALL_BASELINE: baseline}), info["id"]))
        stale = {name: value for name, value in info.items() if name != "basketball_official"}
        scanned = fixtures.replace_fixture(connection, stale | {fixtures.BASKETBALL_BASELINE: {"unexpected": True}},
                                          row["kickoff"], store.db_now(connection))
        assert scanned["info"][fixtures.BASKETBALL_BASELINE] == baseline
        revised = fixtures.replace_fixture(connection, info, row["kickoff"] + timedelta(hours=1), store.db_now(connection))
        assert revised["revision"] == row["revision"] + 1
        assert fixtures.BASKETBALL_BASELINE not in revised["info"]
        assert basketball_baselines.validate_news_baseline(revised["info"], baseline) is None
