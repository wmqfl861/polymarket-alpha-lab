"""FX-74. Formal settlement evidence, side mapping and the actual paper cash flows."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json

import pytest

from polymarket_alpha_lab.papersim import cli, evaluation, report, settle, split_settlement, store
from polymarket_alpha_lab.papersim.adapters import polymarket

AT = datetime(2026, 12, 1, 12, tzinfo=UTC)
URL = f"{polymarket.GAMMA_MARKETS_BY_CONDITION_URL}/71"
MARKET = {
    "id": "71", "conditionId": "cond-71", "slug": "match-total-2pt5",
    "closed": True, "closedTime": (AT - timedelta(minutes=1)).isoformat(),
    "umaResolutionStatus": "resolved", "acceptingOrders": False,
    "outcomes": '["Under","Over"]', "sportsMarketType": "totals",
    "clobTokenIds": '["72","73"]', "outcomePrices": '["0.5","0.50"]',
    "description": "Under the contingencies described this market will resolve 50-50.",
}


def source(data, url=URL):
    content = json.dumps(data).encode()
    digest = sha256(content).hexdigest()
    snapshot = dict(content=content, content_sha256=digest, byte_length=len(content),
                    source=url, kind=polymarket.SOURCE_KIND_GAMMA, fetched_at=AT)
    obs = store.MarketOutcomeObservation(condition_id="cond-71", market_id="71",
                                         market_slug="match-total-2pt5", yes_token_id="73", no_token_id="72",
                                         outcome="SPLIT", observed_at=AT, confirmed_at=AT,
                                         source_kind="gamma_close", source_ref=url, source_snapshot_sha256=digest)
    return snapshot, obs


@pytest.mark.parametrize(("side", "stake", "price", "shares", "proceeds", "gross", "net"), [
    ("YES", "10", "0.40", "25.01", "12.505", "2.505", "2.395"),
    ("NO",  "12", "0.60", "19.99", "9.995", "-2.005", "-2.115"),
])
def test_fx74_registered_split_pays_half_the_held_shares(side, stake, price, shares, proceeds, gross, net):
    snapshot, obs = source(MARKET)
    assert split_settlement.verify_observation(snapshot, obs) == MARKET
    observed = settle.CapturedOutcome.from_row({"outcome_id": 4, **obs.comparison()})
    stake, price, shares = map(Decimal, (stake, price, shares))
    fee = Decimal("0.11")
    opening = settle.OpeningCash(2, -(stake + fee), fee)
    entry = settle.OpenSettleEntry(1, 2, "football", side, stake, price, "sports",
                                  AT - timedelta(hours=1), condition_id=obs.condition_id, market_id=obs.market_id,
                                  outcome=observed, entry_fee=fee, opening_cash=opening, shares=shares)
    decision = settle.plan_settlement(entry)
    record = decision.record.validate()
    assert (decision.classification, record.win_loss, record.source_outcome_id) == ("SPLIT", None, 4)
    assert (record.proceeds, record.pnl_gross, record.fee_total, record.pnl_net) == (
        Decimal(proceeds), Decimal(gross), fee, Decimal(net))
    assert record.cash_reason() == "SETTLE_SPLIT"
    assert record.cash_amount(entry_fee=fee) == record.proceeds
    assert record.cash_amount(entry_fee=fee) + opening.amount == Decimal(net)

    financial = evaluation.EvaluationCandidate(
        "1", "soccer", "totals", "g", "match", accepted=True, side=side,
        stake=float(stake), fill_price=float(price), fee_category="sports", outcome="SPLIT",
        recorded_pnl=float(record.pnl_gross), recorded_fee=float(fee))
    for basis in (evaluation.PNL_BASIS_RECORDED, evaluation.PNL_BASIS_RECOMPUTED):
        queue, = evaluation.evaluate_queues([financial], pnl_basis=basis).queues
        assert (queue.counts.split, queue.counts.settled, queue.fills.hit_rate) == (1, 1, None)
        counts = report.report_json_value(queue)["counts"]
        assert counts["split"] == 1
        assert cli._jsonify(queue)["counts"] == counts
        assert queue.roi.net_pnl == pytest.approx(float(net))


@pytest.mark.parametrize("change", [
    {"closed": False}, {"umaResolutionStatus": "proposed"}, {"resolved": False},
    {"acceptingOrders": True}, {"outcomePrices": '[0.5,0.5000000000000000000001]'},
    {"outcomePrices": '["NaN",0.5]'}, {"outcomePrices": None}, {"outcomes": '["Over","Under"]'},
    {"clobTokenIds": '["74","73"]'}, {"conditionId": "other"}, {"id": "72"},
    {"closedTime": (AT + timedelta(seconds=1)).isoformat()}, {"closedTime": None},
])
def test_fx74_open_half_prices_terms_or_wrong_identities_cannot_settle(change):
    snapshot, obs = source({**MARKET, **change})
    with pytest.raises(store.PapersimStoreError):
        split_settlement.verify_observation(snapshot, obs)


def test_fx74_selects_exactly_one_contract_in_its_registered_gamma_event():
    event = {"id": "52", "markets": [dict(MARKET, id="80", conditionId="other"), MARKET]}
    snapshot, obs = source(event, f"{polymarket.GAMMA_EVENTS_URL}/52")
    assert split_settlement.verify_observation(snapshot, obs) == MARKET
    for data, url in ((dict(event, markets=[MARKET, MARKET]), snapshot["source"]),
                      (event, f"{polymarket.GAMMA_EVENTS_URL}/53")):
        snap, observation = source(data, url)
        with pytest.raises(store.PapersimStoreError):
            split_settlement.verify_observation(snap, observation)
    with pytest.raises(store.PapersimStoreError):
        split_settlement.verify_observation(snapshot, replace(obs, source_snapshot_sha256="c" * 64))


def test_fx74_receipt_hash_links_one_get_request_and_its_actual_time():
    from polymarket_alpha_lab.papersim import euro_soccer_store as archive

    data, _ = source(MARKET)
    request = {"method": "GET", "url": URL, "body": None}
    key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    doc = {"namespace": archive._NAMESPACE, "request": request, "request_key": key,
           "body_sha256": data["content_sha256"], "received_at": AT.isoformat(), "requested_at": AT.isoformat()}
    receipt = {"kind": archive._RECEIPT, "source": key, "fetched_at": AT, "content": archive._encode(doc)}
    assert split_settlement.study_receipt(receipt) == (data["content_sha256"], URL)
    for forged in (dict(doc, request=dict(request, url=URL + "9")), dict(doc, request_key="wrong"),
                   dict(doc, requested_at=(AT + timedelta(seconds=1)).isoformat())):
        with pytest.raises(store.PapersimStoreError):
            split_settlement.study_receipt(dict(receipt, content=archive._encode(forged)))
