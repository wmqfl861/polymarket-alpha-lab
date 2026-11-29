"""Registered basketball scan routines from football_feed."""
from __future__ import annotations
from ..basketball_study.public_data import (
    _clock,
    clean_label,
    document_digest,
    numeric_id,
    record,
    rows,
    stamp,
    utc_iso,
)
from ..football_admission.inputs import team_key
from ..football_scan.public_data import _tags


def same_team(left, right):
    left_key, right_key = team_key(left), team_key(right)
    return bool(left_key and right_key and left_key == right_key)


def _same_gamma_team(left, right):
    left_id, right_id = numeric_id(left.get("id")), numeric_id(right.get("id"))
    if left_id and right_id:
        return left_id == right_id
    return left.get("name") == right.get("name") or same_team(left.get("name"), right.get("name"))
