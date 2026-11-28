from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_capture as capture
from polymarket_alpha_lab.papersim.euro_soccer_sources import Fixture
from polymarket_alpha_lab.papersim.sports_capture_windows import capture_window, coverage, week_start


TIP = datetime(2026, 11, 28, 15, tzinfo=UTC)
GAME = Fixture("por", "2026/2027", "regular", "50", "11", "10", "Home", "Away", TIP,
               "scheduled", None, TIP - timedelta(days=1), "a" * 64)


@pytest.mark.parametrize(("minutes", "slot"), [(76, None), (75, "lineup"), (31, "lineup"),
                          (30, "forward"), (20, None), (3, "closing"), (0, None)])
def test_window_boundaries(minutes, slot):
    assert capture_window(TIP, TIP - timedelta(minutes=minutes)) == slot


def test_phase_zero_counts_independent_calendars_and_never_combines_snapshots():
    identity = capture.identity(GAME)
    docs = [identity | {"slot": name, "received_at": (TIP - timedelta(minutes=lead)).isoformat(),
                        "complete": done, "book_sha256": str(i) * 64, "gaps": []}
            for i, (name, lead, done) in enumerate([("lineup", 65, True), ("forward", 25, False),
                                                    ("closing", 2, True)], 1)]
    missing = identity | {"fixture_id": "51"}
    r = coverage([identity, missing], docs, week_start(TIP), TIP, {"por", "nor"})["leagues"]
    assert r["por"]["scheduled"] == 2
    assert r["por"]["books_received"] == dict(lineup=1, forward=1, closing=1)
    assert r["por"]["same_batch_complete"] == dict(lineup=1, forward=0, closing=1)
    assert r["por"]["all_three_complete"] == 0
    assert r["nor"]["three_window_rate"] is None
    with pytest.raises(ValueError, match="duplicate"):
        coverage([identity], docs + docs[:1], week_start(TIP), TIP, {"por"})


def test_lineup_cannot_capture_predicted_eleven(monkeypatch):
    at = TIP - timedelta(minutes=65)
    store = SimpleNamespace(fetch=lambda *a, **k: SimpleNamespace(raw=b"{}", sha256="b"*64, received_at=at))
    monkeypatch.setattr(capture, "parse_prematch_news", lambda *a, **k: SimpleNamespace(
        blockers=(), lineup_mode="predicted", home=object(), away=object()))
    assert capture._lineup(store, GAME, lambda: at) is None
