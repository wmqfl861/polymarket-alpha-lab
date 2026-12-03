"""Checks and immutable wire format for explicitly scoped ESPN soccer research."""

import base64
import gzip
import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO

from ..football_admission.inputs import team_key
from ..sports_paper_portfolio_store import jsonb

LEAGUES = {"epl": ("eng.1", "700"), "lal": ("esp.1", "740")}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/"
WIRE_PREFIX = "sports/research-fixture-result/v1/wire/"
# The November 29 Gamma event and ESPN schedule are retained with their original receipts in
# docs/paper-sim/research/espn-team-identity-20261203/. This is the later receipt.
DEPORTIVO_AVAILABLE_AT = datetime(2026, 12, 2, 16, 27, 26, 566681, tzinfo=UTC)
DEPORTIVO_GAMMA_ID = "3284602"
DEPORTIVO_ESPN_ID = "90"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def moment(value):
    d = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    require(d.utcoffset() is not None, "missing time zone")
    return d.astimezone(UTC)


def iso(value):
    return moment(value).isoformat().replace("+00:00", "Z")


def digest(data):
    return sha256(data).hexdigest()


def only(items, reason):
    require(isinstance(items, list) and len(items) == 1, reason)
    return items[0]


def full_time(status, *, require_period):
    typ = status.get("type", {})
    require(
        typ.get("name") == "STATUS_FULL_TIME"
        and typ.get("state") == "post"
        and typ.get("completed") is True
        and typ.get("shortDetail") == "FT"
        and typ.get("detail") == "FT",
        "result is not a regulation full-time final",
    )
    require(
        status.get("period") == 2 if require_period else status.get("period") in (None, 2),
        "extra time or unidentified final period",
    )


def sides(comp, *, final):
    teams = comp["competitors"]
    require(
        len(teams) == 2 and {x.get("homeAway") for x in teams} == {"home", "away"},
        "team orientations incomplete",
    )
    ids, scores = {}, {}
    for team in teams:
        side, team_id = team["homeAway"], team.get("id")
        require(
            isinstance(team_id, str)
            and team_id.isascii()
            and team_id.isdigit()
            and team_id == team["team"].get("id"),
            "inconsistent team id",
        )
        ids[side] = team_id
        require(
            not any(team.get(k) is not None for k in ("shootoutScore", "aggregateScore")),
            "aggregate or shootout score outside result scope",
        )
        if final:
            score = team.get("score")
            require(
                isinstance(score, str) and score.isascii() and score.isdigit() and str(int(score)) == score,
                "invalid regulation score",
            )
            scores[side] = int(score)
    require(ids["home"] != ids["away"], "duplicate ESPN team identity")
    return ids, scores


def competition(header, event_id, kickoff):
    comp = only(header["competitions"], "multiple or missing competitions")
    require(
        header.get("id") == comp.get("id") == event_id and moment(comp["date"]) == kickoff,
        "ESPN event or kickoff mismatch",
    )
    require(
        not any(
            container.get(k) is True
            for container in (header, comp)
            for k in ("cancelled", "canceled", "postponed", "abandoned", "forfeit", "shootout")
        ),
        "non-regulation event status",
    )
    notes = (n.get("text", "") for node in (comp, header) for n in node.get("notes", []) if isinstance(n, dict))
    require(
        not any(
            re.search(
                r"\b(?:postponed|cancelled|canceled|abandoned|forfeited|penalty shootout|after extra time)\b",
                text,
                re.IGNORECASE,
            )
            for text in notes
        ),
        "non-regulation event note",
    )
    return comp


def save_once(conn, key, value):
    row = conn.execute(
        "INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING cache_key",
        (key, jsonb(value)),
    ).fetchone()
    return row is not None


def saved_value(conn, key):
    row = conn.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()
    return row["payload"] if row else None


def wire_doc(blob):
    return {
        "encoding": "gzip+base64",
        "bytes": len(blob),
        "sha256": digest(blob),
        "body": base64.b64encode(gzip.compress(blob, mtime=0)).decode("ascii"),
    }


def read_wire(data, *, max_bytes=None):
    require(data["encoding"] == "gzip+base64", "unsupported evidence encoding")
    if max_bytes is not None:
        require(
            type(data.get("bytes")) is int
            and 0 < data["bytes"] <= max_bytes
            and len(data["body"]) <= 2 * max_bytes + 4096,
            "stored_wire_size_invalid",
        )
    encoded = base64.b64decode(data["body"], validate=True)
    if max_bytes is None:
        raw = gzip.decompress(encoded)
    else:
        with gzip.GzipFile(fileobj=BytesIO(encoded)) as stream:
            raw = stream.read(max_bytes + 1)
    require(len(raw) == data["bytes"] and digest(raw) == data["sha256"], "stored wire does not verify")
    return raw


def document_bytes(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def store_blob(connection, raw):
    digest_key = digest(raw)
    key = WIRE_PREFIX + digest_key
    previous = saved_value(connection, key)
    if previous is None and not save_once(connection, key, wire_doc(raw)):
        previous = saved_value(connection, key)
    if previous is not None:
        require(read_wire(previous, max_bytes=len(raw)) == raw, "immutable_wire_conflict")
    return digest_key


def verify_fixture(fixture):
    info = fixture["info"]
    require(
        info["league"] in LEAGUES
        and info.get("sport", "football") == "football"
        and isinstance(fixture["id"], str)
        and info["id"] == fixture["id"]
        and type(fixture["revision"]) is int
        and fixture["revision"] > 0
        and moment(info["kickoff"]) == moment(fixture["kickoff"])
        and all(isinstance(info.get(k), str) and team_key(info[k]) for k in ("home", "away"))
        and team_key(info["home"]) != team_key(info["away"]),
        "fixture_identity_invalid",
    )


def official_id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,15}", value) is not None


def _deportivo_identity(info, side, team, identity_as_of):
    """One independently evidenced pair of provider identities, visible only at a known pregame cutoff."""
    if (
        info.get("league") != "lal"
        or not isinstance(info.get("id"), str)
        or re.fullmatch(r"gamma:lal:[1-9][0-9]*", info["id"]) is None
        or info.get(side) != "RC Deportivo A Coruña"
        or info.get(side + "_id") != DEPORTIVO_GAMMA_ID
        or not all(official_id(info.get(key)) for key in ("home_id", "away_id"))
        or info["home_id"] == info["away_id"]
        or team.get("id") != DEPORTIVO_ESPN_ID
        or team.get("displayName") != "Deportivo"
        or any(team.get(key) not in (None, "Deportivo") for key in ("name", "shortDisplayName"))
        or not isinstance(identity_as_of, datetime)
        or identity_as_of.utcoffset() is None
    ):
        return False
    try:
        return DEPORTIVO_AVAILABLE_AT <= identity_as_of < moment(info.get("kickoff"))
    except (ValueError, TypeError):
        return False


def _deportivo_registration(info, side):
    return {
        "side": side,
        "gamma_home_id": info["home_id"],
        "gamma_away_id": info["away_id"],
        "gamma_team_name": info[side],
        "espn_team_id": DEPORTIVO_ESPN_ID,
        "espn_team_name": "Deportivo",
        "evidence_available_at": iso(DEPORTIVO_AVAILABLE_AT),
    }


def stored_team_identity_matches(binding, info, identity_as_of):
    proof = binding.get("registered_team_identity")
    if proof is None:
        return True
    side = proof.get("side") if isinstance(proof, dict) else None
    if side not in ("home", "away"):
        return False
    team = {"id": binding.get(side + "_id"), "displayName": proof.get("espn_team_name")}
    return _deportivo_identity(info, side, team, identity_as_of) and proof == _deportivo_registration(
        info, side
    )


def matches_teams(info, comp, *, identity_as_of=None):
    """Compare both independently oriented sides, including documented provider-specific identities."""
    teams = {item["homeAway"]: item["team"] for item in comp["competitors"]}
    for side in ("home", "away"):
        ours = {team_key(info.get(key)) for key in (side, side + "_alias")} - {""}
        theirs = {team_key(teams[side].get(key)) for key in ("displayName", "shortDisplayName", "name")} - {""}
        other = "home" if side == "away" else "away"
        other_keys = {team_key(info.get(key)) for key in (other, other + "_alias")} - {""}
        if other_keys & theirs or (
            not ours & theirs and not _deportivo_identity(info, side, teams[side], identity_as_of)
        ):
            return False
    return True


def board_event(fixture, payload, binding=None, *, identity_as_of=None):
    verify_fixture(fixture)
    info, kick = fixture["info"], moment(fixture["kickoff"])
    code, league_id = LEAGUES[info["league"]]
    league = only(payload["leagues"], "ambiguous_scoreboard_league")
    require((league.get("slug"), league.get("id")) == (code, league_id), "scoreboard_league_mismatch")
    found = []
    for event in payload["events"]:
        if binding is not None:
            if event.get("id") == binding["official_event_id"]:
                found.append(event)
        elif moment(event["date"]) == kick:
            candidate = only(event["competitions"], "ambiguous_competitions")
            sides(candidate, final=False)
            if matches_teams(info, candidate, identity_as_of=identity_as_of):
                found.append(event)
    if not found:
        raise LookupError("scoreboard_fixture_missing")
    event = only(found, "ambiguous_scoreboard_event")
    event_id = event["id"]
    require(official_id(event_id) and moment(event["date"]) == kick, "event_or_kickoff_mismatch")
    comp = only(event["competitions"], "ambiguous_competitions")
    require(
        comp.get("id") == event_id and moment(comp["date"]) == kick and comp.get("timeValid") is True,
        "event_or_kickoff_mismatch",
    )
    ids, _ = sides(comp, final=False)
    require(
        all(official_id(i) for i in ids.values()) and matches_teams(info, comp, identity_as_of=identity_as_of),
        "team_identity_mismatch",
    )
    if binding is not None:
        require(all(ids[k] == binding[k + "_id"] for k in ("home", "away")), "bound_team_id_mismatch")
    return event, comp, ids


def _summary_comp(fixture, event_id, payload):
    code, league_id = LEAGUES[fixture["info"]["league"]]
    header = payload["header"]
    require(
        header.get("timeValid") is True
        and header["league"].get("slug") == code
        and header["league"].get("id") == league_id
        and header["league"].get("isTournament") is False,
        "summary_league_or_time_mismatch",
    )
    return competition(header, event_id, moment(fixture["kickoff"]))


def game_state(status):
    kind = status["type"]
    name, state = kind.get("name"), kind.get("state")
    if name == "STATUS_SCHEDULED" and state == "pre" and kind.get("completed") is False:
        return "scheduled"
    if name == "STATUS_FULL_TIME" and state == "post" and kind.get("completed") is True:
        return "final"
    if name in {"STATUS_POSTPONED", "STATUS_DELAYED", "STATUS_SUSPENDED"}:
        return "postponed"
    if name in {"STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_ABANDONED"}:
        return "cancelled"
    if state == "in" and kind.get("completed") is False:
        return "in_progress"
    raise ValueError("unrecognized_event_state")


def bind_event(fixture, board_payload, summary_payload, *, identity_as_of=None):
    event, board_comp, ids = board_event(fixture, board_payload, identity_as_of=identity_as_of)
    event_id = event["id"]
    competition(event, event_id, moment(fixture["kickoff"]))
    summary_comp = _summary_comp(fixture, event_id, summary_payload)
    require(
        all(
            game_state(s) == "scheduled"
            for s in (event["status"], board_comp["status"], summary_comp["status"])
        ),
        "event_not_scheduled",
    )
    require(
        ids == sides(summary_comp, final=False)[0]
        and matches_teams(fixture["info"], summary_comp, identity_as_of=identity_as_of),
        "pregame_team_id_or_name_mismatch",
    )
    code, league_id = LEAGUES[fixture["info"]["league"]]
    identity = {
        "official_event_id": event_id,
        "espn_league": code,
        "espn_league_id": league_id,
        "home_id": ids["home"],
        "away_id": ids["away"],
    }
    # Exact names and declared aliases preserve the existing binding format. Record the additional
    # Gamma identity whenever one of the two ESPN originals actually needed the registered mapping.
    info = fixture["info"]
    if not all(matches_teams(info, comp) for comp in (board_comp, summary_comp)):
        side = "home" if ids["home"] == DEPORTIVO_ESPN_ID else "away"
        identity["registered_team_identity"] = _deportivo_registration(info, side)
    return identity


def verify_observations(fixture, binding, board_payload, summary_payload, *, identity_as_of=None):
    event, comp, ids = board_event(fixture, board_payload, binding, identity_as_of=identity_as_of)
    code, league_id = LEAGUES[fixture["info"]["league"]]
    require((binding["espn_league"], binding["espn_league_id"]) == (code, league_id), "bound_league_mismatch")
    require(
        binding["fixture_id"] == fixture["id"]
        and binding["revision"] == fixture["revision"]
        and moment(binding["kickoff"]) == moment(fixture["kickoff"])
        and all(binding[k] == fixture["info"][k] for k in ("home", "away", "league")),
        "pregame_binding_mismatch",
    )
    competition(event, event["id"], moment(fixture["kickoff"]))
    summary = _summary_comp(fixture, event["id"], summary_payload)
    full_time(event["status"], require_period=True)
    full_time(comp["status"], require_period=True)
    full_time(summary["status"], require_period=False)
    fmt = summary_payload["format"]["regulation"]
    require(
        (fmt.get("periods"), fmt.get("clock"), fmt.get("slug")) == (2, 2700, "half"),
        "invalid_regulation_format",
    )
    board_ids, board_scores = sides(comp, final=True)
    summary_ids, summary_scores = sides(summary, final=True)
    require(
        ids == board_ids == summary_ids
        and matches_teams(fixture["info"], summary, identity_as_of=identity_as_of),
        "final_team_identity_conflict",
    )
    require(board_scores == summary_scores, "final_scores_conflict")
    return board_scores
