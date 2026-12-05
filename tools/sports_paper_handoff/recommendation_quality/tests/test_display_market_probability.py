import pytest

from tools.sports_paper_handoff.focus_quote_expiry.tests.test_focus_quote_expiry import observation, render


@pytest.mark.parametrize("basis", ["same_batch_midpoint", None, "selected_ask"])
def test_only_the_verified_same_batch_market_probability_is_labelled_as_a_reference(basis):
    entry = observation(1, 100) | {"market_probability": 0.42, "market_probability_basis": basis}
    body = render([entry])
    assert "模型概率 70.0%" in body
    assert "保本胜率 51.2%" in body or "保本胜率 51.3%" in body
    assert ("盘口参考 42.0%" in body) == (basis == "same_batch_midpoint")
