import sys
from contextlib import nullcontext
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store, snapshots, store_psycopg
from polymarket_alpha_lab.papersim.basketball_scan import league_feed, prediction_report
from polymarket_alpha_lab.papersim.sports_settlement import basketball
from . import test_basketball_feed as sample


NOW = sample.TIP - timedelta(minutes=28)


def total(over):
    line = over - 0.5
    rules = (f'This market will resolve to "Over" if Pistons and Hawks combine to score {over} or more points in this game.\n'
             f'If the combined total is less than {over}, this market will resolve to "Under".\n'
             'The result will be determined based on the final score including any overtime periods.')
    return sample.RAW | {"id": str(7000 + over), "conditionId": f"0x{over:064x}", "sportsMarketType": "totals",
                         "slug": sample.FIXTURE["base_slug"] + f"-total-{over - 1}pt5", "line": line,
                         "question": f"Pistons vs. Hawks: O/U {line}", "description": rules, "outcomes": '["Over","Under"]'}


class Archive:
    def __init__(self):
        self.receipts = []
        self.raw = {}
        self.reads = []

    def seal(self, url, payload, at):
        encode = euro_soccer_store._encode
        wire = encode(payload)
        body_sha = sha256(wire).hexdigest()
        request = {"url": url, "method": "GET", "body": None}
        key = euro_soccer_store._NAMESPACE + "/requests/" + sha256(encode(request)).hexdigest()
        receipt = {"request_key": key, "namespace": euro_soccer_store._NAMESPACE, "request": request,
                   "body_sha256": body_sha, "received_at": at.isoformat(), "requested_at": at.isoformat()}
        receipt_wire = encode(receipt)
        receipt_sha = sha256(receipt_wire).hexdigest()
        self.raw.update({body_sha: wire, receipt_sha: receipt_wire})
        self.receipts.append((receipt_sha, receipt_wire, at))
        return body_sha, receipt_sha

    def transaction(self):
        return nullcontext()

    def close(self):
        pass

    def execute(self, sql, args=None):
        self.reads.append(sql)
        if args is None:
            assert sql.startswith(("SET TRANSACTION", "SET LOCAL"))
            return
        assert sql.startswith("SELECT content_sha256, content, fetched_at")
        return SimpleNamespace(fetchall=lambda: [row for row in self.receipts if args[1] <= row[2] < args[2]])


class ArchiveUnavailable(Exception):
    pass


@pytest.mark.parametrize("scenario", ["admitted", "single", "exact_id", "winner_only", "missing", "unbound", "general_list",
                                      "changed", "wrong_event", "game_id", "tip", "cancelled", "ended", "closed",
                                      "archived", "inactive", "duplicate", "conflicting_parent", "stale", "future", "damaged_body",
                                      "damaged_receipt", "latest_conflict", "same_clock", "driver_unavailable", "archive_unavailable"])
def test_discovery_reports_only_nba_total_lines_with_matching_sealed_originals(monkeypatch, tmp_path, scenario):
    market = total(220)
    slug = market["slug"]
    event = {"id": "1338695", "slug": sample.FIXTURE["base_slug"], "startTime": sample.FIXTURE["kickoff"],
             "gameId": sample.FIXTURE["game_id"], "active": True, "closed": False}
    ambiguous = total(225)
    ambiguous["description"] = "\n".join(ambiguous["description"].splitlines()[:-1])
    origin = event | {"markets": [sample.RAW, market, ambiguous]}
    direct = market | {"events": [dict(event)]}
    changes = {"wrong_event": {"id": "555"}, "game_id": {"gameId": "555"},
               "tip": {"startTime": (sample.TIP + timedelta(days=1)).isoformat()}, "inactive": {"active": False}}
    if scenario in changes:
        direct["events"][0].update(changes[scenario])
    if scenario in {"cancelled", "ended", "closed", "archived"}:
        direct["events"][0][scenario] = True
    if scenario == "changed":
        direct["conditionId"] = "0x" + "f" * 64
    if scenario == "conflicting_parent":
        direct["events"].append(event | {"id": "555"})

    data = Archive()
    when = NOW - timedelta(minutes=4)
    if scenario == "stale":
        when -= timedelta(hours=3)
    if scenario == "future":
        when += timedelta(hours=1)
    url = league_feed.GAMMA + "/markets?closed=false&limit=50&slug=" + slug
    payload = [direct, direct] if scenario == "duplicate" else [direct]
    if scenario == "single":
        url, payload = league_feed.GAMMA + "/markets/slug/" + slug, direct
    if scenario == "exact_id":
        url, payload = league_feed.GAMMA + "/markets/" + market["id"], direct
    if scenario == "general_list":
        url = league_feed.GAMMA + "/markets?active=true&tag_id=745"
    body, receipt = data.seal(url, payload, when)
    if scenario == "damaged_body":
        data.raw[body] += b"!"
    if scenario == "damaged_receipt":
        data.raw[receipt] += b"!"
    if scenario in {"latest_conflict", "same_clock"}:
        data.seal(url, [direct | {"conditionId": "0x" + "a" * 64}],
                  when + (timedelta(minutes=1) if scenario == "latest_conflict" else timedelta()))
    if scenario == "missing":
        data.receipts.clear()

    report = sample._passing_report(NOW)
    if scenario == "winner_only":
        report["nba"]["B"]["passed"] = False
    marker = tmp_path / ".local/postgres/instance.json"
    marker.parent.mkdir(parents=True)
    if scenario != "unbound":
        marker.touch()
    monkeypatch.setenv("PAL_PREDICTION_STUDY_ROOT", str(tmp_path))
    if scenario == "driver_unavailable":
        monkeypatch.setitem(sys.modules, "psycopg", None)
    else:
        monkeypatch.setattr(store_psycopg, "driver_error_type", lambda: ArchiveUnavailable)

    def connect(_):
        if scenario == "driver_unavailable":
            pytest.fail("Missing native driver must be detected before opening the archive")
        if scenario == "archive_unavailable":
            raise ArchiveUnavailable
        return data

    fixtures = [dict(sample.FIXTURE)]
    officials = {fixtures[0]["id"]: sample.OFFICIAL}
    if scenario == "driver_unavailable":
        other = sample.FIXTURE | {"id": "gamma:basketball:nba:20024158", "game_id": "20024158", "home": "Celtics",
                                  "away": "Bulls", "home_abbr": "bos", "away_abbr": "chi", "events": [],
                                  "base_slug": "nba-chi-bos-2026-11-22"}
        fixtures.append(other)
        officials[other["id"]] = sample.OFFICIAL | {"id": "401910030", "home_id": "2", "away_id": "4",
                                                   "home_code": "BOS", "away_code": "CHI"}

    def forecast(info, official, *_):
        sample_model = sample._model(NOW)
        values = {key: sample_model[key] for key in ("variant_names", "distributions", "expected_total", "expected_margin")}
        return league_feed.models.model_document(info, official, sample_model["model_version"], values, NOW - timedelta(minutes=2))

    monkeypatch.setattr(store_psycopg, "connect_managed", connect)
    monkeypatch.setattr(snapshots, "read_snapshot", lambda conn, key: {"content": conn.raw[key]})
    monkeypatch.setattr(league_feed, "_collect_events", lambda *args: ({}, {}, {}, {}))
    monkeypatch.setattr(league_feed, "_identities", lambda *args: (fixtures, 0))
    monkeypatch.setattr(league_feed, "_cache_boards", lambda *args: [])
    monkeypatch.setattr(league_feed, "_nba_games", lambda *args: [])
    monkeypatch.setattr(league_feed, "_independent", lambda info, *_: officials[info["id"]])
    monkeypatch.setattr(league_feed.models, "forecast", forecast)
    monkeypatch.setattr(basketball, "_gamma_event", lambda *args: origin)
    monkeypatch.setattr(league_feed, "_get_safe", lambda *args: pytest.fail("Unexpected live Gamma request"))

    result, stats = league_feed.discover(NOW, source_cache={"research_report": report})
    fixture = result[0]
    if scenario == "driver_unavailable":
        assert stats["modeled"] == 2
        sibling = prediction_report.basketball_predictions(result[1], as_of=NOW + timedelta(seconds=1))
        assert sibling["probabilities"] and not sibling["models"][0]["totals"]
    assert bool(data.reads) == (scenario not in {"unbound", "winner_only", "driver_unavailable", "archive_unavailable"})
    assert len(fixture["basketball_contracts"]) == 2
    projection = prediction_report.basketball_predictions(fixture, as_of=NOW + timedelta(seconds=1))
    assert projection["probabilities"]
    approved = scenario in {"admitted", "single", "exact_id"}
    assert [row["line"] for row in projection["models"][0]["totals"]] == ([219.5] if approved else [])
    if approved:
        retained = next(doc for doc in fixture["basketball_contracts"] if doc["market_kind"] == "total")
        assert retained["direct_contract_body_sha256"] == body
        assert retained["direct_contract_receipt_sha256"] == receipt
        assert retained["direct_contract_observed_at"] == basketball.utc_iso(when)
    assert ("nba:direct_market_metadata_unverified" in stats["sources"]["independent"]["errors"]) == (
        not approved and scenario != "winner_only")
