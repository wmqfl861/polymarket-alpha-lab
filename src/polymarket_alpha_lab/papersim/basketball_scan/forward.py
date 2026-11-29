"""Registered basketball scan routines from basketball_forward."""
from __future__ import annotations
from .. import sports_paper_portfolio_store as store
from ..sports_settlement.forward import _managed_promotion, _passed_scopes


def active_scopes(connection, *, now=None):
    """Return the exact BBL and EuroCup CNY paper scopes earned in the native managed ledger."""
    current = store.timestamp(now) if now is not None else store.db_now(connection)
    decisions, _ = _managed_promotion(connection, current)
    return _passed_scopes(decisions)
