"""Real entry and settlement on an isolated native PostgreSQL sports paper ledger."""
from datetime import timedelta
from decimal import Decimal

import pytest

from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio
from tests.test_sports_paper_runtime_adoption import db as db, native as native


@pytest.fixture
def account(db):
    connect, _dump = db
    key = "sports-paper-test"
    with connect() as connection:
        portfolio.restart(connection, restart_key=key)
        yield connection, key


def quote(connection, seed, *, sport="football", probability="0.55", price="0.5", observed=None, kickoff=None):
    observed = observed if observed is not None else portfolio.store.db_now(connection)
    return portfolio.Quote(
        sport=sport, fixture_key=f"fixture-{seed}", market_id=str(seed), outcome="Yes",
        model_probability=probability, price=price, fee_rate="0.05", observed_at=observed,
        valid_until=observed + timedelta(minutes=5), kickoff=kickoff or observed + timedelta(hours=1),
        token_id=f"token-{seed}", fixture_revision=1, model_version="original-model",
        condition_id=f"condition-{seed}", settlement_evidence={
            "pinned": [str(seed)], "fixture": {"home": "Home Team", "away": "Away Team"},
        },
    )


def test_win_loss_refund_and_half_payout_use_original_contract(account):
    connection, key = account
    observed = portfolio.store.db_now(connection)
    kickoff = observed + timedelta(seconds=1)
    markets = [quote(connection, seed, observed=observed, kickoff=kickoff,
                     probability="0.6", price="0.4", sport="basketball" if seed % 2 else "football")
               for seed in range(300, 304)]
    portfolio.enter(connection, markets, round_key="settlement", restart_key=key)

    def settle(market, result, **overrides):
        arguments = {
            "sport": market.sport, "fixture_key": market.fixture_key, "market_id": market.market_id,
            "outcome": market.outcome, "token_id": market.token_id, "fixture_revision": market.fixture_revision,
            "condition_id": market.condition_id, "model_version": market.model_version,
            "result": result, "evidence": {"result": result}, "resolved_at": portfolio.store.db_now(connection),
        }
        return portfolio.settle(connection, restart_key=key, **(arguments | overrides))

    with pytest.raises(portfolio.PortfolioError, match="portfolio_result_time_invalid"):
        settle(markets[0], "win", resolved_at=observed)
    with pytest.raises(portfolio.PortfolioError, match="portfolio_contract_mismatch"):
        settle(markets[2], "refund", token_id="wrong-token")
    assert settle(markets[2], "refund")["payout_fen"] == 15_000
    connection.execute("SELECT pg_sleep(GREATEST(0, extract(epoch FROM (%s - clock_timestamp()))) + 0.01)", (kickoff,))
    win = settle(markets[0], "win")
    assert win["payout_fen"] == 36_408 and settle(markets[0], "win") == win
    assert settle(markets[1], "loss")["payout_fen"] == 0
    assert settle(markets[3], "split")["payout_fen"] == 18_204
    with pytest.raises(portfolio.PortfolioError, match="portfolio_result_conflict"):
        settle(markets[0], "loss")
    report = portfolio.status(connection, restart_key=key)
    assert report["wins"] == report["losses"] == report["refunds"] == report["splits"] == 1
    assert report["settled_payout_fen"] == 69_612
    assert report["realized_pnl_fen"] == 9_612 and report["available_cash_fen"] == report["equity_fen"] == 1_009_612
    assert report["by_sport"]["football"]["realized_pnl_fen"] == 21_408
    assert report["by_sport"]["basketball"]["realized_pnl_fen"] == -11_796
    assert report["by_confidence"]["high"]["realized_pnl_fen"] == 9_612
    assert report["by_confidence"]["low"]["settled_positions"] == 0
    by_market = {row["market_id"]: row for row in portfolio.statement(connection, restart_key=key)}
    assert by_market["300"]["pnl_fen"] == 21_408
    assert by_market["301"]["pnl_fen"] == -15_000
    assert by_market["302"]["pnl_fen"] == 0
    assert by_market["303"]["pnl_fen"] == 3_204
    assert not portfolio.open_positions(connection, restart_key=key)
    latest = quote(connection, 304, probability="0.60")
    allocation, = portfolio.plan(connection, [latest], restart_key=key)
    assert allocation.stake_fen == 10_096


def test_entry_persists_price_fee_units_and_cash_once(db):
    connect, _dump = db
    account_key = "sports-fees-test"
    with connect() as writer:
        original = portfolio.restart(writer, restart_key=account_key)
        fixture = quote(writer, 814, price="0.4", probability="0.6")
        allocation, = portfolio.enter(writer, [fixture], round_key="fees", restart_key=account_key)
        assert (allocation.stake_fen, allocation.fee_fen, allocation.confidence) == (15_000, 437, "high")
        assert allocation.units.quantize(Decimal(".000001")) == Decimal("364.077670")
        assert portfolio.enter(writer, [], round_key="fees", restart_key=account_key) == [allocation]
    with connect() as fresh:
        row, = portfolio.open_positions(fresh, restart_key=account_key)
        assert (row["price"], row["fee_rate"], row["stake_fen"], row["fee_fen"], row["units"]) == (
            Decimal(".4"), Decimal(".05"), 15_000, 437, allocation.units,
        )
        report = portfolio.status(fresh, restart_key=account_key)
        assert original["available_cash_fen"] == 1_000_000
        assert (report["entries"], report["at_risk_fen"], report["available_cash_fen"], report["equity_fen"]) == (
            1, 15_000, 985_000, 1_000_000,
        )


@pytest.mark.parametrize(("method", "args", "kwargs"), [
    ("status", (), {}),
    ("restart", (), {}),
    ("plan", ([],), {}),
    ("enter", ([],), {"round_key": "unused"}),
    ("open_positions", (), {}),
    ("statement", (), {}),
    ("settle", (), {"sport": "football", "fixture_key": "unused", "market_id": "unused",
                    "outcome": "Yes", "result": "refund", "evidence": {}, "resolved_at": None}),
])
def test_paper_account_key_required_before_database_access(method, args, kwargs):
    class NoDatabaseAccess:
        def __getattr__(self, _name):
            raise AssertionError("a missing account key must be rejected before touching the connection")

    operation = getattr(portfolio, method)
    connection = NoDatabaseAccess()
    with pytest.raises(TypeError, match="restart_key"):
        operation(connection, *args, **kwargs)
    for key in (None, "", "   "):
        with pytest.raises(ValueError, match="^paper_account_key_required$"):
            operation(connection, *args, **kwargs, restart_key=key)
