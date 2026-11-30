from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio
from polymarket_alpha_lab.papersim.football_evidence import collect as forward
from polymarket_alpha_lab.papersim.sports_settlement import basketball, database as store, service as runtime
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb as Jsonb


def test_football_settlement_uses_original_result_and_token_only_once(connect, monkeypatch):
    with connect() as db:
        db.execute("SET search_path=football_notify,pg_catalog")
        forward.ensure_schema(db)
        account = portfolio.restart(db, restart_key="synthetic-settlement")
        now = store.db_now(db)
        kickoff = now + timedelta(minutes=30)
        condition = "0x" + "a"*64
        quote = portfolio.Quote("football", "original-fixture", "111", "Over", Decimal("0.65"), Decimal(".4"),
                                Decimal(".05"), now, now + timedelta(minutes=5), kickoff, "222", 2, "v1", condition)
        original, = portfolio.enter(db, [quote], round_key="live-issue", restart_key="synthetic-settlement")
        base = {"fixture_key": quote.fixture_key, "fixture_revision":2, "market_id":"111", "outcome":"Over",
                "kickoff":kickoff}
        contract = base | {"league":"epl","fixture_id":"42","team_ids":["10","20"],"provider_league_id":"47",
                           "market_kind":"total","line":2.5,"side":"over","condition_id":condition,"token_id":"222",
                           "rule":forward.RULE,"source_url":"https://gamma-api.polymarket.com/markets/111","evidence":{}}
        def save(table,row):
            keys = list(row)
            values = [Jsonb(v) if isinstance(v,dict) else v for v in row.values()]
            db.execute("INSERT INTO "+table+" (" + ",".join(keys)+") VALUES (" + ",".join(["%s"]*len(keys))+")", values)
        save("football_forward_contract", contract)
        later = kickoff + timedelta(hours=2)
        monkeypatch.setattr(store, "db_now", lambda _: later)
        monkeypatch.setattr(portfolio.store, "db_now", lambda _: later)
        proof = {"rule":forward.RULE,"token_id":"222","condition_id":condition,"source_status":"FT"}
        result = base | {"won":True, "state":"resolved", "home_goals":2, "away_goals":1,
                         "observed_at":later, "source_url":"https://www.fotmob.com/matches/42","evidence":proof}
        save("football_forward_result", result | {"model_version":"other"})
        assert runtime.settle(db, restart_key="synthetic-settlement")["outcomes"] == {"awaiting_source":1}
        save("football_forward_result", result | {"model_version":"v1"})
        assert runtime.settle(db, restart_key="synthetic-settlement")["outcomes"] == {"win":1}
        assert runtime.settle(db, restart_key="synthetic-settlement")["due"] == 0
        updated = portfolio.status(db, restart_key="synthetic-settlement")
        assert updated["at_risk_fen"] == 0 and updated["wins"] == 1 and original.stake_fen == 15_000
        assert updated["available_cash_fen"] == account["opening_cash_fen"] + updated["realized_pnl_fen"]


def test_basketball_settlement_rejects_changed_frozen_contract(monkeypatch):
    from datetime import datetime, UTC
    import pytest
    now = datetime.now(UTC)
    signal = {"market_id":"42", "outcome":"Under", "token_id":"22", "condition_id":"abc","model_version":"v9"}
    bet = dict(signal, kickoff=now, settlement_evidence={"fixture":{"kickoff":now.isoformat()}, "signal":signal})
    result = {"result":"loss", "evidence":{"final":"105-107"}, "resolved_at":now}
    monkeypatch.setattr(basketball, "result", lambda *args: result)
    assert runtime.basketball_result(bet, now) == result
    changed = deepcopy(bet)
    changed["settlement_evidence"]["signal"]["token_id"]="14"
    with pytest.raises(ValueError, match="identity_mismatch"):
        runtime.basketball_result(changed, now)
