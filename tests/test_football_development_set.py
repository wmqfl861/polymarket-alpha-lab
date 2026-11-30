from datetime import date
import gzip
from hashlib import sha256
import json

import pytest

from tools.historical_replay import football_development_set as development
from tools.historical_replay import football_development_sources as sources
from tools.historical_replay import football_holdout_ledger as ledger


def original_ledger():
    return b"".join(ledger.LEDGER.read_bytes().splitlines(keepends=True)[:2])


@pytest.mark.parametrize(("corpus_path", "coverage_path"), [
    (sources.REGISTER / "development.json.gz", sources.REGISTER / "coverage.json"),
    (ledger.DEVELOPMENT_COVERAGE.with_name("opt15-development-v2.json.gz"), ledger.DEVELOPMENT_COVERAGE),
])
def test_development_corpus_has_registered_seasons_receipts_and_complete_coverage(corpus_path, coverage_path):
    index = (sources.REGISTER / "sources.json").read_bytes()
    packed = corpus_path.read_bytes()
    data = json.loads(gzip.decompress(packed))
    coverage = json.loads(coverage_path.read_bytes())
    assert coverage["schema"] == data["schema"]
    assert sha256(packed).hexdigest() == coverage["corpus_sha256"]
    assert sha256(index).hexdigest() == data["source_manifest_sha256"] == coverage["source_manifest_sha256"]
    assert len(json.loads(index)) == 15
    assert set(data["leagues"]) == set(development.new_five.LEAGUES)
    for league, samples in data["leagues"].items():
        before, target = sources.seasons(league)
        assert samples["warmup"]["season"] == before
        assert samples["development"]["season"] == target
        games = samples["development"]["games"]
        group = coverage["leagues"][league]
        if data["schema"] == "opt15-development-v2":
            assert {r["fixture_id"] for r in group["unmatched_fixtures"]} == {
                g["fixture_id"] for g in games if g["closing_quote_status"] == "date_or_team_unmatched"
            }
        assert len(games) == sum(group["outcomes"].values()) == group["development_90min_fixtures"]
        assert len({r["fixture_id"] for r in games}) == len(games)
        assert all((g["closing_quote_status"] == "matched") == (g["bet365_decimal"] is not None) for g in games)
        assert all(min(g["bet365_decimal"]) > 1 for g in games if g["bet365_decimal"])
    assert coverage["leagues"]["nor"]["csv_quote_counts"] == {"empty_closing_quote": 242}


def test_norway_uses_same_publisher_and_exact_development_season():
    raw = (b"Country,League,Season,Date,Home,Away,HG,AG,B365CH,B365CD,B365CA\n"
           b"Norway,Eliteserien,2025,03/05/2025,A,B,2,1,2,3,4\n"
           b"Norway,Eliteserien,2024,03/05/2024,A,B,2,1,2,3,4\n")
    missing, rows = development.csv_index("nor", raw)
    key = date(2024, 5, 3), "a", "b"
    assert set(rows) == {key}
    assert development.match_price(key, rows, [2, 1], missing) == ([2, 3, 4], "matched")
    assert development.match_price(key, rows, [2, 0], missing)[1] == "score_mismatch"
    rows[key].append(rows[key][0])
    assert development.match_price(key, rows, [2, 1], missing)[1] == "ambiguous"


def test_closing_columns_empty_and_invalid_have_distinct_results():
    assert development.closing_price({}, ["B365CH"])[1] == "missing_closing_columns"
    assert development.closing_price({"B365CH": "", "B365CD": "3", "B365CA": "4"}, [])[1] == "empty_closing_quote"
    for bad in ["1", "NaN", "inf", "-2"]:
        assert development.closing_price(dict(zip(development.FIELDS, (bad, "3", "4"))), [])[1] == "invalid_closing_quote"


def test_ledger_preserves_published_bytes_and_blocks_repeat_holdout():
    data = original_ledger()
    current = ledger.LEDGER.read_bytes()
    assert ledger.validate(data, current) == len(current.splitlines())
    with pytest.raises(ValueError, match="Existing ledger"):
        ledger.validate(data, data.replace(b'"sequence":1', b'"sequence":9'))
    copied = {"sequence": 3, "event": "reserved", "candidate": json.loads(data.splitlines()[0])["candidate"],
              "at_utc": "2026-12-01T00:00:00Z"}
    with pytest.raises(ValueError, match="cannot be evaluated again"):
        ledger.validate(data, data + json.dumps(copied).encode() + b"\n")


def test_reservation_requires_passing_frozen_development_result(tmp_path):
    data = original_ledger()
    digest = "ab" * 32
    corpus = json.loads(ledger.DEVELOPMENT_COVERAGE.read_bytes())["corpus_sha256"]
    score = {"sample": "opt15-development-v2", "candidate_sha256": digest, "corpus_sha256": corpus, "all_leagues": {
        "common_fixtures": 100, "candidate_brier_gap": 0.015, "old_brier_gap": 0.04,
        "scores": {"bet365": {"brier": 0.56}, "old": {"brier": 0.60},
                   "candidate": {"brier": 0.575, "calibration_by_home_draw_away": [{"slope": 1}] * 3,
            "model_coefficient_given_bet365_by_home_draw_away": [0.2, 0.1, 0.05]}},
        "targets": dict.fromkeys(ledger.TARGETS, True)}}
    evidence = tmp_path / "score.json"
    event = {"sequence": 3, "candidate": "new", "candidate_sha256": digest, "event": "reserved",
             "at_utc": "2026-12-01T00:00:00Z"}
    def updated():
        evidence.write_text(json.dumps(score))
        event["development_report"] = {"path": evidence.name, "sha256": sha256(evidence.read_bytes()).hexdigest()}
        return data + json.dumps(event).encode() + b"\n"
    assert ledger.validate(data, updated(), tmp_path) == 3
    old = json.loads((sources.REGISTER / "coverage.json").read_bytes())
    assert not ledger.passed({**score, "sample": old["schema"], "corpus_sha256": old["corpus_sha256"]})
    score["all_leagues"]["scores"]["candidate"]["model_coefficient_given_bet365_by_home_draw_away"][-1] = -0.01
    with pytest.raises(ValueError, match="did not pass"):
        ledger.validate(data, updated(), tmp_path)
