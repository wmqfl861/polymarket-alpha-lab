"""Daily basketball entry point and published NBA archive regressions, available offline."""

from contextlib import nullcontext
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import basketball_study
from polymarket_alpha_lab.papersim.basketball_study import __main__, models, nba_ratings


def test_entry_dispatches_the_daily_study_on_one_owned_connection(monkeypatch, capsys):
    connection = object()
    seen = []

    def study(db):
        seen.append(db)
        return {"state": "public_update_running"}

    monkeypatch.setattr(basketball_study, "daily", SimpleNamespace(study=study), raising=False)
    monkeypatch.setattr(basketball_study, "database", SimpleNamespace(connect=lambda: nullcontext(connection)), raising=False)
    __main__.main([])
    assert seen == [connection]
    assert json.loads(capsys.readouterr().out) == {"state": "public_update_running"}

    with pytest.raises(SystemExit) as refused:
        __main__.main(["unsupported-task"])
    assert refused.value.code == 2 and seen == [connection]
    assert "unsupported-task" not in capsys.readouterr().err


def test_native_error_details_stay_out_of_the_service_output(monkeypatch, capsys):
    def failed_connect():
        raise RuntimeError("sensitive diagnostic fixture")

    monkeypatch.setattr(basketball_study, "daily", SimpleNamespace(), raising=False)
    monkeypatch.setattr(basketball_study, "database", SimpleNamespace(connect=failed_connect), raising=False)
    with pytest.raises(SystemExit) as error:
        __main__.main([])
    assert error.value.code == "basketball_study_failed_RuntimeError"
    assert capsys.readouterr() == ("", "")


def test_published_nba_ratings_replay_from_this_checkout():
    repo = Path(__file__).resolve().parents[1]
    archive = repo / "docs/paper-sim/research/league-admission-20261119/nba/games-2026-27.json.gz"
    assert sha256(archive.read_bytes()).hexdigest() == "f0f6e063661db7769a4f69633d12e4d721ce39b3d8647613d433ebc670ef077d"
    with gzip.open(archive, "rt", encoding="utf-8") as stored:
        finals = nba_ratings.prepare(json.load(stored)["games"])
    projections = nba_ratings.replay(finals, minimum_games=8, season=2026)
    values = {event: [p.margin, p.total, p.margin_sigma, p.total_sigma] for event, p in projections.items()}
    raw = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    # Fixed by an independent run of the hash-verified published basketball_nba_ratings source.
    assert (len(finals), len(projections), nba_ratings.VERSION) == (210, 86, "wp-nba-ratings-20261122-v1")
    assert sha256(raw).hexdigest() == "d0e9dd9ac90a655bbfaa604879f5727ddd8d7cd5e794d09a926202eabd94263b"


def test_incumbent_retest_excludes_neutral_targets_and_keeps_their_observed_history():
    tip = datetime(2026, 12, 4, tzinfo=UTC)
    template = models.nba_archive("2026-27")[0][0]
    games = []
    for day in range(1, 11):
        date = f"2026-11-{day:02}"
        games.append(dict(template, event_id=str(day), date=date, started=date + "T22:00:00Z", neutral=day == 9))
    snapshot = models.nba_snapshot(games, "2026-27", tip)
    neutral = games[8]
    next_game = games[9]
    assert models._prediction(snapshot, neutral["home"], neutral["away"], neutral["date"]) is not None
    expected = models._prediction(snapshot, next_game["home"], next_game["away"], next_game["date"])

    first, cached = models.nba_retest(games, snapshot, {}, {}, {})
    assert first["A"]["paired_games"] == first["completed_games"] == 10
    assert first["eligible_games"] == 1 and "9" not in cached
    assert cached["10"]["prediction"]["p_home"] == expected.p_home

    # Obtain a valid prior-day hash from a previous run that treated this fixture as a home game.
    previous_venues = [dict(row, neutral=False) for row in games]
    previous, stale_cache = models.nba_retest(previous_venues, snapshot, {}, {}, {})
    assert previous["eligible_games"] == 2 and stale_cache["9"]["prediction"] is not None
    assert models.nba_retest(games, snapshot, {}, {}, stale_cache) == (first, cached)


def test_european_parity_probe_reproduces_registered_forecasts_from_published_inputs():
    from tools.analysis.europe_basketball_model_parity import report

    result = report()
    vtb, rest = result["vtb_scope"], result["eurocup_rest"]
    assert vtb["registered_scope_replay"] == pytest.approx(vtb["published"], abs=1e-10)
    assert rest["known_finals_at_both_cutoffs"] == 1621
    assert rest["fixture_day_replay"]["total"] == pytest.approx(rest["published_total"])

def test_import_and_missing_binding_work_without_postgres_driver(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    program = """
import sys
sys.modules['psycopg'] = None
sys.path.insert(0, sys.argv[1])
from polymarket_alpha_lab.papersim.basketball_study import __main__, models, research
assert callable(research.refresh_research)
assert models.ARCHIVE.is_dir()
__main__.main([])
"""
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(repo / "src")],
                          cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1
    assert proc.stdout == "" and proc.stderr.strip() == "basketball_study_failed_StoreError"
