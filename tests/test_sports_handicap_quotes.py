import gzip
import json
from pathlib import Path
import shutil

import pytest

from tools.analysis import sports_handicap_quotes as quotes


ARCHIVE = Path(__file__).resolve().parents[1] / "docs/paper-sim/research/handicap-markets-20261130"


def football():
    event = json.loads(gzip.decompress((ARCHIVE / "gamma-epl.json.gz").read_bytes()))
    market = next(m for m in event["markets"] if m["id"] == "7292547")
    return event, market


@pytest.mark.parametrize("changed", ["body_sha256", "receipt_sha256"])
def test_batch_reuses_verified_evidence_and_rechecks_changed_digests(monkeypatch, changed):
    entry = json.loads((ARCHIVE / "manifest.json").read_bytes())["markets"][0]
    calls = []
    original = quotes.registered

    def count(directory, reference):
        calls.append(reference["source"])
        return original(directory, reference)

    monkeypatch.setattr(quotes, "registered", count)
    read = quotes.registered_reader(ARCHIVE)
    expected = read(entry)
    assert read({**entry, "market_id": "different-market"}) is expected
    assert len(calls) == 1
    with pytest.raises(ValueError, match="digest mismatch"):
        read({**entry, changed: "0" * 64})
    assert len(calls) == 2
    assert quotes.registered_reader(ARCHIVE)(entry) == expected
    assert len(calls) == 3


def test_official_spread_exports_reproduce_all_four_asks_and_contract_specific_terms():
    report = quotes.replay(ARCHIVE)
    assert report == json.loads((ARCHIVE / "quotes.json").read_bytes())
    soccer, nba = report["markets"]
    assert soccer["minimum_winning_margin"] == 2
    assert soccer["settlement_scope"] == "90_minutes_plus_stoppage"
    assert nba["minimum_winning_margin"] == 4
    assert nba["parent_event_scope"] == "full_game_including_overtime"
    assert nba["settlement_scope"] == "overtime_unverified"
    assert [(s["handicap"], s["ask"]) for row in (soccer, nba) for s in row["sides"]] == [
        (-1.5, 0.20), (1.5, 0.81), (-3.5, 0.50), (3.5, 0.51)
    ]


def test_team_handicap_is_independent_of_outcome_order_and_numeric_field_sign():
    event, market = football()
    market["outcomes"] = json.loads(market["outcomes"])[::-1]
    market["clobTokenIds"] = json.loads(market["clobTokenIds"])[::-1]
    market["line"] = abs(market["line"])
    giver, amount, tokens, _, _ = quotes.handicap(event, market, "football")
    assert giver == "Coventry City FC" and amount == 1.5
    assert list(tokens) == ["Ipswich Town FC", "Coventry City FC"]


@pytest.mark.parametrize("alteration", ["integer", "quarter", "opposite", "threshold", "wrong_home", "period"])
def test_unsupported_lines_and_contradictory_settlement_do_not_price(alteration):
    event, market = football()
    if alteration in ("integer", "quarter"):
        market["question"] = market["question"].replace("1.5", {"integer": "1", "quarter": "1.25"}[alteration])
    elif alteration == "opposite":
        market["question"] = "Spread: Ipswich Town FC (-1.5)"
    elif alteration == "threshold":
        market["description"] = market["description"].replace("2 or more goals", "3 or more goals")
    elif alteration == "wrong_home":
        market["slug"] = market["slug"].replace("-home-", "-away-")
    else:
        market["slug"] = market["slug"].replace("-spread-", "-first-half-spread-")
    with pytest.raises(ValueError):
        quotes.handicap(event, market, "football")


@pytest.mark.parametrize("alteration", ["different_token", "different_condition", "missing_ask"])
def test_quote_requires_the_listed_token_condition_and_genuine_ask(alteration):
    raw = json.loads(gzip.decompress((ARCHIVE / "clob-books.json.gz").read_bytes()))[0]
    token, condition = raw["asset_id"], raw["market"]
    if alteration == "different_token":
        token = "1234"
    elif alteration == "different_condition":
        condition = "0x" + "0" * 64
    else:
        raw["asks"] = []
        raw["last_trade_price"] = "0.2"
    with pytest.raises(ValueError):
        quotes.quote(raw, token, condition, quotes.common.stamp("2026-11-30T06:51:17.474818Z"))


def test_changed_batch_receipt_rejected(tmp_path):
    for name in ("manifest.json", "clob-books.json.gz", "clob-books-receipt.json"):
        shutil.copyfile(ARCHIVE / name, tmp_path / name)
    with (tmp_path / "clob-books-receipt.json").open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(ValueError, match="receipt digest mismatch"):
        quotes.replay(tmp_path)


def test_old_exchange_price_remains_labelled_as_old():
    raw = json.loads(gzip.decompress((ARCHIVE / "clob-books.json.gz").read_bytes()))[0]
    result = quotes.quote(raw, raw["asset_id"], raw["market"], quotes.common.stamp("2026-11-30T07:00:00Z"))
    assert result["book_age_seconds"] > 300
    assert not result["within_five_minutes"]
