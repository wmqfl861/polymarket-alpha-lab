"""Registered football study routines from football_forward."""

from __future__ import annotations
from . import store


def ensure_schema(connection):
    store.require_relations(
        connection,
        tables=(
            "football_forward_contract", "football_forward_observation",
            "football_forward_recommendation", "football_forward_chat_watch",
            "football_forward_close", "football_forward_result", "football_forward_work",
        ),
        indexes=(
            "football_forward_contract_kickoff", "football_forward_recommendation_kickoff",
        ),
    )
