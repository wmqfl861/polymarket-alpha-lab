from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim import strategy_weekly


def test_weekly_information_and_realization_match_two_known_probabilities_by_layer():
    monday = datetime(2026, 11, 23, tzinfo=UTC)
    rows = []
    for group, (model, market, wins, count) in enumerate(((0.5,0.8,4,5), (0.75,0.5,3,4))):
        for i in range(count):
            rows.append({"layer":"repository_scan","queue":"soccer/total","fixture":(group,i),
                         "market":(group,i),"side":"over","kickoff":monday+timedelta(days=i),
                         "model":model,"mid":market,"payout":int(i<wins),"rate":0.05,
                         "price_basis":"recorded_entry","price":0.4 if group else None})
    rows.append({**rows[-1],"layer":"small_cny","payout":0.5})
    result = strategy_weekly.weekly_report(rows,monday,monday+timedelta(days=7))["layers"]
    b1 = result["repository_scan"]["queues"]["soccer/total"]
    assert b1["information"]["market"]["estimate"] == pytest.approx(1)
    assert b1["information"]["model"]["estimate"] == pytest.approx(1)
    assert b1["information"]["model"]["interval_95"] is None
    line = b1["realization"]["primary"]
    assert line["bets"] == 4
    assert line["claimed_cents"] == pytest.approx(33.8)
    assert line["realized_cents"] == pytest.approx(33.8)
    small = result["small_cny"]["queues"]["soccer/total"]
    assert small["information"]["fixtures"] == 0
    assert small["realization"]["primary"]["realized_cents"] == pytest.approx(8.8)
