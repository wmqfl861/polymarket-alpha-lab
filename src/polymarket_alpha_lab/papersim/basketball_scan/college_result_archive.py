"""Match pregame and final versions of the same retained NCAA scoreboard event."""

import json
import re
from contextlib import closing
from datetime import timedelta
from functools import cache
from os import environ
from pathlib import Path
from urllib.parse import urlencode

from .. import operating_sports_capture as operating
from .. import sports_paper_peer
from ..basketball_study.public_data import utc_iso
from ..sports_focus_archive import Originals
from ..sports_paper_portfolio_store import StoreError
from ..sports_settlement import college, college_forward
from ..store_psycopg import connect_managed, driver_error_type, is_native_connection
from .prediction_report import _instant


def _issue(errors, key, reason):
    if errors is not None:
        errors.append(
            {"source": "college_scoreboard_archive", "reason": reason, "fixture_id": key[0], "revision": key[1]}
        )


def _registered_caller(connection):
    if not is_native_connection(connection):
        return False
    try:
        identity = connection.execute("SELECT current_database() AS database, current_user AS role").fetchone()
        with connection.transaction():
            sports_paper_peer.verify(connection, sports_paper_peer.registered_postmaster(), **identity)
    except (StoreError, driver_error_type(), OSError, ValueError, KeyError):
        return False
    return True


# Internal apostrophes in school names vary between the US and market feeds (Hawai'i / Hawaii).
# Retain the original label as well, and still require a unique two-sided match.
_INTERNAL_APOSTROPHE = re.compile(r"(?<=[^\W\d_])['’ʻʼ](?=[^\W\d_])")


def _score_fixture(info, games, tip, states, *, as_of=None):
    local = dict(info)
    for side in ("home", "away"):
        for field in (side, side + "_alias", side + "_abbr"):
            if isinstance(local.get(field), str):
                local[field] = _INTERNAL_APOSTROPHE.sub("", local[field])
    matches = {}
    for game_id, (game, board) in games.items():
        if game["state"] not in states or _instant(game["kickoff"]) != tip:
            continue
        names = {}
        for side in ("home", "away"):
            field = side + "_names"
            labels = game[field]
            names[field] = list(
                dict.fromkeys([*labels, *(_INTERNAL_APOSTROPHE.sub("", label) for label in labels)])
            )
        matches[game_id] = (game | names, board)
    return college_forward._matching_fixture(local, matches, tip, states=states, as_of=as_of)


def scores(originals, fixtures, now, registered=None, errors=None):
    registered = registered or {}
    earliest = min(row["kickoff"] for row in fixtures.values()) - timedelta(days=7)
    days = {
        (row["info"]["league"], college.season_day(row["kickoff"]) - timedelta(days=offset))
        for row in fixtures.values()
        for offset in (0, 1)
    }
    slates, parsed, invalid_slates = {}, {}, set()
    for league, day in sorted(days):
        query = urlencode({"dates": day.strftime("%Y%m%d"), "limit": 1000, "groups": 50})
        url = f"{operating.ESPN}/{operating.ESPN_CODES[league]}/scoreboard?{query}"
        request = operating.MarketStore.validate_request(url, None)
        try:
            slates[league, day] = (url, request, originals.by_request(request, earliest, now))
        except (ValueError, KeyError, TypeError, IndexError):
            invalid_slates.add((league, day))

    @cache
    def day_at(league, day, until):
        boards, receipts = {}, {}
        for when in (day - timedelta(days=1), day):
            if (league, when) in invalid_slates:
                raise ValueError("college_scoreboard_receipt_invalid")
            url, request, versions = slates[league, when]
            selected = next((ref for ref, _ in reversed(versions) if _instant(ref["received_at"]) < until), None)
            if not selected:
                continue
            digest = selected["receipt_sha256"]
            if digest not in parsed:
                receipt, payload = originals.response(selected)
                if receipt.get("request") != request:
                    raise ValueError("college_result_archive_request_mismatch")
                parsed[digest] = college_forward.parse_scoreboard(
                    league, when, url, payload, _instant(selected["received_at"]), limit=1000
                )
            if parsed[digest] is None:
                raise ValueError("college_scoreboard_body_invalid")
            boards[league, when] = parsed[digest]
            receipts[url] = selected
        games, _ = college_forward._event_day(boards, league, day)
        return games, receipts

    def match_at(key, row, until, states, official_id=None):
        info, tip = row["info"], row["kickoff"]
        try:
            games, receipts = day_at(info["league"], college.season_day(tip), until)
        except (ValueError, KeyError, TypeError, IndexError):
            _issue(errors, key, "archive_invalid")
            return None
        if official_id is not None:
            games = {official_id: games[official_id]} if official_id in games else {}
        game = _score_fixture(info, games, tip, states, as_of=until)
        if game:
            return game, receipts[games[game["id"]][1]["url"]]
        return None

    matched = []
    for key, fixture in fixtures.items():
        known = registered.get(key)
        if known:
            # A registered forecast already froze the pregame provider IDs in its own source table.
            # Compare that result with the latest retained version of this exact event for corrections.
            after = match_at(key, fixture, now, ("final", "cancelled"), known["official_id"])
            if after:
                final, ref = after
                if (final["home_id"], final["away_id"]) == (known["home_id"], known["away_id"]) and (
                    final["home_score"],
                    final["away_score"],
                ) != (known["home_score"], known["away_score"]):
                    matched.append(
                        (
                            key,
                            final,
                            {
                                "final_sha256": ref["sha256"],
                                "final_receipt_sha256": ref["receipt_sha256"],
                                "final_observed_at": utc_iso(_instant(ref["received_at"])),
                                "neutral": final["neutral"],
                                **_identity_times(final=final),
                            },
                        )
                    )
            continue
        before = match_at(key, fixture, fixture["kickoff"], ("scheduled", "cancelled"))
        if not before:
            continue
        after = match_at(key, fixture, now, ("final", "cancelled"))
        if not after:
            continue
        pregame, pre_receipt = before
        final, final_receipt = after
        if pregame["state"] == "cancelled" and final["state"] != "cancelled":
            continue
        # Both sides have been oriented to the market, including registered neutral-site reversal.
        if not all(
            pregame[field] == final[field] for field in ("id", "home_id", "away_id", "neutral", "provider")
        ) or not _instant(pre_receipt["received_at"]) < fixture["kickoff"] < _instant(
            final_receipt["received_at"]
        ):
            continue
        matched.append(
            (
                key,
                final,
                {
                    "pregame_sha256": pre_receipt["sha256"],
                    "pregame_receipt_sha256": pre_receipt["receipt_sha256"],
                    "pregame_observed_at": utc_iso(_instant(pre_receipt["received_at"])),
                    "final_sha256": final_receipt["sha256"],
                    "final_receipt_sha256": final_receipt["receipt_sha256"],
                    "final_observed_at": utc_iso(_instant(final_receipt["received_at"])),
                    "neutral": final["neutral"],
                    **_identity_times(pregame=pregame, final=final),
                },
            )
        )
    return matched


def _identity_times(**games):
    return {stage + "_team_identity_observed_at": game["team_identity_observed_at"]
            for stage, game in games.items() if "team_identity_observed_at" in game}


def retained(connection, fixtures, now, registered, errors=None):
    checked = {}
    for key, row in fixtures.items():
        first, last = _instant(row.get("first_seen")), _instant(row.get("last_seen"))
        if first and last and first <= last < row["kickoff"]:
            checked[key] = row
    if not checked or not _registered_caller(connection):
        return []
    root = environ.get("PAL_PREDICTION_STUDY_ROOT")
    if not root:
        root = (
            Path(environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
            / "polymarket-alpha-lab/euro-soccer"
        )
    root = Path(root)
    if not root.is_absolute() or not (root / ".local/postgres/instance.json").is_file():
        for key in checked:
            _issue(errors, key, "archive_unavailable")
        return []
    try:
        with closing(connect_managed(root)) as study, study.transaction():
            study.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            study.execute("SET LOCAL statement_timeout='2s'")
            return scores(Originals(study), checked, now, registered, errors)
    except (driver_error_type(), OSError, ValueError, TypeError, KeyError) as exc:
        category = (
            "archive_invalid"
            if isinstance(exc, (KeyError, TypeError, json.JSONDecodeError))
            else "archive_unavailable"
        )
        for key in checked:
            _issue(errors, key, category)
        return []
