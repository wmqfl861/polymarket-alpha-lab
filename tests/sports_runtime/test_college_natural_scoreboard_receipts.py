from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
import os
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from polymarket_alpha_lab.papersim import snapshots, store_psycopg
from polymarket_alpha_lab.papersim.basketball_study import public_data
from polymarket_alpha_lab.papersim.sports_focus_archive import Originals
from polymarket_alpha_lab.papersim.sports_settlement import college_forward, college_scoreboard_receipts as receipts
from tests.test_papersim_report_store_native import _managed_test_postgres, repo


KEY = ("cbb", date(2026, 12, 6))
PAST = ("cbb", date(2026, 12, 4))
NOW = datetime(2026, 12, 6, 9, 48, tzinfo=UTC)
RAW = b'{ "leagues": [ {"slug": "mens-college-basketball"} ], "events" : [] }'


def fake_transport(monkeypatch, body=RAW):
    calls = []

    def fetch(url, *, opener, budget, now_utc):
        calls.append(url)
        return body, now_utc() + timedelta(seconds=3)

    monkeypatch.setattr(public_data.pm, "_fetch_bytes", fetch)
    return calls


def load(root, targets=None, keys=None, now=NOW):
    return receipts.read_boards(college_forward.board, [KEY] if keys is None else keys,
                                {KEY} if targets is None else targets, lambda: now, time.monotonic() + 5, root=root)


def test_unconfigured_or_price_window_keeps_the_original_request_count_and_avoids_the_archive(monkeypatch):
    calls = fake_transport(monkeypatch)
    monkeypatch.setattr(store_psycopg, "connect_managed", lambda *a: pytest.fail("unexpected archive connection"))
    for root, targets in [(None, {KEY}), (None, set()), ("/unused", set())]:
        boards, written = load(root, targets)
        assert written is None and set(boards) == {KEY} and boards[KEY]["games"] == {}
    assert calls == [receipts.board_url(*KEY)] * 3


def test_archive_failure_leaves_parsed_games_available_and_does_not_retry_http(tmp_path, monkeypatch):
    calls = fake_transport(monkeypatch)
    boards, written = load(tmp_path, keys=[KEY, PAST])
    assert set(boards) == {KEY, PAST} and all(board["games"] == {} for board in boards.values())
    assert sorted(calls) == sorted(receipts.board_url(*key) for key in [KEY, PAST])
    assert written == {"state": "partial", "expected": 1, "references": {}, "gaps": {"archive_unavailable": 1}}
    assert public_data.response_observer.get() is None


@pytest.mark.parametrize('module_name', ['psycopg', 'unrelated_module'])
def test_missing_archive_driver_only_marks_the_receipt_gap(module_name, tmp_path, monkeypatch):
    calls = fake_transport(monkeypatch)
    instance = tmp_path / '.local/postgres/instance.json'
    instance.parent.mkdir(parents=True)
    instance.write_text('{}')

    def unavailable(root):
        raise ModuleNotFoundError(name=module_name)

    monkeypatch.setattr(store_psycopg, 'connect_managed', unavailable)
    if module_name == 'psycopg':
        boards, receipt = load(tmp_path)
        assert boards[KEY]['games'] == {} and receipt['gaps'] == {'archive_unavailable': 1}
    else:
        with pytest.raises(ModuleNotFoundError) as failure:
            load(tmp_path)
        assert failure.value.name == module_name
    assert calls == [receipts.board_url(*KEY)]


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="native managed and research databases are opt-in")
def test_natural_scan_archives_only_its_existing_target_slates_and_price_window_preserves_forecast(
        repo, research_connect, monkeypatch):
    from polymarket_alpha_lab.papersim.basketball_study.cache import save_cache
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from polymarket_alpha_lab.papersim.sports_settlement import college, database
    from tools.sports_paper_handoff.fx48.settlement.compare_native import official

    root, _ = repo
    with _managed_test_postgres(root, monkeypatch), research_connect() as conn:
        now = database.db_now(conn).replace(hour=15, minute=0, second=0, microsecond=0) + timedelta(days=1)
        tip = now + timedelta(hours=3)
        day = college.season_day(tip)
        through = day - timedelta(days=2)
        monkeypatch.setattr(college, "SEED_THROUGH", through)
        monkeypatch.setenv("PAL_PREDICTION_STUDY_ROOT", str(root))
        observed = []

        def fetch(url, *, opener, budget, now_utc):
            observed.append(url)
            target = parse_qs(urlsplit(url).query)["dates"] == [day.strftime("%Y%m%d")]
            payload = {"leagues": [{"slug": "mens-college-basketball"}],
                       "events": [official(tip, final=False)] if target else []}
            return json.dumps(payload).encode(), now_utc()

        monkeypatch.setattr(public_data.pm, "_fetch_bytes", fetch)
        monkeypatch.setattr(college_forward, "_market", lambda *args: (None, "market_unavailable"))
        save_cache(conn, college.KEY, {
            "version": college.VERSION, "registered_at": public_data.utc_iso(now - timedelta(days=3)),
            "leagues": {league: {"through": str(through), "ratings": {"1": [10.0, 8], "8": [1.0, 7]}}
                        for league in college.LEAGUES},
        })
        info = {"id": "ncaa-natural-archive", "league": "cbb", "sport": "basketball", "state": "scheduled",
                "home": "Hawks", "away": "Pistons", "home_abbr": "atl", "away_abbr": "det",
                "kickoff": public_data.utc_iso(tip), "watch": False}
        replace_fixture(conn, info, tip, now)
        report = college_forward.collect(conn, now=now)
        expected = sorted(receipts.board_url("cbb", d) for d in (day - timedelta(days=1), day))
        assert sorted(observed) == expected
        assert report["new_forecasts"] == 1
        assert report["scoreboard_receipts"]["state"] == "complete"
        assert sorted(ref["source"] for ref in report["scoreboard_receipts"]["references"].values()) == expected
        stored = conn.execute("SELECT * FROM college_basketball_forecast WHERE fixture_key=%s", (info["id"],)).fetchone()
        assert stored["home_probability"] == pytest.approx(college.probability({"1": [10.0, 8], "8": [1.0, 7]},
                                                                              "1", "8", False))
        window_now = tip - timedelta(minutes=25)
        conn.execute("UPDATE fixture SET last_seen=%s WHERE id=%s", (window_now, info["id"]))
        observed.clear()
        window = college_forward.collect(conn, now=window_now, window_only=True)
        assert sorted(observed) == expected
        assert window["new_forecasts"] == 0 and "scoreboard_receipts" not in window
        assert conn.execute("SELECT * FROM college_basketball_forecast WHERE fixture_key=%s",
                            (info["id"],)).fetchone() == stored


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="native managed archive is opt-in")
def test_native_receipts_preserve_bytes_and_distinct_clocks_even_for_a_rejected_scoreboard(repo, monkeypatch):
    root, _ = repo
    url = receipts.board_url(*KEY)
    with _managed_test_postgres(root, monkeypatch):
        calls = fake_transport(monkeypatch)
        first, first_receipt = load(root, keys=[KEY, PAST])
        second, second_receipt = load(root, now=NOW + timedelta(minutes=10))
        assert all(set(boards[KEY]["games"]) == set() for boards in (first, second))
        assert sorted(calls) == sorted([url, receipts.board_url(*PAST), url])
        damaged_calls = fake_transport(monkeypatch, body=b"<html>not a scoreboard</html>")
        damaged, damaged_receipt = load(root, now=NOW + timedelta(minutes=20))
        assert damaged_calls == [url] and damaged[KEY] is None
        reports = [first_receipt, second_receipt, damaged_receipt]
        refs = [r["references"]["cbb/2026-12-06"] for r in reports]
        assert all(r["state"] == "complete" and r["expected"] == 1 and r["gaps"] == {} for r in reports)
        assert len({r["receipt_sha256"] for r in refs}) == 3
        with store_psycopg.connect_managed(root) as conn:
            read = Originals(conn)
            for idx, ref in enumerate(refs):
                stamp = NOW + timedelta(minutes=10 * idx)
                receipt = read.receipt(ref)
                assert receipt["request"] == {"method": "GET", "url": url, "body": None}
                assert datetime.fromisoformat(receipt["requested_at"]) == stamp
                assert datetime.fromisoformat(receipt["received_at"]) == stamp + timedelta(seconds=3)
            assert refs[0]["sha256"] == refs[1]["sha256"] == sha256(RAW).hexdigest()
            assert read.response(refs[0])[1] == json.loads(RAW)
            assert snapshots.read_snapshot(conn, refs[0]["sha256"])["content"] == RAW
            assert snapshots.read_snapshot(conn, refs[-1]["sha256"])["content"] == b"<html>not a scoreboard</html>"
