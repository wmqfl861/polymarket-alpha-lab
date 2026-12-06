"""Recover a missing pre-opening XI from Alpha's independently received match originals."""

from dataclasses import dataclass
import os
from pathlib import Path

from ...project_postgres.files import ProjectDatabaseError
from .. import euro_soccer_sources, store_psycopg as native
from ..football_admission import calendar, registry
from ..football_admission.windows import FORECAST_END
from . import clubs, public_data as feed


@dataclass(frozen=True)
class ArchivedLineup:
    context: dict
    reference: dict


def _official(payload, fixture, observed):
    """Return complete published personnel. A different match invalidates the source read."""
    if not isinstance(payload, dict):
        raise ValueError("retained_lineup_body_invalid")
    general, status, actual = clubs._prematch_identity(payload)
    expected = tuple(fixture.get(k) for k in ("fixture_id", "fotmob_league_id", "fotmob_home_id", "fotmob_away_id"))
    roster = feed.record(payload.get("header")).get("teams")
    teams = [feed.numeric_id(team.get("id")) for team in feed.rows(roster)]
    if (actual != expected or len(set(expected[2:])) != 2 or not isinstance(roster, list)
            or len(roster) != 2 or teams != list(expected[2:])
            or not clubs.prematch((payload, general, status, observed), feed.stamp(fixture["kickoff"]))
            or any(general.get(flag) is not False for flag in ("started", "finished"))):
        raise ValueError("retained_lineup_fixture_mismatch")

    lineup = feed.record(feed.record(payload.get("content")).get("lineup"))
    if lineup.get("lineupType") not in feed.CONFIRMED_LINEUPS:
        return None
    provider = feed.clean_label(lineup.get("source"), 80)
    if not provider or provider == "lastStartingLineups":
        return None
    for side in ("homeTeam", "awayTeam"):
        starters = feed.record(lineup.get(side)).get("starters")
        if not isinstance(starters, list) or len(starters) != 11:
            return None
    doc = feed._lineup_evidence(payload, fixture, observed, clubs.details_url(expected[0]))
    if not doc or not feed._complete_lineups(doc) or not feed._availability_snapshot(doc):
        return None
    players = []
    for team in doc["lineups"]:
        starting, absent = set(team["starters"]), team["absences"].keys()
        if starting & absent or any(player.startswith("0") for player in starting | absent):
            return None
        players.append(starting | absent)
    return doc if not players[0] & players[1] else None


def read_baselines(originals, fixture, before):
    """Read only authenticated pre-opening receipts strictly earlier than the comparison clock."""
    kickoff = feed.stamp(fixture.get("kickoff"))
    league = fixture.get("league")
    competition = (calendar.COMPETITIONS.get(league) or registry.COMPETITIONS.get(league)
                   or euro_soccer_sources.LEAGUES.get(league))
    if (not competition or not kickoff or not before or before.utcoffset() is None
            or fixture.get("fotmob_league_id") != str(competition.fotmob_id)
            or not all(feed.numeric_id(fixture.get(key)) for key in ("fixture_id", "fotmob_home_id", "fotmob_away_id"))):
        return []
    start = kickoff - feed.LINEUP_BASELINE_LEAD
    end = min(kickoff - feed.LINEUP_BASELINE_CUTOFF, before)
    if end <= start:
        return []
    request = {"method": "GET", "url": clubs.details_url(fixture["fixture_id"]), "body": None}
    snapshots = []
    previous_at, previous_doc = None, None
    for ref, receipt in originals.by_request(request, start, end):
        # Originals verifies the stored receipt, its request digest, its actual receipt time, and the body digest.
        observed = feed.stamp(ref["received_at"])
        if receipt["request"] != request or observed is None or not start <= observed < end:
            raise ValueError("retained_lineup_request_mismatch")
        payload = originals.body(ref["sha256"])
        doc = _official(payload, fixture, observed)
        if observed == previous_at and doc != previous_doc:
            raise ValueError("retained_lineup_conflicting_receipts")
        previous_at, previous_doc = observed, doc
        if doc is None:
            lineup = feed.record(feed.record(payload.get("content")).get("lineup"))
            if snapshots or lineup.get("lineupType") in feed.CONFIRMED_LINEUPS:
                raise ValueError("retained_lineup_incomplete_history")
            continue
        if feed.published_lineup_time(fixture, doc) != observed:
            raise ValueError("retained_lineup_baseline_invalid")
        snapshots.append(ArchivedLineup(doc, ref))
    return snapshots


def _managed_baselines(fixture, before):
    from ..sports_focus_archive import Originals

    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    root = Path(os.environ.get("PAL_PREDICTION_STUDY_ROOT") or data_home / "polymarket-alpha-lab/euro-soccer")
    try:
        if not root.is_absolute() or not (root / ".local/postgres/instance.json").is_file():
            return None
        with native.connect_managed(root) as study, native.d1_read_view(study):
            study.execute("SET LOCAL statement_timeout = '2s'")
            return read_baselines(Originals(study), fixture, before)
    except (KeyError, TypeError, ValueError, OSError, ProjectDatabaseError, native.driver_error_type()):
        return None


def forward_review(fixture, match, current, opening, clock, audit):
    """Compare a fresh, independently observed XI with a retained baseline when the fixture lacks one."""
    original = feed._news(fixture, current, opening, clock, audit=audit)
    if (original[1] != "news_baseline_missing" or not match or not current
            or feed.published_lineup_time(fixture, fixture.get(feed.CONFIRMED_BASELINE))):
        return original
    kickoff = feed.stamp(fixture.get("kickoff"))
    observed = match[3]
    now = clock()
    if (not kickoff or opening != kickoff - feed.LINEUP_BASELINE_CUTOFF or not opening <= observed <= now
            or now >= kickoff - FORECAST_END or now - observed > feed.BOOK_AGE):
        return original
    try:
        if _official(match[0], fixture, observed) != current:
            return original
    except (KeyError, TypeError, ValueError):
        return original
    snapshots = _managed_baselines(fixture, opening)
    if not snapshots:
        audit["retained_baseline_status"] = "missing" if snapshots == [] else "unavailable"
        return original
    if clock() >= kickoff - FORECAST_END:
        return original
    # An intervening confirmed change still blocks entry if the first and last archived XIs happen to agree.
    basis = next((row for row in snapshots if feed._lineup_changes(row.context, current)), snapshots[-1])
    prior = dict(fixture, **{feed.CONFIRMED_BASELINE: basis.context})
    if not feed.published_lineup_time(fixture, fixture.get(feed.INITIAL_CONFIRMED_LINEUP)):
        prior[feed.INITIAL_CONFIRMED_LINEUP] = snapshots[0].context
    proof = {}
    checked = feed._news(prior, current, opening, clock, audit=proof)
    proof.update(retained_baseline_status="recovered", retained_baseline_original=basis.reference,
                 retained_first_confirmed_original=snapshots[0].reference)
    audit.clear()
    audit.update(proof)
    return checked
