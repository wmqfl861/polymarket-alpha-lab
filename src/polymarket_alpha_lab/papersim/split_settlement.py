"""FX-74. Verify both payouts against a registered, final Gamma response."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from . import store
from .adapters import polymarket
from .d1compare import acquire, journal


def _invalid(code="papersim_split_evidence_invalid"):
    raise store.PapersimStoreError(code)


def _stamp(value):
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except (TypeError, ValueError):
        _invalid()
    if stamp.utcoffset() is None:
        _invalid()
    return stamp


def study_receipt(receipt):
    """Decode the separate HTTP receipt used by the operating football collector."""
    from hashlib import sha256
    from . import euro_soccer_store as archive

    try:
        doc = journal.decode_public_json(bytes(receipt["content"]))
        request = doc["request"]
        key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
        received = _stamp(doc["received_at"])
        if (receipt["kind"] != archive._RECEIPT or doc["namespace"] != archive._NAMESPACE
                or key != doc["request_key"] or receipt["source"] != key
                or _stamp(receipt["fetched_at"]) != received or _stamp(doc["requested_at"]) > received
                or request != {"method": "GET", "url": request["url"], "body": None}):
            _invalid("papersim_split_source_conflict")
        return doc["body_sha256"], request["url"]
    except (journal.JournalError, KeyError, TypeError):
        _invalid("papersim_split_source_conflict")


def _market(snapshot, condition, market_id, slug):
    try:
        data = journal.decode_public_json(bytes(snapshot["content"]))
    except (journal.JournalError, TypeError, KeyError):
        _invalid()
    source = snapshot.get("request_url", snapshot["source"])
    if source == f"{polymarket.GAMMA_MARKETS_BY_CONDITION_URL}?{urlencode({'condition_id': condition})}":
        rows = data
    elif (source == f"{polymarket.GAMMA_MARKETS_BY_CONDITION_URL}/{market_id}"
          or slug and source == f"{polymarket.GAMMA_MARKET_PREFIX}{slug}"):
        rows = [data]
    elif isinstance(data, dict) and source == f"{polymarket.GAMMA_EVENTS_URL}/{data.get('id')}" and data.get("id"):
        rows = data.get("markets")
    else:
        _invalid("papersim_split_source_conflict")
    if not isinstance(rows, list):
        _invalid()
    match = [row for row in rows if isinstance(row, dict)
             and (row.get("conditionId") == condition or row.get("id") == market_id)]
    if (len(match) != 1 or match[0].get("conditionId") != condition or match[0].get("id") != market_id
            or slug is not None and match[0].get("slug") != slug):
        _invalid("papersim_split_market_conflict")
    return match[0]


def verify_observation(snapshot, observation, *, entered_at=None):
    """Return the proven terminal market from the immutable bytes cited by the observation."""
    observation.validate()
    if snapshot is None:
        _invalid("papersim_split_source_conflict")
    cited = snapshot.get("receipt", snapshot)
    url = snapshot.get("request_url", snapshot["source"])
    if (observation.outcome != "SPLIT" or observation.source_snapshot_sha256 != cited["content_sha256"]
            or "receipt" not in snapshot and snapshot["kind"] not in (polymarket.SOURCE_KIND_GAMMA, acquire._BODY_KIND)
            or observation.source_ref not in (url, f"{url}#{cited['content_sha256']}")):
        _invalid("papersim_split_source_conflict")
    market = _market(snapshot, observation.condition_id, observation.market_id, observation.market_slug)
    if (market.get("closed") is not True or market.get("umaResolutionStatus") != "resolved"
            or market.get("resolved") is False or market.get("acceptingOrders") is True):
        _invalid("papersim_split_not_final")
    labels = journal._gamma_array(market.get("outcomes"))
    tokens = journal._gamma_array(market.get("clobTokenIds"))
    prices = journal._gamma_array(market.get("outcomePrices"))
    if not all(isinstance(pair, list) and len(pair) == 2 for pair in (labels, tokens, prices)):
        _invalid()
    if labels in (["Over", "Under"], ["Under", "Over"]) and market.get("sportsMarketType") == "totals":
        yes_label, no_label = "Over", "Under"
    elif labels in (["Yes", "No"], ["No", "Yes"]):
        yes_label, no_label = "Yes", "No"
    else:
        _invalid("papersim_split_market_conflict")
    by_label = dict(zip(labels, tokens, strict=True))
    if (by_label[yes_label], by_label[no_label]) != (observation.yes_token_id, observation.no_token_id):
        _invalid("papersim_split_market_conflict")
    try:
        if not all(Decimal(str(price)) == Decimal("0.50") for price in prices):
            _invalid("papersim_split_payout_conflict")
    except InvalidOperation:
        _invalid("papersim_split_payout_conflict")
    fetched = _stamp(cited["fetched_at"])
    closed = market.get("closedTime") or market.get("resolvedAt") or market.get("endDate")
    closed_at = _stamp(closed)
    if (closed_at > fetched or _stamp(observation.observed_at) != fetched
            or entered_at is not None and closed_at < _stamp(entered_at)):
        _invalid("papersim_split_time_conflict")
    return market
