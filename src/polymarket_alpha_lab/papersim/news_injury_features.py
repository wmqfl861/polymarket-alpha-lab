"""Build point-in-time, research-only features from registered availability facts.

This module deliberately does not estimate probabilities or fit coefficients.
The resulting player-level rows can only feed a separately registered model.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
from typing import Any, Mapping


FEATURE_VERSION = "news-injury-features-v1"
OPT14_STUDY_ID = "opt14-20261130"
OPT14_WINDOW_END = datetime(2027, 1, 4, tzinfo=timezone.utc)

STATUS_TOKENS = frozenset(
    {
        "absent",
        "out",
        "doubtful",
        "questionable",
        "probable",
        "available",
        "returning",
        "unknown",
    }
)

_SHA256 = re.compile(r"[a-f0-9]{64}")


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _digest(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _canonical_digest(document: Mapping[str, Any], excluded_key: str) -> str | None:
    payload = {key: value for key, value in document.items() if key != excluded_key}
    try:
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError):
        return None
    return sha256(encoded.encode("utf-8")).hexdigest()


def _blocked(reason: str, *, fixture_id: str | None = None) -> dict[str, Any]:
    return {
        "feature_version": FEATURE_VERSION,
        "status": "blocked",
        "research_only": True,
        "amount_cny": 0,
        "fixture_id": fixture_id,
        "features": [],
        "excluded_facts": [],
        "reason_codes": [reason],
    }


def _valid_registration(registration: Any, cutoff: datetime) -> tuple[dict | None, str | None]:
    if not isinstance(registration, dict):
        return None, "feature_registration_missing"

    registration_id = registration.get("registration_id")
    registered_at = _timestamp(registration.get("registered_at_utc"))
    source_namespaces = registration.get("allowed_source_namespaces")
    study_ids = registration.get("allowed_study_ids")
    if (
        not _identifier(registration_id)
        or registered_at is None
        or registered_at > cutoff
        or registration.get("feature_version") != FEATURE_VERSION
        or not _digest(registration.get("sha256"))
        or _canonical_digest(registration, "sha256") != registration.get("sha256")
        or not isinstance(source_namespaces, list)
        or not source_namespaces
        or any(not _identifier(item) for item in source_namespaces)
        or not isinstance(study_ids, list)
        or any(not _identifier(item) for item in study_ids)
    ):
        return None, "feature_registration_invalid_or_after_cutoff"

    if OPT14_STUDY_ID in study_ids:
        report_hash = registration.get("opt14_completion_report_sha256")
        if registered_at < OPT14_WINDOW_END or not _digest(report_hash):
            return None, "opt14_completion_not_registered"

    return registration, None


def _role_share(
    fact: Mapping[str, Any], cutoff: datetime, kickoff: datetime
) -> tuple[float | None, str | None]:
    value = fact.get("role_share")
    if value is None:
        return None, "role_history_unavailable"
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        return None, "role_share_invalid"

    observed_at = _timestamp(fact.get("role_observed_at_utc"))
    latest_game = _timestamp(fact.get("role_latest_game_kickoff_at_utc"))
    latest_game_final = _timestamp(fact.get("role_latest_game_final_received_at_utc"))
    if observed_at is None or observed_at > cutoff or not _digest(fact.get("role_source_sha256")):
        return None, "role_history_not_available_at_cutoff"
    if latest_game is None or latest_game >= kickoff:
        return None, "role_history_contains_target_or_future_game"
    if latest_game_final is None or latest_game_final > observed_at:
        return None, "role_history_not_final_by_observation_time"
    return float(value), None


def _fact_reason(
    fact: Any,
    *,
    fixture: Mapping[str, Any],
    registration: Mapping[str, Any],
    cutoff: datetime,
) -> str | None:
    if not isinstance(fact, dict):
        return "fact_invalid"

    if fact.get("source_namespace") not in registration["allowed_source_namespaces"]:
        return "source_not_registered"
    if fact.get("study_id") not in registration["allowed_study_ids"]:
        return "study_not_registered"
    if not _identifier(fact.get("fact_id")):
        return "fact_identity_or_digest_invalid"
    if (
        not _digest(fact.get("fact_sha256"))
        or _canonical_digest(fact, "fact_sha256") != fact.get("fact_sha256")
    ):
        return "fact_identity_or_digest_invalid"
    if not _digest(fact.get("source_sha256")):
        return "source_digest_invalid"

    received_at = _timestamp(fact.get("received_at_utc"))
    extracted_at = _timestamp(fact.get("extracted_at_utc"))
    if received_at is None or extracted_at is None or extracted_at < received_at:
        return "fact_time_invalid"
    if received_at > cutoff or extracted_at > cutoff:
        return "fact_after_cutoff"

    mapping_at = _timestamp(fact.get("player_mapping_observed_at_utc"))
    if mapping_at is None or mapping_at > received_at:
        return "player_identity_unresolved"

    if fact.get("fixture_id") is None:
        return "fixture_not_explicit"
    if fact.get("fixture_id") != fixture["fixture_id"]:
        return "fixture_mismatch"
    if fact.get("team_id") not in (fixture["home_team_id"], fixture["away_team_id"]):
        return "team_identity_mismatch"
    if not _identifier(fact.get("player_id")) or not _digest(fact.get("player_mapping_sha256")):
        return "player_identity_unresolved"
    status = fact.get("status")
    if not isinstance(status, str) or status not in STATUS_TOKENS:
        return "status_unrecognized"
    return None


def build_feature_snapshot(document: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a registered, as-of snapshot and return player-level model inputs.

    No probability is produced. Facts unavailable by the registered cutoff are
    excluded, while malformed or contradictory identities make the snapshot
    ineligible for a downstream model. The caller must load the registration
    from the immutable research ledger. This pure function verifies the
    registration's content digest but does not itself consult that ledger.
    """

    if not isinstance(document, Mapping):
        return _blocked("snapshot_invalid")

    fixture = document.get("fixture")
    if not isinstance(fixture, dict):
        return _blocked("fixture_missing")

    fixture_id = fixture.get("fixture_id")
    kickoff = _timestamp(fixture.get("kickoff_at_utc"))
    cutoff = _timestamp(fixture.get("cutoff_at_utc"))
    if (
        not _identifier(fixture_id)
        or fixture.get("sport") not in ("soccer", "basketball")
        or not _identifier(fixture.get("league"))
        or not _identifier(fixture.get("home_team_id"))
        or not _identifier(fixture.get("away_team_id"))
        or fixture["home_team_id"] == fixture["away_team_id"]
        or kickoff is None
        or cutoff is None
        or not cutoff < kickoff
    ):
        return _blocked(
            "fixture_or_cutoff_invalid",
            fixture_id=fixture_id if _identifier(fixture_id) else None,
        )

    registration, registration_error = _valid_registration(document.get("registration"), cutoff)
    if registration_error is not None:
        return _blocked(registration_error, fixture_id=fixture_id)

    facts = document.get("facts")
    if not isinstance(facts, list):
        return _blocked("facts_invalid", fixture_id=fixture_id)

    excluded: list[dict[str, str]] = []
    accepted_by_id: dict[str, dict[str, Any]] = {}
    conflicting_fact_ids: set[str] = set()
    for fact in facts:
        reason = _fact_reason(fact, fixture=fixture, registration=registration, cutoff=cutoff)
        fact_id = (
            fact.get("fact_id")
            if isinstance(fact, dict) and _identifier(fact.get("fact_id"))
            else "unknown"
        )
        if reason is not None:
            excluded.append({"fact_id": fact_id, "reason_code": reason})
            continue
        previous = accepted_by_id.get(fact_id)
        if previous is not None and previous != fact:
            conflicting_fact_ids.add(fact_id)
            continue
        if previous is not None:
            excluded.append({"fact_id": fact_id, "reason_code": "duplicate_fact_id"})
            continue
        accepted_by_id[fact_id] = fact

    for fact_id in sorted(conflicting_fact_ids):
        accepted_by_id.pop(fact_id, None)
        excluded = [row for row in excluded if row["fact_id"] != fact_id]
        excluded.append({"fact_id": fact_id, "reason_code": "duplicate_fact_id_conflict"})

    accepted = list(accepted_by_id.values())

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for fact in accepted:
        grouped[(fact["team_id"], fact["player_id"])].append(fact)

    features = []
    for (team_id, player_id), rows in sorted(grouped.items()):
        statuses = {row["status"] for row in rows}
        side = "home" if team_id == fixture["home_team_id"] else "away"
        fact_ids = sorted(row["fact_id"] for row in rows)
        if len(statuses) != 1:
            features.append(
                {
                    "team_side": side,
                    "player_id": player_id,
                    "status": "unknown",
                    "role_share": None,
                    "role_reason": "conflicting_statuses",
                    "fact_ids": fact_ids,
                }
            )
            continue

        role_values = []
        role_reasons = []
        for row in rows:
            share, role_reason = _role_share(row, cutoff, kickoff)
            if share is not None:
                role_values.append(share)
            elif role_reason is not None:
                role_reasons.append(role_reason)

        role_share = role_values[0] if role_values and len(set(role_values)) == 1 else None
        if role_values and role_share is None:
            role_reason = "conflicting_role_history"
        elif role_share is not None:
            role_reason = None
        elif role_reasons:
            role_reason = sorted(set(role_reasons))[0]
        else:
            role_reason = "role_history_unavailable"

        features.append(
            {
                "team_side": side,
                "player_id": player_id,
                "status": next(iter(statuses)),
                "role_share": role_share,
                "role_reason": role_reason,
                "fact_ids": fact_ids,
            }
        )

    features.sort(key=lambda row: (row["team_side"], row["player_id"]))
    return {
        "feature_version": FEATURE_VERSION,
        "registration_id": registration["registration_id"],
        "status": "ready" if not excluded else "ready_with_exclusions",
        "research_only": True,
        "amount_cny": 0,
        "sport": fixture["sport"],
        "league": fixture["league"],
        "fixture_id": fixture_id,
        "cutoff_at_utc": cutoff.isoformat().replace("+00:00", "Z"),
        "features": features,
        "excluded_facts": sorted(excluded, key=lambda row: (row["fact_id"], row["reason_code"])),
        "reason_codes": [],
    }
