"""Offline two-league ESPN research acquisition against disposable PostgreSQL."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError

import pytest

from polymarket_alpha_lab.papersim.football_scan import (
    espn_research_evidence as evidence,
)
from polymarket_alpha_lab.papersim.football_scan import research_finals as collector
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests import test_sports_paper_runtime_adoption as postgres_fixtures

db = postgres_fixtures.db
native = postgres_fixtures.native

KICK = datetime(2026, 12, 20, 18, tzinfo=UTC)
BEFORE = KICK - timedelta(hours=4)
AFTER = KICK + timedelta(hours=2)


def fixture(index=0, league="epl"):
    home = "Tottenham Hotspur" if index == 0 else "Northern " + str(index + 5)
    return {
        "id": "fixture-" + str(index),
        "revision": 2,
        "kickoff": KICK,
        "first_seen": BEFORE - timedelta(hours=1),
        "fixture_state": "scheduled",
        "info": {
            "id": "fixture-" + str(index),
            "kickoff": evidence.iso(KICK),
            "league": league,
            "sport": "football",
            "home": home,
            "away": "Southern " + str(index + 5),
        },
    }


def seed(conn, row):
    conn.execute(
        """INSERT INTO football_notify.fixture(id,revision,kickoff,first_seen,last_seen,fixture_state,info,watch,highlight)
           VALUES(%s,%s,%s,%s,%s,%s,%s,false,false)""",
        (
            row["id"],
            row["revision"],
            row["kickoff"],
            row["first_seen"],
            row["first_seen"],
            row["fixture_state"],
            jsonb(row["info"]),
        ),
    )


def documents(fixtures, *, done):
    result = {}
    for row in fixtures:
        idx = int(row["id"].split("-")[-1])
        league = row["info"]["league"]
        code, lg_id = evidence.LEAGUES[league]
        league_info = {"slug": code, "id": lg_id, "isTournament": False}
        status = (
            {
                "period": 2,
                "type": {
                    "name": "STATUS_FULL_TIME",
                    "completed": True,
                    "state": "post",
                    "shortDetail": "FT",
                    "detail": "FT",
                },
            }
            if done
            else {"type": {"name": "STATUS_SCHEDULED", "completed": False, "state": "pre"}}
        )
        members = []
        for ix, side in enumerate(("home", "away")):
            team_id = str(80 + 2 * idx + ix)
            name = "Tottenham" if ix == 0 and idx == 0 else row["info"][side]
            team = {"id": team_id, "homeAway": side, "team": {"id": team_id, "displayName": name}}
            if done:
                team["score"] = str(2 * ix)
            members.append(team)
        official = str(300 + idx)
        comp = {
            "id": official,
            "date": evidence.iso(KICK),
            "timeValid": True,
            "status": deepcopy(status),
            "competitors": members,
        }
        event = {"id": official, "date": evidence.iso(KICK), "status": deepcopy(status), "competitions": [comp]}
        url = collector._url(row)
        result.setdefault(url, {"leagues": [league_info], "events": []})["events"].append(event)
        result[collector._url(row, official)] = {
            "header": {
                "id": official,
                "timeValid": True,
                "league": league_info,
                "competitions": [deepcopy(comp)],
            },
            "format": {"regulation": {"periods": 2, "clock": 2700, "slug": "half"}},
        }
    return result


def run(conn, at, docs, before_fetch=None, **options):
    seen = []

    def fetch(url, timeout):
        seen.append(url)
        assert 0 < timeout <= 5
        if before_fetch:
            before_fetch(url)
        return json.dumps(docs[url]).encode()

    report = collector.collect(conn, fetch=fetch, clock=lambda: at, **options)
    assert report["requests"] == len(seen)
    return report, seen


def item(conn, kind, r):
    return evidence.saved_value(conn, collector._key(kind, r))


def test_both_leagues_share_day_boards_immutable_binding_and_paired_raw_finals(db):
    connect, _ = db
    fixtures = [fixture(i, lg) for i, lg in enumerate(("epl", "epl", "lal"))]
    with connect() as conn:
        for f in fixtures:
            seed(conn, f)
        report, urls = run(conn, BEFORE, documents(fixtures, done=False))
        assert report["bound"] == 3 and len(set(urls)) == len(urls) == 5
        assert run(conn, BEFORE + timedelta(hours=1), {})[0]["state"] == "idle"
        for f in fixtures:
            b = item(conn, "binding", f)
            assert b["basis"] == "espn_research_binding" and evidence.moment(b["recorded_at"]) < KICK
            for route in ("scoreboard", "summary"):
                sha = b[route + "_sha256"]
                raw = evidence.read_wire(evidence.saved_value(conn, evidence.WIRE_PREFIX + sha))
                rsha = b[route + "_receipt_sha256"]
                receipt = json.loads(
                    evidence.read_wire(evidence.saved_value(conn, evidence.WIRE_PREFIX + rsha))
                )
                assert receipt["sha256"] == sha and receipt["bytes"] == len(raw)
                assert receipt["requested_at"] == receipt["received_at"] == evidence.iso(BEFORE)
    with connect() as conn:
        report, urls = run(conn, AFTER, documents(fixtures, done=True))
        assert report["finals"] == 3 and len(urls) == len(set(urls)) == 5
        for f in fixtures:
            final = item(conn, "verified", f)
            assert (final["home_score"], final["away_score"]) == (0, 2)
            assert final["binding_sha256"] == evidence.digest(evidence.document_bytes(item(conn, "binding", f)))
            assert (final["result_scope"], final["observed_at"]) == (
                "regulation_90_plus_stoppage",
                evidence.iso(AFTER),
            )
            assert item(conn, "status", f)["state"] == "final"
        assert run(conn, AFTER + timedelta(days=1), {})[0]["state"] == "idle"


@pytest.mark.parametrize(
    "change",
    [
        "orientation",
        "kickoff",
        "duplicate",
        "team_id",
        "shootout",
        "extra_time",
        "score",
        "wrong_league",
        "missing_side",
    ],
)
def test_final_requires_exact_source_identity_and_two_matching_regulation_results(change):
    f = fixture()
    pre = documents([f], done=False)
    final = documents([f], done=True)
    board, summary = final[collector._url(f)], final[collector._url(f, "300")]
    b = evidence.bind_event(f, pre[collector._url(f)], pre[collector._url(f, "300")]) | collector._id(f)
    comp = summary["header"]["competitions"][0]
    member = comp["competitors"][0]
    if change == "orientation":
        member["homeAway"] = "away"
    elif change == "kickoff":
        comp["date"] = evidence.iso(AFTER)
    elif change == "duplicate":
        board["events"].append(deepcopy(board["events"][0]))
    elif change == "team_id":
        member["id"] = member["team"]["id"] = "999"
    elif change == "shootout":
        member["shootoutScore"] = "0"
    elif change == "extra_time":
        comp["status"]["period"] = 4
    elif change == "score":
        member["score"] = "3"
    elif change == "wrong_league":
        summary["header"]["league"]["id"] = "740"
    else:
        comp["competitors"].pop()
    with pytest.raises((ValueError, LookupError, TypeError)):
        evidence.verify_observations(f, b, board, summary)


@pytest.mark.parametrize(
    "reason,status",
    [("http_refused", 401), ("http_refused", 403), ("http_refused", 429), ("html_response", 200)],
)
def test_refusal_commits_a_scope_pause_before_additional_work(db, reason, status):
    connect, _ = db
    fixtures = [fixture(), fixture(1, "lal")]

    def refuse(url):
        raise collector.SourceRefused(reason, status)

    with connect() as conn:
        for f in fixtures:
            seed(conn, f)
        report, seen = run(conn, BEFORE, {}, refuse)
        assert len(seen) == 1 and report["state"] == "paused"
        pause = report["pause"]
        assert pause["reason"] == reason and pause["http_status"] == status
    with connect() as conn:
        later, seen = run(conn, AFTER, {})
        assert seen == [] and later["pause"] == pause


def test_old_manual_result_and_already_started_unbound_fixture_never_request_data(db):
    connect, _ = db
    f, old = fixture(), fixture(1)
    with connect() as conn:
        for row in (f, old):
            seed(conn, row)
        evidence.save_once(conn, collector.LEGACY_FINAL + old["id"] + "/2", {"manual": True})
        result, seen = run(conn, AFTER, {})
        assert result["outcomes"] == {"no_binding": 1} and not seen
        assert item(conn, "verified", f) is None and item(conn, "status", f)["reason"] == "no_pregame_binding"
        assert item(conn, "status", old) is None
        assert run(conn, AFTER + timedelta(hours=2), {})[0]["state"] == "idle"


def test_revision_changed_during_read_cannot_publish_old_binding(db):
    connect, _ = db
    f = fixture()

    def mutate(url):
        if "/summary?" in url:
            with connect() as other:
                other.execute("UPDATE football_notify.fixture SET revision=3 WHERE id=%s", (f["id"],))

    with connect() as conn:
        seed(conn, f)
        report, _ = run(conn, BEFORE, documents([f], done=False), mutate)
        assert report["outcomes"] == {"conflict": 1}
        assert item(conn, "binding", f) is None
        assert run(conn, BEFORE, documents([f], done=False))[0]["bound"] == 1


def test_corrupt_one_row_and_malformed_retry_timestamp_leave_others_operational(db):
    connect, _ = db
    bad, f = fixture(), fixture(1)
    bad["info"].pop("home")
    with connect() as conn:
        for row in (bad, f):
            seed(conn, row)
        evidence.save_once(conn, collector._key("status", f), {"next_attempt_at": "invalid timestamp"})
        report, _ = run(conn, BEFORE, documents([f], done=False))
        assert report["outcomes"] == {"conflict": 1, "bound": 1}
        assert item(conn, "status", bad)["reason"] == "fixture_identity_invalid"
        assert item(conn, "binding", f) and item(conn, "binding", bad) is None


def test_source_error_backoff_request_budget_and_advisory_lock(db):
    connect, _ = db
    fixtures = [fixture(), fixture(1), fixture(2)]
    docs = documents(fixtures, done=False)

    def unavailable(url):
        raise TimeoutError("synthetic")

    with connect() as conn:
        for f in fixtures:
            seed(conn, f)
        with connect() as peer:
            peer.execute("SELECT pg_advisory_lock(hashtext(%s))", (collector.PREFIX,))
            assert run(conn, BEFORE, {})[0]["state"] == "busy"
        result, seen = run(conn, BEFORE, {}, unavailable)
        assert result["outcomes"] == {"source_failure": 3} and len(seen) == 1
        assert run(conn, BEFORE + timedelta(minutes=5), {})[1] == []
        partial, seen = run(conn, BEFORE + timedelta(hours=1), docs, max_requests=2)
        assert partial["bound"] == 1 and partial["outcomes"]["deferred"] == 1 and len(seen) == 2
        assert run(conn, BEFORE + timedelta(hours=1), docs)[0]["bound"] == 2


@pytest.mark.parametrize(
    "code,media,body,reason",
    [
        (401, "application/json", b"{}", "http_refused"),
        (403, "application/json", b"{}", "http_refused"),
        (429, "application/json", b"{}", "http_refused"),
        (200, "text/html", b"{}", "html_response"),
        (200, "application/json", b"  <!doctype html>blocked", "html_response"),
        (500, "text/html", b"blocked", "html_response"),
    ],
)
def test_public_transport_reports_refusal_without_retry(monkeypatch, code, media, body, reason):
    url = collector._url(fixture())
    headers = Message()
    headers["Content-Type"] = media

    class Reply(BytesIO):
        status = code

        def geturl(self):
            return url

    reply = Reply(body)
    reply.headers = headers

    class Opener:
        calls = 0

        def open(self, request, timeout):
            self.calls += 1
            assert request.full_url == url and request.get_method() == "GET"
            assert request.get_header("User-agent") == "paper-research-public-reader/1.0"
            if code != 200:
                raise HTTPError(url, code, "synthetic", headers, BytesIO(body))
            return reply

    opener = Opener()
    monkeypatch.setattr(collector, "build_opener", lambda *args: opener)
    with pytest.raises(collector.SourceRefused) as error:
        collector.fetch_public(url, 2)
    assert opener.calls == 1 and (error.value.reason, error.value.status) == (reason, code)


def test_late_summary_cannot_create_pregame_binding_and_history_preserves_live_status(db):
    connect, _ = db
    f = fixture()
    packets = documents([f], done=False)
    with connect() as conn:
        seed(conn, f)
        clock = [BEFORE]

        def late_summary(url, timeout):
            if "/summary?" in url:
                clock[0] = KICK
            return json.dumps(packets[url]).encode()

        report = collector.collect(conn, clock=lambda: clock[0], fetch=late_summary)
        assert report["outcomes"] == {"no_binding": 1} and item(conn, "binding", f) is None

    other = fixture(1, "lal")
    with connect() as conn:
        seed(conn, other)
        assert run(conn, BEFORE, documents([other], done=False))[0]["bound"] == 1
        live = documents([other], done=True)
        event = live[collector._url(other)]["events"][0]
        status = {"type": {"name": "STATUS_SECOND_HALF", "state": "in", "completed": False}}
        event["status"] = event["competitions"][0]["status"] = status
        assert run(conn, AFTER, live)[0]["outcomes"] == {"in_progress": 1}
        unconfirmed = item(conn, "status", other)
        assert "scoreboard_receipt_sha256" in unconfirmed and "home_score" not in unconfirmed
        assert run(conn, AFTER + timedelta(hours=1), documents([other], done=True))[0]["finals"] == 1
        history = conn.execute(
            "SELECT payload FROM football_notify.source_cache WHERE cache_key LIKE %s",
            (collector._key("status-history", other) + "/%",),
        ).fetchall()
        assert {r["payload"]["state"] for r in history} == {"scheduled", "in_progress", "final"}


def test_public_transport_rejects_other_endpoints_and_classifies_bad_framing(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected public request")

    monkeypatch.setattr(collector, "build_opener", forbidden)
    with pytest.raises(ValueError, match="unregistered_espn_research_request"):
        collector.fetch_public(evidence.ESPN + "all/teams/19/schedule", 1)
    url = collector._url(fixture())

    class Broken(BytesIO):
        status = 200

        def geturl(self):
            return url

    raw = Broken(b"{}")
    raw.headers = Message()
    raw.headers["Content-Type"] = "application/json"
    raw.headers["Content-Length"] = "123"

    class Opener:
        def open(self, *args, **kwargs):
            return raw

    monkeypatch.setattr(collector, "build_opener", lambda *args: Opener())
    with pytest.raises(collector.BadSource, match="public_response_incomplete"):
        collector.fetch_public(url, 1)
