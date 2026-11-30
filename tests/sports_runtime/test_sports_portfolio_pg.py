"""The original CNY ledger cases on the project portfolio, using a disposable project-managed schema."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
from threading import Barrier

import pytest

from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio
from tests.test_sports_paper_cny_portfolio import account, quote


def test_restart_is_idempotent_and_preserves_existing_research(connect):
    with connect() as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS research")
        connection.execute("CREATE TABLE research.example (usd numeric)")
        connection.execute("INSERT INTO research.example VALUES (321.45)")
        key = "historical-ledger-check"
        assert portfolio.status(connection, restart_key=key)["state"] == "uninitialized"
        assert portfolio.plan(connection, [quote(connection, 1)], restart_key=key) == []
        with pytest.raises(portfolio.PortfolioError, match="portfolio_not_initialized"):
            portfolio.enter(connection, [quote(connection, 1)], round_key="missing", restart_key=key)
        portfolio.restart(connection, restart_key="previous-paper-account")
        old_market = quote(connection, 1)
        portfolio.enter(connection, [old_market], round_key="old", restart_key="previous-paper-account")
        first = portfolio.restart(connection, restart_key=key)
        assert first == portfolio.restart(connection, restart_key=key)
        assert first["opening_cash_fen"] == first["available_cash_fen"] == first["equity_fen"] == 1_000_000
        assert first["started_at_beijing"].endswith("+08:00")
        assert first["at_risk_fen"] == first["realized_pnl_fen"] == 0
        assert portfolio.plan(connection, [old_market], restart_key=key) == []
        assert portfolio.status(connection, restart_key="previous-paper-account")["at_risk_fen"] == 5_000
        with pytest.raises(portfolio.PortfolioError, match="portfolio_opening_cash_conflict"):
            portfolio.restart(connection, restart_key=key, opening_cash_fen=12)
        assert connection.execute("SELECT usd FROM research.example").fetchone()["usd"] == Decimal("321.45")

        report = portfolio.status(connection, restart_key=key)
        assert portfolio.format_cny(report["opening_cash_fen"]) == portfolio.format_cny(report["available_cash_fen"]) == "¥10,000.00"
        assert portfolio.format_cny(report["by_sport"]["football"]["realized_pnl_fen"]) == "¥0.00"
        assert portfolio.format_cny(report["by_confidence"]["high"]["realized_pnl_fen"]) == "¥0.00"


def test_plan_is_read_only_and_entry_is_atomic(account, connect):
    connection, key = account
    started = portfolio.status(connection, restart_key=key)["started_at"]
    old = quote(connection, 8, observed=started - timedelta(seconds=1))
    low = quote(connection, 10)
    same_fixture = replace(low, market_id="11", fixture_revision=2)
    medium = quote(connection, 12, sport="basketball", probability="0.60")
    high = quote(connection, 13, probability="0.75")
    quotes = [old, low, same_fixture, medium, high, quote(connection, 14)]
    with connect(read_only=True) as reader:
        preview = portfolio.plan(reader, quotes, restart_key=key, limit=3)
    assert [(x.quote.market_id, x.confidence, x.stake_fen) for x in preview] == [
        ("13", "high", 15_000), ("12", "medium", 10_000), ("10", "low", 5_000),
    ]
    assert preview[-1].fee_fen == 122
    with pytest.raises(RuntimeError, match="delivery rollback"):
        with connection.transaction():
            assert portfolio.enter(connection, quotes, round_key="round", expected=preview,
                                   restart_key=key, limit=3) == preview
            raise RuntimeError("delivery rollback")
    assert not portfolio.open_positions(connection, restart_key=key)
    assert portfolio.enter(connection, quotes, round_key="round", expected=preview,
                           restart_key=key, limit=3) == preview
    assert portfolio.enter(connection, [], round_key="round", restart_key=key) == preview
    wallet = portfolio.status(connection, restart_key=key)
    assert wallet["available_cash_fen"] == 970_000 and wallet["at_risk_fen"] == 30_000
    assert wallet["equity_fen"] == 1_000_000 and wallet["by_sport"]["basketball"]["at_risk_fen"] == 10_000
    assert not portfolio.open_positions(connection, restart_key=key, due_before=started)
    position, = portfolio.open_positions(connection, restart_key=key, limit=1)
    assert (position["market_id"], position["model_version"], position["condition_id"], position["token_id"]) == (
        "10", "original-model", "condition-10", "token-10",
    )
    assert position["settlement_evidence"]["pinned"] == ["10"]
    assert portfolio.plan(connection, [same_fixture], restart_key=key) == []
    assert wallet["by_confidence"]["low"]["at_risk_fen"] == 5_000
    assert wallet["by_confidence"]["medium"]["at_risk_fen"] == 10_000
    assert wallet["by_confidence"]["high"]["at_risk_fen"] == 15_000

    row, = portfolio.statement(connection, restart_key=key, limit=1)
    assert (row["home"], row["away"], portfolio.format_cny(row["stake_fen"])) == ("Home Team", "Away Team", "¥150.00")
    assert row["result"] is None and row["pnl_fen"] is None


@pytest.mark.parametrize(("probability", "tier"), [
    (".50", None), (".5125", None), (".512500001", "low"), (".5637499", "low"),
    (".56375", "medium"), (".6149999", "medium"), (".615", "high"),
])
def test_fee_inclusive_value_tiers_at_exact_decimal_boundaries(probability, tier):
    cost = Decimal(".5125")
    value = portfolio.value_metrics(probability, ".5", ".05")
    assert value.break_even_probability == cost
    with localcontext() as context:
        context.prec = 50
        assert value.odds == 1 / cost
        assert value.expected_roi == value.conservative_roi == Decimal(probability) / cost - 1
    assert value.conservative_probability == Decimal(probability)
    assert value.tier == tier == portfolio.value_tier(value.conservative_roi)


def test_standalone_valuation_uses_every_independent_bound_and_checks_rounding_range():
    value = portfolio.value_metrics(".74", ".5", ".05", worst_probability=".60", worst_edge=".07", worst_net_edge=".04")
    assert value.conservative_probability == Decimal(".5525")
    assert value.expected_roi > Decimal(".20") > value.conservative_roi > 0
    assert value.tier == "low"
    assert portfolio.value_metrics("1", ".12345", "0", worst_edge=".8766").conservative_probability == 1
    assert portfolio.value_metrics(".30", ".12345", ".05", worst_edge="-.1235").conservative_probability == 0
    for bad in ({"worst_probability": "1.00001"}, {"worst_edge": ".87661"}, {"worst_edge": "-.12351"},
                {"worst_net_edge": "-.2"}, {"worst_probability": True}, {"worst_edge": "NaN"}):
        with pytest.raises(ValueError):
            portfolio.value_metrics(".80", ".12345", ".05", **bad)


def test_quote_prefers_exact_variant_over_its_rounded_edge_at_tier_boundaries(account):
    connection, _ = account
    first = quote(connection, 25, probability=".72")
    first = replace(first, settlement_evidence={"signal": {"variants": [".56375", ".68"], "min_variant": ".56375",
                                                           "worst_edge": ".0637", "worst_net_edge": ".0512"}})
    assert first.value.conservative_probability == Decimal(".56375") and first.value.tier == "medium"
    assert portfolio.value_metrics(".72", ".5", ".05", worst_probability=".56375", worst_edge=".0637").tier == "low"
    second = replace(first, price=".53", settlement_evidence={"signal": {"min_variant": ".650946", "worst_edge": ".1209"}})
    assert second.value.conservative_roi == Decimal(".20") and second.value.tier == "high"
    materially_lower = replace(first, settlement_evidence={"signal": {"min_variant": ".56375", "worst_edge": ".06"}})
    assert materially_lower.value.conservative_probability == Decimal(".56") and materially_lower.value.tier == "low"
    rounded_only = replace(first, settlement_evidence={"signal": {"worst_edge": ".0637"}})
    assert rounded_only.value.conservative_probability == Decimal(".5637") and rounded_only.value.tier == "low"


def test_account_stakes_value_and_skips_high_probability_without_positive_value(account):
    connection, key = account
    no_edge = quote(connection, 30, probability=".90", price=".90")
    break_even = quote(connection, 31, probability=".5125")
    bad_evidence = replace(quote(connection, 32, probability=".8"), settlement_evidence={"signal": {"variants": [.61, -.1]}})
    weak = replace(quote(connection, 33, probability=".90"), settlement_evidence={"signal": {"variants": [.51, .90]}})
    moderate = replace(quote(connection, 34, probability=".86"), settlement_evidence={"signal": {"variants": [.59, .86]}})
    value = quote(connection, 35, probability=".44", price=".34")
    entries = portfolio.enter(connection, [no_edge, break_even, bad_evidence, weak, moderate, value],
                              round_key="value", restart_key=key)
    assert [(entry.quote.market_id, entry.confidence, entry.stake_fen) for entry in entries] == [
        ("35", "high", 15_000), ("34", "medium", 10_000),
    ]
    assert entries[1].quote.value.conservative_probability == Decimal(".59")
    positions = portfolio.open_positions(connection, restart_key=key)
    assert {row["market_id"] for row in positions} == {"34", "35"}
    original = next(row for row in positions if row["market_id"] == "34")
    assert original["model_probability"] == Decimal(".86")
    assert original["settlement_evidence"]["signal"]["variants"] == [.59, .86]


def test_allocation_ranks_value_before_limit_and_same_fixture_deduplication(account):
    connection, key = account
    favorite = quote(connection, 40, probability=".90", price=".84")
    better = replace(quote(connection, 41, probability=".44", price=".34"), fixture_key=favorite.fixture_key)
    medium = quote(connection, 42, sport="basketball", probability=".6")
    shuffled = [favorite, medium, better]
    expected = replace(better, settlement_evidence=better.settlement_evidence | {
        "best_ask_coverage": {"status": "unknown", "reason": "missing_snapshot"}
    })
    preview = portfolio.plan(connection, shuffled, restart_key=key, limit=1)
    assert [entry.quote for entry in preview] == [expected]
    committed = portfolio.enter(connection, shuffled, round_key="ranked", expected=preview, restart_key=key, limit=1)
    assert [entry.quote for entry in committed] == [expected] and committed[0].stake_fen == 15_000
    assert portfolio.plan(connection, [favorite], restart_key=key) == []


def test_equal_conservative_roi_uses_expected_roi_then_preserves_input_order(account):
    connection, key = account
    weaker = quote(connection, 43, probability=".61")
    first = quote(connection, 44, probability=".72")
    second = quote(connection, 45, probability=".72")
    evidence = {"signal": {"min_variant": ".59"}}
    batch = [replace(item, settlement_evidence=evidence) for item in (weaker, second, first)]
    plan = portfolio.plan(connection, batch, restart_key=key)
    assert [item.quote.market_id for item in plan] == ["45", "44", "43"]


def test_higher_value_gets_remaining_cash_ahead_of_higher_probability(connect):
    key = "cash-value-priority"
    with connect() as connection:
        portfolio.restart(connection, restart_key=key, opening_cash_fen=10_000)
        filling = [quote(connection, seed, probability=".75") for seed in range(400, 466)]
        portfolio.enter(connection, filling, round_key="before-priority", restart_key=key)
        risky_favorite = quote(connection, 466, probability=".90", price=".84")
        better = quote(connection, 467, sport="basketball", probability=".44", price=".34")
        planned, = portfolio.plan(connection, [risky_favorite, better], restart_key=key)
        expected = replace(better, settlement_evidence=better.settlement_evidence | {
            "best_ask_coverage": {"status": "unknown", "reason": "missing_snapshot"}
        })
        assert planned.quote == expected and planned.stake_fen == 100
        booked, = portfolio.enter(connection, [risky_favorite, better], round_key="last-cash", restart_key=key)
        assert booked == planned and portfolio.status(connection, restart_key=key)["available_cash_fen"] == 0


def test_replayed_round_retains_pre_value_historical_stake_and_can_settle(account):
    connection, key = account
    old = quote(connection, 36, probability=".59")
    entry, = portfolio.enter(connection, [old], round_key="old-model", restart_key=key)
    assert old.value.tier == entry.confidence == "medium"
    legacy = portfolio._allocation(old, "low", 5_000)
    connection.execute("""
        UPDATE football_notify.sports_portfolio_position SET confidence=%s, stake_fen=%s,fee_fen=%s,units=%s
        WHERE restart_key=%s AND round_key='old-model'
        """, (legacy.confidence, legacy.stake_fen, legacy.fee_fen, legacy.units, key))
    assert portfolio.enter(connection, [], round_key="old-model", expected=[legacy], restart_key=key) == [legacy]
    refund = portfolio.settle(connection, sport=old.sport, fixture_key=old.fixture_key, market_id=old.market_id,
                              outcome=old.outcome, result="refund", evidence={"verified": True},
                              resolved_at=portfolio.store.db_now(connection), restart_key=key)
    assert refund["payout_fen"] == 5_000


def test_changed_quote_or_closed_window_cannot_commit(account):
    connection, key = account
    now = portfolio.store.db_now(connection)
    market = quote(connection, 20, observed=now)
    preview = portfolio.plan(connection, [market], restart_key=key)
    assert len(preview) == 1
    for updated in (replace(market, price="0.55"), replace(market, valid_until=now + timedelta(microseconds=1))):
        with pytest.raises(portfolio.AllocationChanged, match="portfolio_allocation_changed"):
            portfolio.enter(connection, [updated], expected=preview, round_key="changed", restart_key=key)
    assert not portfolio.open_positions(connection, restart_key=key)
    for invalid in ({"price": "NaN"}, {"fee_rate": "-0.01"}, {"model_version": None}):
        with pytest.raises(ValueError):
            replace(market, **invalid)


def test_concurrent_sports_share_last_available_cash(connect):
    key = "cash-race"
    with connect() as connection:
        portfolio.restart(connection, restart_key=key, opening_cash_fen=10_000)
        filling = [quote(connection, seed, probability="0.75") for seed in range(100, 166)]
        portfolio.enter(connection, filling, round_key="before-race", restart_key=key)
        football = quote(connection, 200, probability="0.75")
        basketball = quote(connection, 201, sport="basketball", probability="0.75")
        ready = Barrier(2)

        def reserve(item):
            with connect() as worker:
                ready.wait(timeout=10)
                return portfolio.enter(worker, [item], round_key=item.sport, restart_key=key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            reserved = [item for entries in pool.map(reserve, (football, basketball)) for item in entries]
        assert len(reserved) == 1 and reserved[0].stake_fen == 100
        stats = portfolio.status(connection, restart_key=key)
        assert stats["available_cash_fen"] == 0 and stats["at_risk_fen"] == 10_000
        assert stats["entries"] == 67


def test_formal_direction_values_determine_the_native_allocations(account):
    connection, key = account
    observed = portfolio.store.db_now(connection)
    source = quote(connection, 401, observed=observed)

    def direction(market, price, center, weakest, fee=".05", fixture_key="first"):
        return replace(source, market_id=str(market), fixture_key=fixture_key, price=price,
                       model_probability=center, fee_rate=fee,
                       settlement_evidence={"signal": {"variants": [weakest, *([center] * 9)]}})

    strong_raw = direction(401, ".64", ".75", ".71")
    stale = direction(402, ".50", ".61", ".55", fee=".20")
    lower_expected = direction(403, ".60", ".75", ".70", fee="0")
    winner = direction(404, ".36", ".46", ".42", fee="0")
    same_value = direction(405, ".36", ".46", ".42", fee="0")
    peer = direction(406, ".61", ".72", ".68", fixture_key="second")
    candidates = [strong_raw, stale, lower_expected, winner, same_value, peer]
    assert all(q.value.conservative_probability - q.price > winner.value.conservative_probability - winner.price
               for q in (strong_raw, lower_expected, peer))
    selected = portfolio.plan(connection, candidates, restart_key=key, now=observed)
    assert [a.quote.market_id for a in selected] == ["404", "406"]
    assert selected[0].quote.value.conservative_roi > selected[1].quote.value.conservative_roi
    assert [a.stake_fen for a in selected] == [10_000, 5_000]
    assert portfolio.enter(connection, candidates, expected=selected, round_key="value-rank", restart_key=key) == selected
    assert {(row["market_id"], row["stake_fen"]) for row in portfolio.open_positions(connection, restart_key=key)} == {
        ("404", 10_000), ("406", 5_000),
    }


def test_exact_variant_beats_rounded_edges_at_the_stake_boundary(account):
    connection, key = account
    candidate = quote(connection, 401, price=".50", probability=".62")
    signal = {"variants": [.56375, *([.62] * 9)], "worst_edge": .0637}
    precise = replace(candidate, settlement_evidence={"signal": signal})
    assert "min_variant" not in signal
    assert precise.value.conservative_roi == Decimal(".10") and precise.value.tier == "medium"
    edge_only = {k: v for k, v in signal.items() if k != "variants"}
    old = replace(candidate, settlement_evidence={"signal": edge_only})
    assert old.value.conservative_probability == Decimal(".5637") and old.value.tier == "low"
    allocation, = portfolio.plan(connection, [old], restart_key=key)
    assert allocation.stake_fen == 5_000


def test_fee_adjusted_decimal_odds():
    assert portfolio.decimal_odds(".53", ".05") == 1 / Decimal(".542455")
