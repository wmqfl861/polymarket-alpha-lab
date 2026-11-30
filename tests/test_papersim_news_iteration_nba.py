import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim import news_iteration_nba as nba
from polymarket_alpha_lab.papersim.basketball_scan import models
from polymarket_alpha_lab.papersim.basketball_study.public_data import (
    document_digest,
    utc_iso,
)

TIP = datetime(2026, 11, 27, 1, tzinfo=UTC)
CUT = TIP - timedelta(minutes=27)
AS_OF = TIP + timedelta(hours=4)
KEY = "internal-test-fixture-not-for-export"
ORIGIN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event="
ID = "401900001"
SOURCE = ORIGIN + ID
ACCESS = {"shots": True, "results": True, "cache": True, "notes": True}


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows


class Peer:
    def __init__(self, *, shots=(), results=(), cache=(), notes=(), access=None):
        self.tables = {
            nba.RELATIONS: [ACCESS if access is None else access],
            nba.SHOTS: list(shots),
            nba.FINALS: list(results),
            nba.CACHED_FINALS: list(cache),
            nba.NOTES: list(notes),
        }
        self.queries = []
        self.closed = False

    def transaction(self):
        return nullcontext()

    def execute(self, sql, params=None):
        self.queries.append((sql, params))
        assert sql.lstrip().startswith(("SELECT", "WITH"))
        return Cursor(self.tables[sql])

    def close(self):
        self.closed = True


def shot():
    official = {
        "provider": "espn:nba",
        "id": ID,
        "home_id": "18",
        "away_id": "20",
        "home_code": "NY",
        "away_code": "PHI",
        "kickoff": utc_iso(TIP),
        "state": "scheduled",
        "schedule_observed_at": utc_iso(CUT),
        "schedule_source": SOURCE,
    }
    info = {"id": KEY, "league": "nba", "kickoff": utc_iso(TIP)}
    base = models.model_document(
        info,
        official,
        nba.NBA_VERSION,
        {
            "variant_names": list(models.nba_model.VARIANT_NAMES),
            "distributions": [[5, 12, 220, 18]] * len(models.nba_model.VARIANT_NAMES),
        },
        CUT - timedelta(minutes=4),
    )
    rating = models.model_document(
        info,
        official,
        nba.NBA_RATINGS_VERSION,
        {
            "variant_names": list(models.ratings.VARIANT_NAMES),
            "distributions": [[2, 11, 223, 19]] * len(models.ratings.VARIANT_NAMES),
            "input_cutoff": utc_iso(TIP - timedelta(days=1)),
            "input_sha256": "c" * 64,
        },
        CUT - timedelta(minutes=3),
    )
    observed = CUT - timedelta(minutes=60)
    news = {
        "fixture_key": KEY,
        "provider": "espn:nba",
        "source": SOURCE,
        "source_fixture_id": ID,
        "kickoff": utc_iso(TIP),
        "observed_at": utc_iso(observed),
        "team_ids": ["18", "20"],
        "reports": [
            ["18", "500", "out", utc_iso(observed - timedelta(hours=2))],
            ["20", "501", "day-to-day", utc_iso(observed - timedelta(hours=1))],
        ],
    }
    return {
        "fixture_key": KEY,
        "embedded_key": KEY,
        "fixture_tip": utc_iso(TIP),
        "fixture_revision": 1,
        "kickoff": TIP,
        "started_at": TIP - timedelta(minutes=29),
        "captured_at": CUT,
        "official": official,
        "baseline": base,
        "ratings": rating,
        "news": news | {"sha256": document_digest(news)},
    }


def result(row):
    return {
        "fixture_key": KEY,
        "fixture_revision": 1,
        "observed_at": TIP + timedelta(hours=3),
        "official": row["official"] | {"state": "final", "home_score": 103, "away_score": 98},
    }


def note(row):
    observed = row["news"]["observed_at"]
    box = {
        "id": "401899997",
        "home_id": "20",
        "away_id": "18",
        "home_score": 100,
        "away_score": 94,
        "kickoff": utc_iso(TIP - timedelta(days=2)),
        "observed_at": utc_iso(CUT - timedelta(minutes=21)),
        "source": ORIGIN + "401899997",
        "player_id": "500",
        "team_id": "18",
        "minutes": 35,
        "starter": True,
    }
    fact = {
        "source": SOURCE,
        "source_fixture_id": ID,
        "team_id": "18",
        "team_side": "home",
        "player_id": "500",
        "player": "A. Player",
        "availability": "out",
        "listed_status": "out",
        "report_published_at": row["news"]["reports"][0][3],
        "observed_at": observed,
        "roles": {"pointsPerGame": 24.4},
        "estimated_return_date": "2026-12-01",
        "availability_snapshot_sha256": row["news"]["sha256"],
        "last_appearance": box | {"appearance_evidence_sha256": document_digest(box)},
    }
    return {
        "fixture_key": KEY,
        "revision": "1",
        "game_tip": utc_iso(TIP),
        "eid": ID,
        "starts_at": CUT - timedelta(minutes=18),
        "accepted_at": CUT - timedelta(minutes=16),
        "market": "999",
        "token": "111",
        "review": {
            "fixture_key": KEY,
            "market_id": "999",
            "token_id": "111",
            "observed_at": utc_iso(CUT - timedelta(minutes=20)),
            "status": "supported",
            "evidence": [fact],
        },
    }


def test_registered_capture_scores_same_game_and_binds_earlier_selected_role():
    row = shot()
    peer = Peer(shots=[row], results=[result(row)], notes=[note(row)])
    report = nba.collect_nba_news_iteration(peer, as_of=AS_OF)
    assert report["status"] == "available" and not peer.closed
    cov = report["coverage"]
    assert cov["valid_occurrences"] == cov["both_teams_list_players"] == cov["verified_outcomes"] == 1
    assert cov["games_with_verified_leader_and_previous_minutes"] == 1
    ev = report["evidence"][0]
    assert ev["source_url"] == SOURCE and ev["status"] == "verified_prior_role"
    assert ev["verified_roles"][0]["previous_minutes"] == 35 and KEY not in json.dumps(report)
    model = report["model_comparison"]
    assert model["paired_games"] == 1
    assert model[nba.NBA_VERSION]["brier"] < model[nba.NBA_RATINGS_VERSION]["brier"]
    assert report["candidate_scope"] == "nba_registered_team_models_only"
    assert "ratings_do_not_use_player_news" in report["limitations"]


@pytest.mark.parametrize(
    "mutation", ["late_role", "wrong_previous_hash", "ambiguous_return", "wrong_player", "wrong_occurrence"]
)
def test_incomplete_or_late_roles_do_not_upgrade_listed_status(mutation):
    row = shot()
    n = note(row)
    fact = n["review"]["evidence"][0]
    if mutation == "late_role":
        n["accepted_at"] = CUT + timedelta(seconds=1)
    if mutation == "wrong_previous_hash":
        fact["last_appearance"]["minutes"] = 38
    if mutation == "ambiguous_return":
        fact["estimated_return_date"] = "2026-11-26"  # Eastern game date
    if mutation == "wrong_player":
        fact["player_id"] = "9998"
    if mutation == "wrong_occurrence":
        n["eid"] = "401901111"
    report = nba.collect_nba_news_iteration(Peer(shots=[row], notes=[n]), as_of=AS_OF)
    assert report["evidence"][0]["status"] == "listed_status_only"
    assert report["coverage"]["games_with_verified_leader_and_previous_minutes"] == 0


def test_signed_status_model_and_label_each_obey_their_own_cutoff():
    row = shot()
    news = row["news"]
    news["observed_at"] = utc_iso(CUT + timedelta(seconds=1))
    news["sha256"] = document_digest({k: v for k, v in news.items() if k != "sha256"})
    row["ratings"]["input_cutoff"] = utc_iso(TIP + timedelta(hours=3))
    row["ratings"]["sha256"] = document_digest({k: v for k, v in row["ratings"].items() if k != "sha256"})
    late = result(row) | {"observed_at": AS_OF + timedelta(seconds=1)}
    report = nba.collect_nba_news_iteration(Peer(shots=[row], results=[late]), as_of=AS_OF)
    assert report["evidence"][0]["listed_out_by_side"] is None
    assert report["coverage"]["ratings_forecasts"] == report["coverage"]["verified_outcomes"] == 0
    assert report["coverage"]["original_forecasts"] == 1
    assert report["model_comparison"]["paired_games"] == 0


def test_separate_clocks_and_scores_must_match_across_final_sources():
    row = shot()
    final = {
        "event_id": ID,
        "started": utc_iso(TIP),
        "home": "NY",
        "away": "PHI",
        "home_pts": 90,
        "away_pts": 98,
        "final_observed_at": utc_iso(TIP + timedelta(hours=2)),
    }
    cache = [{"eid": ID, "final": final}]
    only = nba.collect_nba_news_iteration(Peer(shots=[row], cache=cache), as_of=AS_OF)
    assert only["model_comparison"]["paired_games"] == 1
    disagree = nba.collect_nba_news_iteration(
        Peer(shots=[row], results=[result(row)], cache=cache), as_of=AS_OF
    )
    assert disagree["coverage"]["verified_outcomes"] == 0
    assert disagree["model_comparison"][nba.NBA_VERSION] is None


def test_active_binding_read_only_or_redacted_unavailable(monkeypatch):
    peer = Peer(access=ACCESS | {"notes": False})

    def open_peer(*, read_only):
        assert read_only
        return peer

    monkeypatch.setattr(nba, "connect_sports_paper_peer", open_peer)
    assert nba.collect_nba_news_iteration(as_of=AS_OF)["status"] == "no_registered_games"
    assert peer.closed

    def unavailable(*, read_only):
        raise nba.StoreError("sensitive private deployment location")

    monkeypatch.setattr(nba, "connect_sports_paper_peer", unavailable)
    out = nba.collect_nba_news_iteration(as_of=AS_OF)
    assert (
        out["status"] == "source_unavailable" and out["evidence"] == [] and "sensitive" not in json.dumps(out)
    )
    assert (
        nba.collect_nba_news_iteration(Peer(access=ACCESS | {"shots": False}), as_of=AS_OF)["status"]
        == "source_unavailable"
    )


def test_native_driver_failure_is_redacted(monkeypatch):
    psycopg = pytest.importorskip("psycopg", reason="Exercises the native PostgreSQL driver's OperationalError")

    def unavailable(*, read_only):
        assert read_only
        raise psycopg.OperationalError("sensitive private deployment location")

    monkeypatch.setattr(nba, "connect_sports_paper_peer", unavailable)
    report = nba.collect_nba_news_iteration(as_of=AS_OF)
    assert report["status"] == "source_unavailable" and report["evidence"] == []
    assert "sensitive" not in json.dumps(report)


def test_unrelated_failure_is_propagated(monkeypatch):
    def invalid(*, read_only):
        raise ValueError("invalid result")

    monkeypatch.setattr(nba, "connect_sports_paper_peer", invalid)
    with pytest.raises(ValueError, match="invalid result"):
        nba.collect_nba_news_iteration(as_of=AS_OF)


def test_queries_are_bounded_and_missing_optional_access_is_explicit():
    row = shot()
    peer = Peer(shots=[row, row], access=ACCESS | {"results": False, "cache": False, "notes": False})
    report = nba.collect_nba_news_iteration(peer, as_of=AS_OF, max_games=1)
    assert report["coverage"]["window_truncated"] and report["coverage"]["games_examined"] == 1
    assert report["coverage"]["source_access"]["notes"] is False
    assert len(peer.queries) == 2 and peer.queries[-1][1]["limit"] == 2
    with pytest.raises(ValueError):
        nba.collect_nba_news_iteration(peer, as_of=AS_OF, max_games=True)
    with pytest.raises(ValueError):
        nba.collect_nba_news_iteration(peer, as_of=AS_OF.replace(tzinfo=None))


def test_conflicting_role_documents_cannot_confirm_caller_selected_absence():
    row = shot()
    older = note(row)
    newer = note(row)
    prev = newer["review"]["evidence"][0]["last_appearance"]
    prev["minutes"] = 29
    prev["appearance_evidence_sha256"] = document_digest(
        {key: value for key, value in prev.items() if key != "appearance_evidence_sha256"}
    )
    report = nba.collect_nba_news_iteration(Peer(shots=[row], notes=[newer, older]), as_of=AS_OF)
    assert report["evidence"][0]["verified_roles"] == []
    assert report["coverage"]["signed_status_snapshots"] == 1


def test_captured_scoreboard_identity_and_embedded_game_bind_independently():
    row = shot()
    row["embedded_key"] = "other-fixture"
    report = nba.collect_nba_news_iteration(Peer(shots=[row]), as_of=AS_OF)
    assert report["status"] == "no_verified_occurrences"
    assert report["coverage"]["games_examined"] == 1
    assert report["coverage"]["valid_occurrences"] == 0
