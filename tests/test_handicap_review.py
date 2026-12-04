from datetime import timedelta
import gzip
import hashlib
import json
import shutil

import pytest

from polymarket_alpha_lab.papersim import fees
from polymarket_alpha_lab.papersim.basketball_scan.models import model_document
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from tests.test_handicap_probabilities import ARCHIVE, fixture_market
from tools.analysis.handicap_review import preview
from tools.analysis.sports_handicap_quotes import DEPTH_METHOD


def soccer_snapshot():
    fixture, _, _ = fixture_market("football")
    at = "2026-11-30T06:50:20Z"
    fixture["model"]["observed_at"] = at
    signed = {"fixture": fixture, "observed_at": at}
    return {**signed, "sha256": common.document_digest(signed)}


def test_archived_book_with_no_contemporary_forecast_has_no_scenarios():
    report = preview(ARCHIVE)
    soccer, nba = report["markets"]
    assert soccer["blockers"] == ["no_pregame_fixture_snapshot_at_quote"]
    assert nba["blockers"] == ["overtime_unverified", "no_pregame_fixture_snapshot_at_quote"]
    assert report["one_share_scenarios"] == report["formal_entries"] == 0


def test_unverified_overtime_records_a_conditional_forecast_with_no_entry():
    fixture, _, _ = fixture_market("basketball")
    at = common.stamp("2026-11-30T06:50:20Z")
    original = fixture["model"]
    values = {key: original[key] for key in ("variant_names", "distributions")}
    fixture["model"] = model_document(fixture, fixture["basketball_official"], original["model_version"], values, at)
    signed = {"fixture": fixture, "observed_at": at.isoformat()}
    result = preview(ARCHIVE, [{**signed, "sha256": common.document_digest(signed)}])
    row = result["markets"][1]
    forecast = row["conditional_forecast"]
    assert forecast["assumed_score_scope"] == "full_game_including_overtime"
    assert {s["team"] for s in forecast["sides"].values()} == {fixture["home"], fixture["away"]}
    assert "forecast" not in row and "overtime_unverified" in row["blockers"]
    assert all(s["hypothetical_fill"] is None for s in row["sides"])
    assert result["one_share_scenarios"] == result["formal_entries"] == 0


def test_one_share_football_scenario_binds_fee_side_terms_and_positive_displayed_ask():
    snapshot = soccer_snapshot()
    result = preview(ARCHIVE, [snapshot])
    row = result["markets"][0]
    home, away = row["sides"]
    fill = home["hypothetical_fill"]
    assert not row["blockers"] and not home["price_checks_failed"]
    assert fill["fixture_snapshot_sha256"] == snapshot["sha256"]
    assert fill["batch_sha256"] == result["batch_sha256"]
    assert fill["handicap"] == -1.5 and fill["side"] == "home" and fill["quantity_shares"] == 1
    assert fill["entry_price"] == 0.20 and fill["fee_per_share"] == fees.fee_per_share(0.2, 0.05)
    assert away["hypothetical_fill"] is None and away["price_checks_failed"]
    assert home["news_check"] == "not_assessed" and not row["formal_entry"]
    assert result["one_share_scenarios"] == 1 and result["amount_cny"] == 0


@pytest.mark.parametrize("problem", ["tampered", "late_fixture", "late_model", "conflicting"])
def test_revision_cannot_introduce_later_or_mismatched_evidence(problem):
    snapshot = soccer_snapshot()
    snapshots = [snapshot]
    if problem == "conflicting":
        snapshots.append(soccer_snapshot())
        snapshots[-1]["fixture"]["revision"] = 3
    if problem == "late_fixture":
        snapshot["observed_at"] = "2026-11-30T06:52:00Z"
    if problem == "late_model":
        snapshot["fixture"]["model"]["observed_at"] = "2026-11-30T06:50:21Z"
    if problem == "tampered":
        snapshot["fixture"]["home"] = "Wrong team"
    else:
        row = snapshots[-1]
        row["sha256"] = common.document_digest({key: row[key] for key in ("fixture", "observed_at")})
    if problem in {"tampered", "conflicting"}:
        with pytest.raises(ValueError):
            preview(ARCHIVE, snapshots)
    else:
        result = preview(ARCHIVE, snapshots)
        assert result["one_share_scenarios"] == 0
        assert result["markets"][0]["blockers"] == [
            "model_unavailable_at_fixture_snapshot" if problem == "late_model" else "no_pregame_fixture_snapshot_at_quote"]


@pytest.mark.parametrize("problem", ["stale_other_token", "less_than_one_share", "split_best_ask", "missing_other_token",
                                     "invalid_other_book", "invalid_peer_market_book"])
def test_one_share_requires_a_fresh_pair_and_executable_size(tmp_path, problem):
    for path in ARCHIVE.iterdir():
        if path.is_file():
            shutil.copyfile(path, tmp_path / path.name)
    books_path = tmp_path / "clob-books.json.gz"
    receipt_path = tmp_path / "clob-books-receipt.json"
    manifest_path = tmp_path / "manifest.json"
    books = json.loads(gzip.decompress(books_path.read_bytes()))
    by_token = {book["asset_id"]: book for book in books}
    football, basketball = preview(ARCHIVE)["markets"]
    home, away = football["sides"]
    manifest = json.loads(manifest_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    if problem == "stale_other_token":
        cutoff = common.stamp(receipt["received_at"])
        by_token[away["token_id"]]["timestamp"] = str(int((cutoff - timedelta(seconds=301)).timestamp() * 1000))
    elif problem == "missing_other_token":
        books.remove(by_token[away["token_id"]])
    elif problem == "invalid_other_book":
        by_token[away["token_id"]]["bids"] = "invalid"
    elif problem == "invalid_peer_market_book":
        by_token[basketball["sides"][0]["token_id"]]["asks"] = "invalid"
    elif problem == "split_best_ask":
        asks = by_token[home["token_id"]]["asks"]
        best = min(asks, key=lambda level: float(level["price"]))
        best["size"] = "0.4"
        asks.append(dict(best, size="0.8"))
    else:
        for level in by_token[home["token_id"]]["asks"]:
            level["size"] = "0.1"
    body = json.dumps(books).encode()
    books_path.write_bytes(gzip.compress(body))
    receipt["body_sha256"] = manifest["books"]["body_sha256"] = hashlib.sha256(body).hexdigest()
    receipt_path.write_text(json.dumps(receipt))
    manifest["books"]["receipt_sha256"] = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    result = preview(tmp_path, [soccer_snapshot()])
    row = result["markets"][0]
    assert row["forecast"]["sides"]["home"]["model_median"] > .5
    if problem == "split_best_ask":
        assert row["sides"][0]["ask_size"] == 0.4 and result["one_share_scenarios"] == 0
        manifest["ask_depth_method"] = DEPTH_METHOD
        manifest_path.write_text(json.dumps(manifest))
        revalued = preview(tmp_path, [soccer_snapshot()])
        home_side = revalued["markets"][0]["sides"][0]
        assert home_side["ask_size"] == 1.2 and home_side["hypothetical_fill"]["quantity_shares"] == 1
        assert revalued["one_share_scenarios"] == 1
        manifest["ask_depth_method"] = "unregistered"
        manifest_path.write_text(json.dumps(manifest))
        with pytest.raises(ValueError, match="Unknown registered ask depth"):
            preview(tmp_path, [soccer_snapshot()])
        return
    if problem == "invalid_peer_market_book":
        assert result["one_share_scenarios"] == 1
        assert "unavailable_two_sided_book" in result["markets"][1]["blockers"]
        return
    assert result["one_share_scenarios"] == 0
    if problem == "stale_other_token":
        assert row["blockers"] == ["stale_two_sided_book"]
    elif problem in {"missing_other_token", "invalid_other_book"}:
        assert row["blockers"] == ["unavailable_two_sided_book"]
    else:
        assert row["sides"][0]["price_checks_failed"] == ["less_than_one_share_at_best_ask"]
