"""Point-in-time reads of the independently registered EPL score research."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import math


REGISTRATION = "e8f2091aec80c1a60bfc7576bc89940749b2da49"
REGISTERED_AT = datetime(2026, 12, 6, 0, 40, 25, tzinfo=UTC)
MODEL = "epl-opponent-adjusted-scores-v1"
LEAD = timedelta(hours=1)
PREFIX = "research/epl-score-reference/v1/"


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("EPL research requires an absolute clock")
    return value.astimezone(UTC)


def identity(fixture):
    if not isinstance(fixture, dict):
        return None
    info = fixture.get("info", fixture)
    if not isinstance(info, dict) or info.get("league") != "epl" or info.get("sport", "football") != "football":
        return None
    if any(row[key] != "scheduled" for row in (fixture, info) for key in ("state", "fixture_state") if key in row):
        return None
    ident = fixture.get("id", fixture.get("fixture_id"))
    rev, home, away = fixture.get("revision"), info.get("home"), info.get("away")
    if (not all(isinstance(v, str) and v for v in (ident, home, away)) or home == away
            or type(rev) is not int or rev < 1):
        return None
    try:
        kickoff = utc(fixture.get("kickoff"))
        if "kickoff" in info and utc(info["kickoff"]) != kickoff:
            return None
    except (OverflowError, TypeError, ValueError):
        return None
    return {"id": ident, "revision": rev, "league": "epl", "home": home, "away": away,
            "kickoff": kickoff.isoformat()}


def key_prefix(binding):
    return PREFIX + "fixture/" + digest([binding["id"], binding["revision"]]) + "/"


def clock_key(value):
    return utc(value).strftime("%Y%m%dT%H%M%S%fZ")


def valid_probabilities(value):
    if not isinstance(value, dict) or set(value) != {"home", "draw", "away", "over_2_5", "under_2_5"}:
        return False
    return (all(type(v) in (float, int) and 0 <= v <= 1 for v in value.values())
            and all(math.isclose(sum(value[k] for k in group), 1, rel_tol=0, abs_tol=1e-10)
                    for group in (("home", "draw", "away"), ("over_2_5", "under_2_5"))))


def read_forecast(connection, fixture, now):
    """Read the last published decision for this exact fixture revision at the requested instant."""
    now = utc(now)
    binding = identity(fixture)
    if not binding or now < REGISTERED_AT:
        return None
    prefix = key_prefix(binding)
    row = connection.execute("""
        SELECT cache_key, payload FROM football_notify.source_cache
         WHERE cache_key >= %s AND cache_key <= %s ORDER BY cache_key DESC LIMIT 1
    """, (prefix, prefix + clock_key(now) + "/~")).fetchone()
    if not row:
        return None
    document = row["payload"]
    try:
        recorded = utc(document["published_at"])
        cutoff = utc(document["as_of"])
        body = {k: v for k, v in document.items() if k != "sha256"}
        if (document["fixture"] != binding or document["registration"] != REGISTRATION or document["model_version"] != MODEL
                or document["registered_at"] != REGISTERED_AT.isoformat() or document["amount_cny"] != 0
                or document["eligible_for_recommendation"] is not False or document["sha256"] != digest(body)
                or row["cache_key"] != prefix + clock_key(recorded) + "/" + document["sha256"]
                or not REGISTERED_AT <= cutoff <= utc(document["calculated_at"]) <= recorded <= now):
            return None
        if document["status"] == "score_only_research":
            if (recorded > utc(binding["kickoff"]) - LEAD or not valid_probabilities(document.get("probabilities"))
                    or not valid_probabilities(document.get("baseline"))):
                return None
        elif document["status"] != "unavailable" or document.get("probabilities") or not document.get("reason"):
            return None
        source = document["source_sha256"]
        if source:
            proof = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s",
                                       (PREFIX + "inputs/" + source,)).fetchone()
            if (not proof or digest(proof["payload"]) != source or document.get("training_sha256") is not None
                    and proof["payload"]["training_sha256"] != document["training_sha256"]):
                return None
        elif document["status"] == "score_only_research":
            return None
        return document
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None
