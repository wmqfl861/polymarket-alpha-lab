from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import soccer_team_directory as directory

TIP = datetime(2026, 12, 1, 20, tzinfo=UTC)
AT = TIP - timedelta(minutes=2)
INFO = dict(league="ucl", id="example", home="Paris Saint-Germain FC", away="AS Roma",
            home_alias="Paris Saint-Germain", home_id="147399", away_id="147347", kickoff=TIP.isoformat())
ROW = dict(league="ucl", fixture_id="101", home_id="9847", away_id="8686", kickoff=TIP.isoformat(),
           home_names=["Paris Saint-Germain", "PSG"], away_names=["Roma"],
           calendar_reference={"sha256": "1" * 64, "receipt_sha256": "2" * 64, "received_at": AT.isoformat()})
LABELS = SimpleNamespace(same_team=lambda a, b: a == b)
HOME = dict(id=147399, providerId=600, name="Paris Saint-Germain FC", league="ucl", ordering="home")
AWAY = dict(id=147347, providerId=550, name="AS Roma", league="ucl", ordering="away")


def bind(rows=None, info=None, when=AT):
    return calendars.bind_inventory([INFO if info is None else info], [ROW] if rows is None else rows,
                                    LABELS, None, forward_at=when)[0]


def test_live_name_match_cannot_override_the_registered_id_of_the_other_club():
    info = INFO | {"home": "Lille OSC", "home_alias": "Lille", "home_id": "147507"}
    schedule = ROW | {"home_names": ["Lille"], "home_id": "8639"}
    enriched = bind([schedule], info)
    assert enriched["fixture_id"] == schedule["fixture_id"]
    assert enriched["club_identity_evidence"] == {
        "home": directory.CLUBS["ucl", "147507"]._asdict(),
        "away": directory.CLUBS["ucl", "147347"]._asdict(),
    }
    lille = HOME | {"id": 147507, "name": "Lille OSC", "providerId": 899}
    assert directory.ordered_event_teams({"teams": [lille, AWAY]}, enriched)
    assert not directory.ordered_event_teams({"teams": [lille | {"providerId": 123}, AWAY]}, enriched)

    wrong_id = schedule | {"home_id": "11111"}
    assert bind([wrong_id], info) == info
    both_names_match = wrong_id | {"away_names": ["AS Roma"]}
    assert bind([both_names_match], info) == info
    assert bind([both_names_match], info, when=None)["fixture_id"] == schedule["fixture_id"]


def test_forward_exact_registered_alias_requires_two_ordered_clubs_and_the_same_time():
    assert bind(when=None) == INFO
    enriched = bind()
    assert capture.operating_identity(enriched)["fixture_id"] == "101"
    assert enriched["fotmob_home_id"] == "9847" and enriched["fotmob_away_id"] == "8686"
    assert enriched["club_identity_evidence"] == {"away": directory.CLUBS["ucl", "147347"]._asdict()}
    assert enriched["calendar_reference"] == ROW["calendar_reference"] and "club_identity_evidence" not in INFO
    directly_matched = bind([ROW | {"away_names": ["AS Roma"]}])
    assert directly_matched["fixture_id"] == "101" and "club_identity_evidence" not in directly_matched

    for rows in ([ROW | {"kickoff": (TIP + timedelta(seconds=1)).isoformat()}],
                 [ROW | {"home_names": ROW["away_names"], "away_names": ROW["home_names"],
                         "home_id": ROW["away_id"], "away_id": ROW["home_id"]}],
                 [ROW | {"away_names": ["Roma Juniors"]}], [ROW | {"away_id": "123"}],
                 [ROW | {"home_names": ["Other Club"]}], [ROW | {"league": "uel"}],
                 [ROW, ROW | {"fixture_id": "102"}]):
        assert bind(rows=rows) == INFO
    present = INFO | {"id": "prior", "fixture_id": ROW["fixture_id"],
                      "fotmob_home_id": ROW["home_id"], "fotmob_away_id": ROW["away_id"]}
    assert calendars.bind_inventory([INFO, present], [ROW], LABELS, None, forward_at=AT) == [INFO, present]


@pytest.mark.parametrize("override", [
    {"away": "AS Roma Women"}, {"away_id": "550"}, {"away_id": True}, {"league": "uwcl"},
    {"away_id": None}, {"away_id": "0147347"}, {"home_id": None}, {"home_id": "147347"},
])
def test_unregistered_source_identity_is_left_unbound(override):
    supplied = INFO | override
    assert bind(info=supplied) == supplied


def test_registered_evidence_cannot_be_applied_before_publication_after_start_or_outside_windows():
    past = directory.REGISTERED_AT - timedelta(days=4)
    info = INFO | {"kickoff": past.isoformat()}
    assert bind(rows=[ROW | {"kickoff": past.isoformat()}], info=info, when=past - timedelta(minutes=1)) == info
    for when in (TIP + timedelta(seconds=1), TIP - timedelta(hours=12), TIP - timedelta(minutes=10)):
        assert bind(when=when) == INFO


def test_live_market_event_must_supply_distinct_provider_ids_and_both_explicit_ordered_clubs():
    current = bind()
    event = dict(id="77", slug="ucl-match", startTime=TIP.isoformat(), active=True, closed=False, archived=False)
    ref = {"id": "77", "slug": "ucl-match"}
    football = SimpleNamespace(stamp=lambda x: x, _gamma_state=lambda v: "scheduled")
    def check(rows):
        return capture.event_matches(current, ref, event | {"teams": rows}, football, None)
    assert check([AWAY, HOME])
    for rows in ([], [HOME], [HOME, HOME], [AWAY | {"ordering": "home"}, HOME | {"ordering": "away"}],
                 [HOME, AWAY | {"providerId": 42}], [HOME, AWAY | {"league": "sea"}],
                 [HOME, AWAY | {"id": 5}], [HOME, AWAY | {"providerId": None}],
                 [HOME | {"providerId": 550}, AWAY], [HOME | {"name": "Other"}, AWAY]):
        assert not check(rows)


def test_source_identity_failure_makes_no_additional_book_request_and_no_seal(monkeypatch):
    info = bind()
    def no_extra_request(*args, **kwargs):
        pytest.fail("registered club identity added a network request")
    docs = {}
    store = SimpleNamespace(latest=docs.get, save=docs.__setitem__, fetch=no_extra_request)
    source = SimpleNamespace(sha256="c" * 64, receipt_sha256="d" * 64, received_at=AT)
    monkeypatch.setattr(capture, "_collect_contracts", lambda *a: ([{"tokens": {"home": "11"}}],
                                                                   [source], {"event_identity_or_status"}))
    assert not capture.capture_fixture(info, store, None, None, clock=lambda: AT)
    assert not docs
    monkeypatch.setattr(capture, "_collect_contracts", lambda *a: ([], [source], {"no_contract_books"}))
    assert capture.capture_fixture(info, store, None, None, clock=lambda: AT)
    saved, = docs.values()
    assert saved["club_identity_evidence"] == info["club_identity_evidence"]
    assert saved["references"][-1] == ROW["calendar_reference"] and not saved["complete"]
    assert not capture.capture_fixture(info, store, None, None, clock=lambda: AT)

def test_operating_scan_uses_registered_ids_before_the_existing_capture_call(monkeypatch):
    from tools.sports_market_windows import operating

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AT
    observed = []
    monkeypatch.setattr(operating, "datetime", Clock)
    monkeypatch.setattr(operating, "connect_managed", lambda _root: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(capture, "MarketStore", lambda _connection: object())
    monkeypatch.setattr(calendars, "for_week", lambda *_args, **_kwargs: ([ROW], {}, {}))
    def capture_existing(info, *args):
        observed.append(info)
        return True
    monkeypatch.setattr(capture, "capture_fixture", capture_existing)
    assert operating.scan(None, [INFO], LABELS, None) == {"saved": 1}
    assert len(observed) == 1 and observed[0]["fixture_id"] == ROW["fixture_id"]
    assert observed[0]["club_identity_evidence"]["away"]["provider_id"] == "550"


def test_published_directory_and_early_future_calendar_originals_reproduce():
    from tools.sports_market_windows.verify_cup_club_ids import verify

    assert verify() == {"verified_clubs": 5, "ordered_historical_identity_comparisons": 5,
                        "as_yet_unplayed_calendar_examples": 5, "originals": 40,
                        "additional_http_at_capture": 0, "new_scheduled_window_observations": 0}


def test_offline_registration_rejects_ambiguous_names_other_sports_wrong_ids_and_incomplete_pages():
    from tools.sports_market_windows.verify_cup_club_ids import checked_rows

    foreign = AWAY | {"id": 101127, "league": "sea", "alias": "Roma"}
    assert checked_rows([AWAY, foreign], [], "AS Roma", AWAY) == {"Roma"}
    invalid = [([AWAY, foreign | {"providerId": 551}], []), ([AWAY, foreign | {"league": "nba"}], []),
               ([AWAY, foreign | {"league": "uwcl"}], []), ([AWAY, foreign | {"id": AWAY["id"]}], []),
               ([AWAY, foreign | {"league": "ucl"}], []), ([AWAY, foreign | {"name": "Roma II"}], []),
               ([AWAY | {"id": 123}, foreign], []), ([AWAY, foreign], [foreign]), ([AWAY] * 100, [])]
    for page, tail in invalid:
        with pytest.raises(AssertionError):
            checked_rows(page, tail, "AS Roma", AWAY)
