from copy import deepcopy
from hashlib import sha256
import json

from polymarket_alpha_lab.papersim import news_injury_features as features


SHA = "a" * 64


def _seal(item, field):
    payload = {key: value for key, value in item.items() if key != field}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    item[field] = sha256(encoded.encode("utf-8")).hexdigest()


def _seal_document(document):
    for fact in document["facts"]:
        _seal(fact, "fact_sha256")
    _seal(document["registration"], "sha256")
    return document


def snapshot():
    document = {
        "fixture": {
            "sport": "soccer",
            "league": "scop",
            "fixture_id": "fixture-1",
            "home_team_id": "club-home",
            "away_team_id": "club-away",
            "kickoff_at_utc": "2026-12-10T12:00:00Z",
            "cutoff_at_utc": "2026-12-10T11:00:00Z",
        },
        "registration": {
            "registration_id": "injury-shadow-test-v1",
            "feature_version": features.FEATURE_VERSION,
            "registered_at_utc": "2026-12-01T00:00:00Z",
            "sha256": SHA,
            "allowed_source_namespaces": ["club_subscription"],
            "allowed_study_ids": ["synthetic-test"],
        },
        "facts": [
            {
                "fact_id": "article-1-fact-1",
                "fact_sha256": "b" * 64,
                "source_namespace": "club_subscription",
                "study_id": "synthetic-test",
                "source_sha256": "c" * 64,
                "fixture_id": "fixture-1",
                "team_id": "club-home",
                "player_id": "player-1",
                "player_mapping_sha256": "d" * 64,
                "player_mapping_observed_at_utc": "2026-12-10T09:00:00Z",
                "status": "absent",
                "received_at_utc": "2026-12-10T10:00:00Z",
                "extracted_at_utc": "2026-12-10T10:05:00Z",
                "role_share": 0.35,
                "role_observed_at_utc": "2026-12-09T12:00:00Z",
                "role_latest_game_kickoff_at_utc": "2026-12-07T16:00:00Z",
                "role_latest_game_final_received_at_utc": "2026-12-07T18:10:00Z",
                "role_source_sha256": "e" * 64,
            }
        ],
    }
    return _seal_document(document)


def test_registered_as_of_fact_produces_only_research_features():
    result = features.build_feature_snapshot(snapshot())

    assert result["status"] == "ready"
    assert result["research_only"] is True
    assert result["amount_cny"] == 0
    assert result["features"] == [
        {
            "team_side": "home",
            "player_id": "player-1",
            "status": "absent",
            "role_share": 0.35,
            "role_reason": None,
            "fact_ids": ["article-1-fact-1"],
        }
    ]
    assert "probability" not in result
    assert "probability_adjustment" not in result


def test_missing_or_unmatched_registration_blocks_feature_creation():
    document = snapshot()
    del document["registration"]

    result = features.build_feature_snapshot(document)

    assert result["status"] == "blocked"
    assert result["reason_codes"] == ["feature_registration_missing"]
    assert result["features"] == []

    document = snapshot()
    document["registration"]["feature_version"] = "other-feature-version"
    _seal_document(document)
    result = features.build_feature_snapshot(document)
    assert result["status"] == "blocked"
    assert result["reason_codes"] == ["feature_registration_invalid_or_after_cutoff"]


def test_changed_registration_or_fact_payload_fails_its_content_digest():
    document = snapshot()
    document["registration"]["allowed_source_namespaces"] = ["another_source"]

    result = features.build_feature_snapshot(document)

    assert result["status"] == "blocked"
    assert result["reason_codes"] == ["feature_registration_invalid_or_after_cutoff"]

    document = snapshot()
    document["facts"][0]["status"] = "doubtful"
    result = features.build_feature_snapshot(document)
    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "fact_identity_or_digest_invalid"


def test_fact_extracted_after_cutoff_is_excluded():
    document = snapshot()
    document["facts"][0]["extracted_at_utc"] = "2026-12-10T11:00:01Z"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["status"] == "ready_with_exclusions"
    assert result["features"] == []
    assert result["excluded_facts"] == [
        {"fact_id": "article-1-fact-1", "reason_code": "fact_after_cutoff"}
    ]


def test_unbound_or_wrong_fixture_fact_cannot_be_assigned_to_match():
    document = snapshot()
    document["facts"][0]["fixture_id"] = None
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "fixture_not_explicit"

    document = snapshot()
    document["facts"][0]["fixture_id"] = "fixture-2"
    _seal_document(document)
    result = features.build_feature_snapshot(document)
    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "fixture_mismatch"


def test_ambiguous_player_identity_is_excluded():
    document = snapshot()
    document["facts"][0]["player_mapping_sha256"] = None
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "player_identity_unresolved"


def test_player_mapping_must_be_known_when_the_fact_was_received():
    document = snapshot()
    document["facts"][0]["player_mapping_observed_at_utc"] = "2026-12-10T10:00:01Z"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "player_identity_unresolved"


def test_conflicting_statuses_for_one_player_are_unknown():
    document = snapshot()
    second = deepcopy(document["facts"][0])
    second["fact_id"] = "article-2-fact-1"
    second["fact_sha256"] = "f" * 64
    second["status"] = "doubtful"
    document["facts"].append(second)
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == [
        {
            "team_side": "home",
            "player_id": "player-1",
            "status": "unknown",
            "role_share": None,
            "role_reason": "conflicting_statuses",
            "fact_ids": ["article-1-fact-1", "article-2-fact-1"],
        }
    ]


def test_conflicting_payloads_with_same_fact_id_are_both_excluded():
    document = snapshot()
    conflicting = deepcopy(document["facts"][0])
    conflicting["status"] = "doubtful"
    document["facts"].append(conflicting)
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == []
    assert result["excluded_facts"] == [
        {"fact_id": "article-1-fact-1", "reason_code": "duplicate_fact_id_conflict"}
    ]


def test_role_history_available_by_cutoff_can_follow_article_receipt():
    document = snapshot()
    document["facts"][0]["role_observed_at_utc"] = "2026-12-10T10:00:01Z"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"][0]["status"] == "absent"
    assert result["features"][0]["role_share"] == 0.35
    assert result["features"][0]["role_reason"] is None


def test_role_history_after_cutoff_or_from_target_game_is_not_used():
    document = snapshot()
    document["facts"][0]["role_observed_at_utc"] = "2026-12-10T11:00:01Z"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"][0]["role_share"] is None
    assert result["features"][0]["role_reason"] == "role_history_not_available_at_cutoff"

    document = snapshot()
    document["facts"][0]["role_latest_game_kickoff_at_utc"] = "2026-12-10T12:00:00Z"
    _seal_document(document)
    result = features.build_feature_snapshot(document)
    assert result["features"][0]["role_share"] is None
    assert result["features"][0]["role_reason"] == "role_history_contains_target_or_future_game"

    document = snapshot()
    document["facts"][0]["role_latest_game_final_received_at_utc"] = "2026-12-09T12:00:01Z"
    document["facts"][0]["role_observed_at_utc"] = "2026-12-09T12:00:00Z"
    _seal_document(document)
    result = features.build_feature_snapshot(document)
    assert result["features"][0]["role_share"] is None
    assert result["features"][0]["role_reason"] == "role_history_not_final_by_observation_time"


def test_opt14_facts_require_completed_window_report_and_later_registration():
    document = snapshot()
    document["fixture"]["kickoff_at_utc"] = "2027-01-05T12:00:00Z"
    document["fixture"]["cutoff_at_utc"] = "2027-01-05T11:00:00Z"
    document["registration"]["allowed_study_ids"] = [features.OPT14_STUDY_ID]
    document["registration"]["registered_at_utc"] = "2027-01-04T01:00:00Z"
    document["facts"][0]["study_id"] = features.OPT14_STUDY_ID
    document["facts"][0]["received_at_utc"] = "2026-12-20T10:00:00Z"
    document["facts"][0]["extracted_at_utc"] = "2026-12-20T10:05:00Z"
    document["facts"][0]["player_mapping_observed_at_utc"] = "2026-12-20T09:00:00Z"
    document["facts"][0]["role_observed_at_utc"] = "2026-12-19T12:00:00Z"
    document["facts"][0]["role_latest_game_kickoff_at_utc"] = "2026-12-18T19:00:00Z"
    document["facts"][0]["role_latest_game_final_received_at_utc"] = "2026-12-18T22:00:00Z"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["status"] == "blocked"
    assert result["reason_codes"] == ["opt14_completion_not_registered"]

    document["registration"]["opt14_completion_report_sha256"] = "9" * 64
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["status"] == "ready"
    assert result["features"][0]["status"] == "absent"


def test_unregistered_source_is_recorded_as_an_exclusion():
    document = snapshot()
    document["facts"][0]["source_namespace"] = "unregistered_source"
    _seal_document(document)

    result = features.build_feature_snapshot(document)

    assert result["features"] == []
    assert result["excluded_facts"][0]["reason_code"] == "source_not_registered"
