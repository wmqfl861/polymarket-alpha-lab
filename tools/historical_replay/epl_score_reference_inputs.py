"""Verify the central publications and assemble the eligible EPL score histories."""

from collections import Counter
from datetime import datetime
import json

from polymarket_alpha_lab.papersim.epl_score_reference import digest, utc
from tools.historical_replay import approved_calendar_evidence, epl_score_reference_dec05 as original
from tools.historical_replay import epl_scores


def _additional_calendars(reader, catalog, fixtures, cutoff, inventory):
    query = [{"registered_fixture": f["id"], "league": "epl", "home": f["home"], "away": f["away"],
              "kickoff_beijing": f["kickoff"]} for f in fixtures]
    observed = approved_calendar_evidence.calendar_evidence(query, cutoff.isoformat(), reader=reader)
    additional = {"openligadb": [], "openfootball": []}
    for provider, parts in additional.items():
        seen = set()
        for receipt in observed["sources"][provider + ":epl"]:
            pin = (receipt["dataset"], receipt["version"], receipt["manifest_sha256"])
            if pin in (original.OPENLIGADB, original.OPENFOOTBALL) or receipt.get("http_status") != 200:
                continue
            if not receipt.get("http_received_at") or not receipt.get("http_evidence_center_published_at"):
                raise ValueError("incomplete_successor_calendar_clock")
            received, published = utc(receipt["http_received_at"]), utc(receipt["http_evidence_center_published_at"])
            if not received <= published <= cutoff:
                raise ValueError("successor_calendar_after_cutoff")
            key = pin, receipt["path"]
            if key in seen:
                continue
            seen.add(key)
            (member, body), = original.publication(reader, catalog, pin, inventory,
                                                    lambda e: e["path"] == receipt["path"], cutoff=cutoff)
            if member["sha256"] != receipt["sha256"] or member["bytes"] != receipt["bytes"]:
                raise ValueError("successor_calendar_source_changed")
            inventory[-1]["publication_proof"] = {k: receipt[k] for k in (
                "http_received_at", "http_receipt_sha256", "http_evidence_manifest_sha256", "http_evidence_center_published_at")}
            parts.append(({**member, "publisher_received_at": received.isoformat()}, body))
    return additional


def _additional_scores(reader, catalog, cutoff, fixtures, pairs, inventory):
    for listing in catalog:
        pin = (listing["dataset_id"], listing["version"], listing["manifest_sha256"])
        if pin[0] not in {original.SCORE_BATCH[0], original.CORRECTIONS[0]} or pin in (original.SCORE_BATCH, original.CORRECTIONS):
            continue
        entries = original.publication(reader, catalog, pin, inventory,
                                       lambda e: e["path"].startswith("football/en/"), cutoff=cutoff)
        for entry, raw in entries:
            if entry["path"] != original.SCORE_PATH:
                raise ValueError("unverified_epl_score_correction")
            document = json.loads(raw)
            if (document["league"], document["season"]) != ("en", original.SEASON):
                raise ValueError("wrong_epl_score_delta")
            for game in document["rows"]:
                attribution = document["attribution"][game["source_receipt"]]
                received = utc(attribution["publisher_received_at"])
                if ((game["league"], game["season"], game["stage"]) != ("en", original.SEASON, "regular")
                        or received > utc(listing["published_at"])):
                    raise ValueError("unverified_epl_score_delta")
                original.add_dated_score(fixtures, pairs, original.pair(game["home"], game["away"]), game["date"],
                                         (game["h90"], game["a90"]), entry["sha256"],
                                         last_training=cutoff - epl_scores.RESULT_LAG, received=received)


def load(reader, targets, cutoff):
    catalog = reader.request("list", as_of=cutoff.isoformat())["entries"]
    inventory = []
    history = original.past_seasons(reader, catalog, inventory, cutoff=cutoff)
    extra = _additional_calendars(reader, catalog, targets, cutoff, inventory)
    pairs, fixtures, attribution, corrections = original.current_season(
        reader, catalog, inventory, cutoff=cutoff, extra_liga=extra["openligadb"], extra_openfootball=extra["openfootball"])
    _additional_scores(reader, catalog, cutoff, fixtures, pairs, inventory)

    unresolved, current = [], []
    for item in fixtures.values():
        if item["kickoff"] > cutoff - epl_scores.RESULT_LAG:
            continue
        home, away = item["clubs"]
        if len(item["scores"]) != 1 or item["issues"]:
            reasons = sorted(item["issues"]) or (["conflicting_scores"] if item["scores"] else ["final_score_missing"])
            unresolved.append({"id": item["id"], "home": home, "away": away, "reasons": reasons,
                               "scores": sorted(map(list, item["scores"])), "members": sorted(item["evidence"])})
            continue
        result, = item["scores"]
        row = {"season": "2627", "kickoff": item["kickoff"].isoformat(), "home": home, "away": away, "score": list(result)}
        history.append(row)
        current.append({**row, "id": item["id"], "members": sorted(item["evidence"])})
    history.sort(key=lambda g: (g["kickoff"], g["home"], g["away"]))
    proof = {"training_sha256": digest(history), "training_by_season": dict(Counter(g["season"] for g in history)),
             "last_training_kickoff": history[-1]["kickoff"], "publications": inventory,
             "score_attribution": attribution, "registered_corrections": corrections,
             "current_season_scores": sorted(current, key=lambda g: g["id"]),
             "unresolved": sorted(unresolved, key=lambda g: g["id"])}
    if any(datetime.fromisoformat(row["kickoff"]) > cutoff - epl_scores.RESULT_LAG for row in history):
        raise ValueError("training_fixture_inside_48_hours")
    return pairs, fixtures, history, proof
