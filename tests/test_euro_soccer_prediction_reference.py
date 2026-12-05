"""Verify sealed research observations independently of live source availability and sibling fixtures."""

from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_prediction_reference as ref
from tests.test_papersim_euro_soccer_markets import KICKOFF, NOW, PublicData
from tests.test_papersim_euro_soccer_sources import calendar, row


archive, markets, sources, study = ref.archive, ref.markets, ref.sources, ref.study
SEASON = "2026/2027"
SEEN = NOW - timedelta(hours=2)
AS_OF = NOW + timedelta(seconds=3)
P = dict(home_win=.39, draw=.25, away_win=.36, over_2_5=.51, under_2_5=.49)


class SnapshotRows:
    def __init__(self, rows=()):
        self.rows = rows

    def fetchone(self):
        return next(iter(self.rows), None)

    def fetchall(self):
        return self.rows


class FixtureArchive:
    """Return original bytes and receipt columns for the reader's fixed, read-only snapshot queries."""

    def __init__(self):
        self.bodies = {}
        self.receipts = []
        self.docs = {}

    def receipt(self, url, body, raw, at):
        request = archive._request(url, body)
        key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
        digest = sha256(raw).hexdigest()
        self.bodies[digest] = raw
        wire = archive._encode(dict(namespace=archive._NAMESPACE, request_key=key, request=request,
                                    body_sha256=digest, requested_at=at.isoformat(), received_at=at.isoformat()))
        self.receipts.append((key, wire, sha256(wire).hexdigest(), at))

    def execute(self, query, params=()):
        if query.startswith("SET TRANSACTION"):
            assert "READ ONLY" in query
            return SnapshotRows()
        assert query.startswith("SELECT")
        if query.startswith("SELECT content FROM"):
            return SnapshotRows([(self.bodies[params[0]],)] if params[0] in self.bodies else [])
        if query.startswith("SELECT source,content,content_sha256,fetched_at"):
            return SnapshotRows([v for v in self.docs.values() if v[0].startswith(params[1])
                                 and params[2] <= v[3] <= params[3]])
        if query.startswith("SELECT source,content,content_sha256 FROM"):
            return SnapshotRows([r[:3] for r in self.receipts if r[3] == params[1] and r[0].startswith(params[2])])
        if params[0] == archive._DOCUMENT:
            doc = self.docs.get(params[1])
            return SnapshotRows([doc[1:3]] if doc and doc[3] <= params[2] else [])
        rows = [r for r in self.receipts if r[0] == params[1] and r[3] <= params[2]]
        if "ORDER BY" in query:
            return SnapshotRows([r[1:] for r in sorted(rows, key=lambda x: (x[3], x[2]), reverse=True)])
        return SnapshotRows([r[1:3] for r in rows if r[3] == params[2]])

    def seal(self, key, doc, *, digest=None, at=AS_OF):
        wire = archive.document_bytes(key, doc)
        src = archive._document_source(key)
        self.docs[src] = src, wire, digest or sha256(wire).hexdigest(), at

    def transaction(self):
        return nullcontext()

    def close(self):
        pass


@pytest.fixture
def sample(monkeypatch):
    database = FixtureArchive()
    monkeypatch.setattr(ref, "connect_managed", lambda _: database)
    originals = [row(100, kickoff=KICKOFF, finished=False), row(200, home=30, away=40, kickoff=KICKOFF, finished=False)]
    originals[0]["home"]["name"], originals[0]["away"]["name"] = "Benfica", "Porto"
    raw = calendar("por", SEASON, originals)
    database.receipt(sources.calendar_url("por", SEASON), None, raw, SEEN)
    games = sources.parse_calendar("por", SEASON, raw, observed_at=SEEN)
    public = PublicData()
    def capture(url, body):
        response = public.fetch(url, body)
        data = json.dumps(response.payload, sort_keys=True).encode()
        database.receipt(url, body, data, response.received_at)
        return response
    listings, gaps = markets.discover_markets("por", NOW, KICKOFF + timedelta(days=1), capture)
    assert not gaps
    docs, rows = [], []
    for game in games:
        key, identity = study._key(game) + "preview", study._identity(game)
        market = markets.observe_markets("por", game.home_name, game.away_name, KICKOFF, listings, capture,
                                         fixture_id=game.fixture_id)
        forecast = dict(version=ref.MODEL_VERSION, research_only=True, amount_cny=0, fixture_id=game.fixture_id,
                        league=game.league, baseline=P.copy(), as_of=NOW.isoformat(), reasons=[],
                        status="team_news_scenario", context=dict(home_win=.99))
        doc = dict(kind="observation", fixture=identity, slot="preview", model_version=ref.MODEL_VERSION,
                   observation_id=key, observed_at=(NOW + timedelta(seconds=1)).isoformat(),
                   calendar_sha256=game.source_sha256, calendar_receipts=[
                       dict(season=SEASON, sha256=game.source_sha256, received_at=SEEN.isoformat())],
                   forecast=forecast, markets=market, research_only=True, amount_cny=0, **identity)
        database.seal(key, doc)
        docs.append(doc)
        rows.append(dict(id=game.fixture_id, kickoff=KICKOFF, info={"league": "por", "home": game.home_name,
                                                                   "away": game.away_name}))
    return database, docs, rows, originals


def report(rows, clock=AS_OF):
    return ref.read_references(rows, clock, KICKOFF + timedelta(hours=2))


def test_archived_probability_exact_window_same_batch_and_originals_per_family(sample):
    db, docs, rows, _ = sample
    output = report(rows[:1])
    assert len(json.dumps(output)) > 0
    bound, independent = output["by_fixture"]["100"], output["archive_only"][0]
    assert bound["research_fixture_id"] == "100" and independent["research_fixture_id"] == "200"
    assert independent["market_fixture_bound"] is False
    assert output["leagues"]["por"]["market_fixture_bindings"] == 1
    assert output["leagues"]["por"]["observed_fixtures"] == 2
    assert set(output["leagues"]) == set(sources.LEAGUES)
    assert bound["reference_forecast"]["probabilities"] == dict(home=.39, draw=.25, away=.36, over_2_5=.51, under_2_5=.49)
    assert bound["reference_forecast"]["report_only"] and not bound["formal_recommendation"]
    assert bound["research_observation"]["amount_cny"] == 0
    book = bound["research_observation"]["market"]
    assert book["coverage"] == "complete" and set(book["families"].values()) == {"observed"}
    assert book["book_sha256"] in db.bodies and book["receipt_sha256"] in [r[2] for r in db.receipts]
    assert not bound["reference_forecast"]["expired"]
    expires = KICKOFF - timedelta(minutes=30)
    assert bound["reference_forecast"]["valid_until"] == expires.isoformat()
    assert report(rows, expires)["by_fixture"]["100"]["reference_forecast"]["expired"]
    assert not report(rows, NOW)["by_fixture"]["100"]["reference_forecast"]["probabilities"]


@pytest.mark.parametrize("redaction", ["digest", "forecast_none", "calendar_receipt_none", "wrong_calendar_digest",
                                       "baseline_list", "future_model_clock", "wrong_identity", "false_slot"])
def test_invalid_document_is_local_to_the_fixture(sample, redaction):
    db, (bad, _), rows, _ = sample
    if redaction == "forecast_none":
        bad["forecast"] = None
    if redaction == "calendar_receipt_none":
        bad["calendar_receipts"] = [None]
    if redaction == "wrong_calendar_digest":
        bad["calendar_sha256"] = "a" * 64
    if redaction == "baseline_list":
        bad["forecast"]["baseline"] = [.80]
    if redaction == "future_model_clock":
        bad["forecast"]["as_of"] = (KICKOFF + timedelta(days=1)).isoformat()
    if redaction == "wrong_identity":
        bad["fixture"]["away_id"] = "10"
    if redaction == "false_slot":
        bad["slot"] = "closing"
    db.seal(bad["observation_id"], bad, digest="f"*64 if redaction == "digest" else None)
    output = report(rows)
    assert output["by_fixture"]["100"]["status"] == "european_forecast_receipt_unverified"
    assert output["by_fixture"]["200"]["reference_forecast"]["probabilities"]["home"] == P["home_win"]
    assert output["leagues"]["por"]["observed_fixtures"] == 1


@pytest.mark.parametrize("redaction", ["family_hash", "token_swap", "malformed_family", "contract_condition",
                                       "gamma_raw", "gamma_receipt", "tampered_quote", "book_raw"])
def test_family_cannot_claim_coverage_of_unverified_tokens_or_raw_bytes(sample, redaction):
    db, (doc, _), rows, _ = sample
    market = doc["markets"]
    family = market["families"]["total_2_5"]
    contract = family["contracts"]["total_2_5"]
    if redaction == "family_hash":
        family["book_snapshot_sha256"] = "b" * 64
    if redaction == "token_swap":
        quotes = contract["tokens"]
        quotes["under"], quotes["over"] = quotes["over"], quotes["under"]
    if redaction == "malformed_family":
        market["families"]["total_2_5"] = None
    if redaction == "contract_condition":
        contract["condition_id"] = "0x" + "0"*64
    if redaction == "gamma_raw":
        db.bodies[contract["gamma_snapshot_sha256"]] = b"[]"
    if redaction == "gamma_receipt":
        db.receipts = [r for r in db.receipts if json.loads(r[1])["body_sha256"] != contract["gamma_snapshot_sha256"]]
    if redaction == "tampered_quote":
        contract["tokens"]["over"]["ask"] = .01
    if redaction == "book_raw":
        db.bodies[market["book_snapshot_sha256"]] = b"[]"
    db.seal(doc["observation_id"], doc)
    output = report(rows)
    assert output["by_fixture"]["200"]["reference_forecast"]["probabilities"]
    first = output["by_fixture"]["100"]
    assert first["reference_forecast"]["probabilities"]["home"] == P["home_win"]
    result = first["research_observation"]["market"]
    if redaction == "book_raw":
        assert result == {"status": "market_batch_original_unverified"}
    else:
        assert result["coverage"] == "partial"
        assert result["families"] == dict(match_winner="observed", total_2_5="family_unverified")


def test_swapped_teams_and_duplicate_market_aliases_cannot_claim_a_sealed_prediction(sample):
    _, _, rows, _ = sample
    second_alias = deepcopy(rows[0]) | {"id": "duplicate"}
    swapped = deepcopy(rows[1]) | {"id": "swapped", "info": {"league": "por", "home": "Team 40", "away": "Team 30"}}
    output = report([rows[0], second_alias, swapped])
    assert output["by_fixture"]["swapped"]["status"] == "independent_fixture_missing"
    for ident in ("100", "duplicate"):
        assert output["by_fixture"][ident]["status"] == "independent_fixture_ambiguous"
        assert output["by_fixture"][ident]["candidate_research_fixture_ids"] == ["100"]
        assert not output["by_fixture"][ident]["reference_forecast"]["probabilities"]
    assert sum(output["by_fixture"][k]["count_as_distinct_fixture"] for k in ("100", "duplicate")) == 1
    assert output["leagues"]["por"]["market_fixture_rows"] == 3
    assert output["leagues"]["por"]["ambiguous_market_rows"] == 2
    assert output["leagues"]["por"]["calendar_fixtures"] == 2
    assert output["leagues"]["por"]["market_fixture_bindings"] == 0
    assert [r["research_fixture_id"] for r in output["archive_only"]] == ["200"]
    assert not any(r["formal_recommendation"] for r in output["archive_only"])


@pytest.mark.parametrize("change", ["postponed", "kickoff", "venue"])
def test_changed_latest_calendar_cannot_attach_the_old_fixture_or_prior_prices(sample, change):
    db, _, rows, games = sample
    if change == "postponed":
        games[0]["status"]["postponed"] = True
    if change == "kickoff":
        games[0]["status"]["utcTime"] = (KICKOFF + timedelta(minutes=20)).isoformat()
    if change == "venue":
        games[0]["home"], games[0]["away"] = games[0]["away"], games[0]["home"]
    db.receipt(sources.calendar_url("por", SEASON), None, calendar("por", SEASON, games), AS_OF)
    output = report(rows)
    assert output["by_fixture"]["100"]["status"] == "independent_fixture_missing"
    assert not output["by_fixture"]["100"]["reference_forecast"]["probabilities"]
    assert output["by_fixture"]["200"]["reference_forecast"]["probabilities"]
    assert all(not r["reference_forecast"]["probabilities"] for r in output["archive_only"])


def test_pause_visible_and_failed_managed_connection_isolated_to_registered_rows(sample, monkeypatch):
    db, _, rows, _ = sample
    pause = dict(failed_utc=NOW.isoformat(), category="http_refused", http_status=401)
    db.seal(archive._CALENDAR_PAUSE, pause)
    assert report(rows)["by_fixture"]["200"]["calendar_source"]["http_status"] == 401
    monkeypatch.setattr(ref, "connect_managed", lambda _: (_ for _ in ()).throw(OSError("offline")))
    other = {"id": "basketball", "info": {"league": "nba", "sport": "basketball"}, "kickoff": KICKOFF}
    output = report(rows + [other])
    assert set(output["by_fixture"]) == {"100", "200"}
    assert {r["status"] for r in output["by_fixture"].values()} == {"european_research_archive_unavailable"}
    assert {s["calendar_source"]["status"] for s in output["leagues"].values()} == {"unavailable"}
