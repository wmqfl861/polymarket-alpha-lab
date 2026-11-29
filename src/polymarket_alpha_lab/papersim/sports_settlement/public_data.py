"""Registered market evidence normalization."""
from __future__ import annotations
import json
from ..basketball_study.public_data import (
    _SLUG,
    _TEAM_TITLE,
    _clock,
    _gamma_state,
    _public,
    clean_label,
    document_digest,
    number,
    numeric_id,
    public_budget,
    record,
    rows,
    stamp,
    utc_iso,
)
from ..football_admission.inputs import BOOK_AGE
from collections import defaultdict
from dataclasses import dataclass
from polymarket_alpha_lab.papersim import fees
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


def _tags(value):
    if isinstance(value, str):
        return set(value.split(","))
    return {str(item.get("id")) for item in rows(value)}


def _gamma_teams(event):
    paired = defaultdict(list)
    for team in rows(event.get("teams")):
        if team.get("ordering") in ("home", "away"):
            paired[team["ordering"]].append(team)
    if len(paired["home"]) == len(paired["away"]) == 1:
        return paired["home"][0], paired["away"][0]
    title = clean_label(event.get("title"), 200).split(" - ", 1)[0]
    labels = _TEAM_TITLE.split(title, maxsplit=1)
    return tuple({"name": item} for item in labels) if len(labels) == 2 else ({}, {})


@dataclass(frozen=True)
class _BooksRequest:
    tokens: tuple[str, ...]

    def open(self, url, *, timeout_seconds):
        body = json.dumps([{"token_id": token} for token in self.tokens], separators=(",", ":")).encode()
        headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Content-Type": "application/json",
                   "User-Agent": "polymarket-alpha-lab/0.1"}
        request = Request(url, method="POST", data=body, headers=headers)
        return build_opener(ProxyHandler({}), pm._NoRedirect()).open(request, timeout=timeout_seconds)


def _book_batch(tokens, clock, deadline):
    try:
        data, fetched = _public(pm.CLOB_BASE_URL + "/books", public_budget(deadline), clock, _BooksRequest(tuple(tokens)))
    except Exception:
        return {}
    requested = set(tokens)
    received, duplicate = {}, set()
    for item in rows(data):
        token = item.get("asset_id")
        if isinstance(token, str) and token in requested:
            if token in received:
                duplicate.add(token)
            else:
                received[token] = item, fetched
    return {key: value for key, value in received.items() if key not in duplicate}


def _book_single(token, clock, deadline):
    try:
        path = "?" + urlencode({"token_id": token})
        data, fetched = _public(pm.CLOB_BOOK_URL + path, public_budget(deadline), clock)
        return token, (data, fetched)
    except Exception:
        return token, (None, None)


def _fee_rate(market):
    schedule = record(market.get("feeSchedule"))
    paid_rate = number(schedule.get("rate"))
    if market.get("feesEnabled") is not True or schedule.get("takerOnly") is not True or number(schedule.get("exponent")) != 1 or paid_rate is None:
        return None
    try:
        return fees.resolve_taker_fee_rate("sports", market_rate=paid_rate)
    except ValueError:
        return None


def _roi_rank(probability, price, fee_rate, conservative_probability):
    from ..sports_paper_portfolio import value_metrics

    value = value_metrics(probability, price, fee_rate, worst_probability=conservative_probability)
    return -value.conservative_roi, -value.expected_roi


def _paper_signal_rank(signal):
    value = _roi_rank(signal["model_probability"], signal["price"], signal["fee_rate"],
                      signal["conservative_probability"])
    return (*value, str(signal["market_id"]), signal["model_version"], signal["outcome"])
