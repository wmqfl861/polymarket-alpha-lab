from contextlib import nullcontext
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import football_daily as daily
from polymarket_alpha_lab.papersim import euro_soccer_store as archive, fixture_predictions
from polymarket_alpha_lab.papersim.football_scan import prediction_report


OBSERVED = datetime(2026, 12, 5, 10, tzinfo=UTC)
KICKOFF = OBSERVED + timedelta(hours=2)


def receipt(at):
    return {"http_status": 200, "http_requested_at": (at - timedelta(seconds=2)).isoformat(),
            "http_received_at": at.isoformat(), "center_published_at": at.isoformat(),
            "manifest_sha256": "1" * 64, "sha256": "2" * 64, "http_receipt_sha256": "3" * 64,
            "batch_id": 42, "bytes": 4000, "dataset": "football-calendar", "version": "v1", "path": "calendar.json"}


def entry(key, basis="unavailable"):
    forecast = {"basis": basis, "probabilities": {}, "reason_code": "team_model_missing"}
    if basis == "market_reference":
        forecast = {"basis": basis, "probabilities": {"home": 0.46}, "team_model_reason": "team_model_missing"}
    elif basis == "archived_team_model":
        forecast = {"basis": basis, "probabilities": {"home": 0.49}, "models": [{"basis": basis}]}
    record = {"fixture_id": key, "revision": 1, "league": "epl", "sport": "football", "home": "West Ham",
              "away": "Chelsea", "kickoff": KICKOFF.isoformat(), "forecast": forecast,
              "decision": {"status": "insufficient_data", "reason": "independent_fixture_missing",
                           "stage": "fixture_identity", "coverage": "partial_evidence"}}
    return {**record, "sha256": fixture_predictions._digest(record)}


def document(fixture):
    selected = {name: fixture[name] for name in ("fixture_id", "revision", "league", "home", "away", "kickoff")}
    selected.update(evaluated_at=OBSERVED.isoformat(), sources={
        "openfootball": {"state": "unchecked", "reasons": ["source_time_zone_unverified"]},
        "openligadb": {"state": "fresh", "freshness": "fresh", "reasons": [], "reschedule": "unchanged",
                       "unplayed": True, "identity": "same_home_away", "clock": "exact", "kickoff_utc": fixture["kickoff"],
                       "receipt": receipt(OBSERVED), "previous_receipt": receipt(OBSERVED-timedelta(hours=1))}})
    return {**selected, "sha256": fixture_predictions._digest(selected)}


class ReadSession:
    info = SimpleNamespace(transaction_status=SimpleNamespace(name="IDLE"))

    def __init__(self, entries, payloads):
        self.entries, self.payloads = entries, payloads
        self.batches = self.season_reads = 0

    def transaction(self):
        return nullcontext()

    def execute(self, sql, args=None):
        if sql.startswith("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"):
            return None
        assert sql.strip().startswith("SELECT ")
        if "unnest(" in sql:
            self.batches += 1
            assert "football_notify.source_cache" in sql and "fixture/" in sql and "f.revision=wanted.revision" in sql
            rows = []
            for key, revision in zip(args["ids"], args["revisions"], strict=True):
                e = self.entries[key]
                assert revision == e["revision"]
                rows.append({"id": key, "revision": revision, "kickoff": KICKOFF, "payload": self.payloads.get(key),
                             "info": {k: e[k] for k in ("league", "home", "away", "kickoff")}})
            return rows
        if "'feed/1'" in sql:
            self.season_reads += 1
            return SimpleNamespace(fetchone=lambda: {"seasons": {"epl:2026": {}}})
        assert "source_cache WHERE cache_key = %s" in sql
        payload = None
        if args[0].endswith("/" + archive._CALENDAR_PAUSE):
            payload = {"category": "http_refused", "http_status": 401, "failed_utc": (OBSERVED-timedelta(days=1)).isoformat()}
        return SimpleNamespace(fetchone=lambda: {"payload": payload} if payload else None)


def display(monkeypatch, records, payloads, now):
    baseline = {"as_of": now.isoformat(), "fixtures": deepcopy(records), "stats": {"fixtures": len(records)}}
    original = deepcopy(baseline)
    connection = ReadSession({e["fixture_id"]: e for e in records}, payloads)
    monkeypatch.setattr(fixture_predictions, "report", lambda *_args, **_kw: baseline)
    monkeypatch.setattr(daily.store, "db_now", lambda _: now)
    output = daily.read_predictions(connection)
    assert baseline == original and output["stats"] == original["stats"]
    for source, row in zip(original["fixtures"], output["fixtures"], strict=True):
        assert {k: v for k, v in row.items() if k != "approved_calendar"} == source
    return output, connection


def test_independent_calendar_current_while_primary_paused_and_team_inputs_missing(monkeypatch):
    market, historical = entry("market", "market_reference"), entry("historical", "archived_team_model")
    def reason(info, *, as_of, seasons):
        assert info["home"] == market["home"] and as_of == OBSERVED and "epl:2026" in seasons
        return {"reason_code": "archive_intervening_fixture", "reason": "intervening team result or xG unverified"}
    monkeypatch.setattr(prediction_report, "archived_football_prediction", reason)
    docs = {e["fixture_id"]: document(e) for e in (market, historical)}
    output, db = display(monkeypatch, [market, historical], docs, OBSERVED)
    extra = [e["approved_calendar"] for e in output["fixtures"]]
    assert db.batches == db.season_reads == 1
    assert all(supplement["assessment"] == "verified_calendar_model_inputs_missing" for supplement in extra)
    assert extra[0]["state"] == "fresh" and extra[0]["primary"]["status"] == "paused" and extra[0]["primary"]["http_status"] == 401
    assert extra[0]["model_inputs"] == {"state": "current_team_model_unavailable", "basis": "market_reference",
                                        "reason": "team_model_missing", "archive_reason_code": "archive_intervening_fixture",
                                        "archive_reason": "intervening team result or xG unverified"}
    assert extra[1]["model_inputs"]["state"] == "archived_team_model" and extra[1]["snapshot_sha256"] == docs['historical']['sha256']


def test_verified_domestic_model_counts_as_current_and_never_gets_the_missing_model_warning(monkeypatch):
    game = entry("verified")
    game["forecast"] = {"basis": "verified_domestic_team_model", "probabilities": {"home": .51, "away": .49},
                        "model_version": "verified-domestic-xg", "lineage": {"sha256": "a" * 64}}
    game["sha256"] = fixture_predictions._digest({k: v for k, v in game.items() if k != "sha256"})
    output, db = display(monkeypatch, [game], {"verified": document(game)}, OBSERVED)
    extra = output["fixtures"][0]["approved_calendar"]
    assert db.batches == 1 and not db.season_reads
    assert extra["state"] == "fresh" and extra["primary"]["status"] == "paused"
    assert extra["model_inputs"] == {"state": "current_team_model", "basis": "verified_domestic_team_model"}
    assert "assessment" not in extra


def test_epl_score_only_report_explicitly_keeps_zero_amount_and_missing_current_model(monkeypatch):
    game = entry("score-only")
    score = {"status": "score_only_research", "amount_cny": 0, "eligible_for_recommendation": False,
             "sha256": "b" * 64, "probabilities": {"home": .45, "draw": .30, "away": .25}}
    game["forecast"] = {"basis": "epl_score_research", "probabilities": score["probabilities"],
                        "model_version": "epl-opponent-adjusted-scores-v1", "report_only": True,
                        "team_model_reason": "current_xg_inputs_missing", "score_reference": score}
    game["sha256"] = fixture_predictions._digest({k: v for k, v in game.items() if k != "sha256"})
    output, _ = display(monkeypatch, [game], {"score-only": document(game)}, OBSERVED)
    row = output["fixtures"][0]
    extra = row["approved_calendar"]
    assert row["forecast"]["score_reference"]["amount_cny"] == 0
    assert row["forecast"]["score_reference"]["eligible_for_recommendation"] is False
    assert extra["model_inputs"] == {"state": "score_only_research", "basis": "epl_score_research",
                                     "amount_cny": 0, "current_team_model": "unavailable", "report_only": True}
    assert extra["assessment"] == "verified_calendar_model_inputs_missing"


def test_verified_domestic_model_uses_the_field_pinned_calendar_reader(monkeypatch, tmp_path):
    daily._approved_calendar_module.cache_clear()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    try:
        fallback = daily._approved_calendar_module()
        assert fallback is not None
        raw = Path(fallback.__file__).read_bytes()
        from hashlib import sha256
        fingerprint = sha256(raw).hexdigest()
        field = tmp_path / ".local/share/polymarket-alpha-lab/calendar-evidence" / fingerprint / "calendar_snapshot.py"
        field.parent.mkdir(parents=True)
        field.write_bytes(raw)
        daily._approved_calendar_module.cache_clear()
        assert Path(daily._approved_calendar_module().__file__) == field

        game = entry("field-verified")
        game["forecast"] = {"basis": "verified_domestic_team_model", "probabilities": {"home": .51, "away": .49},
                            "model_version": "verified-domestic-xg", "lineage": {"sha256": "a" * 64}}
        game["sha256"] = fixture_predictions._digest({k: v for k, v in game.items() if k != "sha256"})
        report, _ = display(monkeypatch, [game], {"field-verified": document(game)}, OBSERVED)
        extra = report["fixtures"][0]["approved_calendar"]
        assert extra["model_inputs"] == {"state": "current_team_model", "basis": "verified_domestic_team_model"}
        assert "assessment" not in extra
        assert Path(daily._approved_calendar_module().__file__) == field
    finally:
        daily._approved_calendar_module.cache_clear()


def test_report_reads_bundesliga_only_with_the_registered_competition_and_valid_original_http_clocks(monkeypatch):
    game = dict(entry("german"), league="bun")
    doc = document(game)
    module = daily._approved_calendar_module()
    doc["source_policy"] = module.SOURCE_POLICY
    source = doc["sources"]["openligadb"]
    for key in ("receipt", "previous_receipt"):
        item = source[key]
        item.update(dataset=module.OPENLIGADB_ELEVEN_PIN[0], path=f"versions/{item['sha256']}/getmatchdata/bl1/2026/13.json",
                    source_competition={"league": "bun", "league_id": 4937, "shortcut": "bl1", "season": 2026},
                    source_url="https://api.openligadb.de/getmatchdata/bl1/2026/13")
    for at, state in ((OBSERVED, "fresh"), (OBSERVED+timedelta(minutes=26), "historical")):
        doc["sha256"] = fixture_predictions._digest({k: v for k, v in doc.items() if k != "sha256"})
        report, _ = display(monkeypatch, [game], {"german": doc}, at)
        assert report["fixtures"][0]["approved_calendar"]["state"] == state
    source["previous_receipt"]["source_url"] = "https://api.openligadb.de/getmatchdata/pl/2026"
    doc["sha256"] = fixture_predictions._digest({k: v for k, v in doc.items() if k != "sha256"})
    report, _ = display(monkeypatch, [game], {"german": doc}, OBSERVED)
    checked = report["fixtures"][0]["approved_calendar"]["sources"]["openligadb"]
    assert checked["state"] == "unchecked" and checked["reasons"] == ["source_competition_unverified"]


def test_five_league_readout_preserves_its_own_calendar_and_model_even_if_the_operational_source_is_paused(monkeypatch):
    english = entry("english")
    independent = {"status": "active"}
    portuguese = dict(entry("portuguese"), league="por",
                      european_research={"calendar_source": independent, "status": "research_only"},
                      forecast={"basis": "archived_european_research_baseline", "probabilities": {"home": .40}})
    doc = document(portuguese)
    module = daily._approved_calendar_module()
    doc.update(source_policy=module.SOURCE_POLICY, sources={}, reason=module.NO_SOURCE)
    doc["sha256"] = fixture_predictions._digest({k: v for k, v in doc.items() if k != "sha256"})
    report, db = display(monkeypatch, [english, portuguese], {"portuguese": doc}, OBSERVED)
    original, research = [entry["approved_calendar"] for entry in report["fixtures"]]
    assert db.batches == 1 and not db.season_reads
    assert original["primary"]["status"] == "paused" and original["reason"] == "snapshot_not_received"
    assert research["primary"] == independent and research["state"] == "unchecked" and research["reason"] == module.NO_SOURCE
    assert research["snapshot_sha256"] == doc["sha256"] and research["model_inputs"]["state"] == "archived_research_model"
    assert research["model_inputs"]["report_only"] is True
    uncovered = dict(entry("missing"), league="nor")
    report, _ = display(monkeypatch, [uncovered], {}, OBSERVED)
    missing = report["fixtures"][0]["approved_calendar"]
    assert missing["primary"] == {"status": "unavailable", "reason": "european_calendar_status_unavailable"}
    assert missing["reason"] == module.NO_SOURCE and missing["snapshot_state"] == "not_received"


@pytest.mark.parametrize("seconds,state", [(1500, "fresh"), (1501, "historical")])
def test_freshness_expires_at_original_http_receipt_despite_newer_local_publication(monkeypatch, seconds, state):
    game = entry("match")
    now = OBSERVED + timedelta(seconds=seconds)
    data = document(game)
    data["evaluated_at"] = now.isoformat()
    r = data["sources"]["openligadb"]["receipt"]
    r.update(publisher_received_at=now.isoformat(), center_published_at=now.isoformat())
    data["sha256"] = fixture_predictions._digest({k: v for k, v in data.items() if k != "sha256"})
    output, db = display(monkeypatch, [game], {"match": data}, now)
    extra = output["fixtures"][0]["approved_calendar"]
    assert db.batches == 1 and not db.season_reads and extra["state"] == state
    assert extra["sources"]["openligadb"]["age_seconds"] == seconds
    if state == "historical":
        assert extra["sources"]["openligadb"]["reasons"] == ["expired_source_http_receipt"]


@pytest.mark.parametrize("issue", ["hash", "revision", "home", "away", "kickoff", "future_evaluation", "missing"])
def test_wrong_or_missing_fixture_receipt_keeps_the_original_and_other_matches(monkeypatch, issue):
    a, b = entry("first"), entry("second")
    bad = document(a)
    if issue in {"revision", "home", "away", "kickoff", "future_evaluation"}:
        field, value = {"revision": ("revision", 2), "home": ("home", "Other"), "away": ("away", "Other"),
                        "kickoff": ("kickoff", (KICKOFF+timedelta(minutes=1)).isoformat()),
                        "future_evaluation": ("evaluated_at", (OBSERVED+timedelta(seconds=1)).isoformat())}[issue]
        bad[field] = value
        bad["sha256"] = fixture_predictions._digest({k: v for k, v in bad.items() if k != "sha256"})
    elif issue == "hash":
        bad["sha256"] = "f" * 64
    docs = {"second": document(b)}
    if issue != "missing":
        docs["first"] = bad
    output, _ = display(monkeypatch, [a,b], docs, OBSERVED)
    first, second = (r["approved_calendar"] for r in output["fixtures"])
    assert first["state"] == "unchecked" and second["state"] == "fresh"
    assert first["reason"] == ("snapshot_not_received" if issue == "missing" else "snapshot_unverified")


def test_native_round_receipt_verifies_prior_observation_only(monkeypatch):
    game = entry("game")
    data = document(game)
    source = data["sources"]["openligadb"]
    source["previous_receipt"].update(http_status=None, http_evidence_batch_id=57,
        http_evidence_dataset="peer-football-source-receipts-s2", http_evidence_version="source-778449c9b1e1b7159e00",
        http_evidence_manifest_sha256="bc77ac2b9f08229691e2ad535a2f3558ef6be03a22564054ca527e34354cc1c6",
        http_receipt_sha256="cb0ec29a402159f247d9af9b89dee0e1c564761b3df8bece26588e53cbc7c911",
        http_event_receipt_id="pm861-openligadb-native-v1:" + "b" * 64)
    def state():
        data["sha256"] = fixture_predictions._digest({k: v for k, v in data.items() if k != "sha256"})
        output, _ = display(monkeypatch, [game], {"game": data}, OBSERVED)
        return output["fixtures"][0]["approved_calendar"]["sources"]["openligadb"]["state"]
    assert state() == "fresh"
    source["previous_receipt"]["http_event_receipt_id"] = "b" * 64
    assert state() == "unchecked"
    source["previous_receipt"]["http_event_receipt_id"] = "pm861-openligadb-native-v1:" + "a" * 64
    source["receipt"]["http_status"] = None
    assert state() == "unchecked"


def test_unverified_local_reader_preserves_the_complete_original_report(monkeypatch):
    game = entry("game")
    monkeypatch.setattr(daily, "_approved_calendar_module", lambda: None)
    output, db = display(monkeypatch, [game], {}, OBSERVED)
    assert not db.batches and output["approved_calendar_status"]["reason"] == "calendar_reader_unverified"


def test_content_addressed_field_reader_takes_precedence_and_fails_closed_on_wrong_bytes(monkeypatch, tmp_path):
    daily._approved_calendar_module.cache_clear()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    try:
        source = Path(daily._approved_calendar_module().__file__)
        from hashlib import sha256
        wire = source.read_bytes()
        target = tmp_path / ".local/share/polymarket-alpha-lab/calendar-evidence" / sha256(wire).hexdigest() / source.name
        target.parent.mkdir(parents=True)
        target.write_bytes(wire)
        daily._approved_calendar_module.cache_clear()
        assert Path(daily._approved_calendar_module().__file__) == target
        target.write_bytes(b"raise AssertionError('changed bytes executed')")
        daily._approved_calendar_module.cache_clear()
        assert daily._approved_calendar_module() is None
    finally:
        daily._approved_calendar_module.cache_clear()
