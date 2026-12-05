"""Read the five European research calendars and sealed pregame observations without a source request."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import euro_soccer_markets as markets, euro_soccer_sources as sources, euro_soccer_store as archive
from . import euro_soccer_study as study
from .basketball_study.public_data import stamp
from .euro_soccer_model import MODEL_VERSION
from .store_psycopg import connect_managed
from .adapters import polymarket as pm


LEAGUES = sources.LEAGUES
_PROBS = {"home": "home_win", "draw": "draw", "away": "away_win",
          "over_2_5": "over_2_5", "under_2_5": "under_2_5"}
_INPUT_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError)


def _time(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.utcoffset() is not None else None
    return stamp(value)


def _unavailable(reason):
    return {"basis": "unavailable", "reason": reason, "probabilities": {}, "models": [], "report_only": True}


def _league_summary():
    return {code: {"model_version": MODEL_VERSION, "research_only": True, "calendar_fixtures": 0,
                   "market_fixture_rows": 0, "ambiguous_market_rows": 0, "market_fixture_bindings": 0,
                   "observed_fixtures": 0} for code in LEAGUES}


def _row_report(row, reason, calendar):
    info = row["info"]
    return {"fixture_key": row["id"], "league": info["league"], "home": info.get("home"), "away": info.get("away"),
            "kickoff": _time(row["kickoff"]).isoformat(), "status": reason, "calendar_source": calendar,
            "reference_forecast": _unavailable(reason),
            "research_observation": {"status": reason, "amount_cny": 0}, "formal_recommendation": False}


def _body(connection, digest):
    result = connection.execute("SELECT content FROM papersim.snapshots WHERE content_sha256=%s", (digest,)).fetchone()
    if not result or sha256(result[0]).hexdigest() != digest:
        raise ValueError("european_source_body_unverified")
    return bytes(result[0])


def _read(connection, as_of, start, end):
    """All reads use the caller's single repeatable-read snapshot and the supplied publication cutoff."""
    raw_body = lru_cache(maxsize=32)(lambda digest: _body(connection, digest))
    gamma_page = lru_cache(maxsize=32)(lambda *args: _gamma_page(connection, raw_body, *args))

    class State:
        def latest(self, key):
            row = connection.execute("SELECT content,content_sha256 FROM papersim.snapshots "
                                     "WHERE kind=%s AND source=%s AND fetched_at<=%s",
                                     (archive._DOCUMENT, archive._document_source(key), as_of)).fetchone()
            if not row:
                return None
            if sha256(row[0]).hexdigest() != row[1]:
                raise ValueError("european_pause_digest_unverified")
            return archive._document(key, row[0])

    key, pause, _, _ = archive.source_state(State(), archive._CALENDAR_PAUSE, as_of=as_of)
    state = {"status": "active"}
    if pause and _time(pause["failed_utc"]) <= as_of:
        state = {"status": "paused", "since_utc": pause["failed_utc"], "category": pause["category"],
                 "http_status": pause["http_status"], "sha256": sha256(archive.document_bytes(key, pause)).hexdigest()}

    def request_key(league, season):
        request = archive._request(sources.calendar_url(league, season), None)
        return archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()

    @lru_cache(maxsize=64)
    def calendar(league, season, exact_observed=None):
        source = request_key(league, season)
        before = exact_observed or as_of
        rec = connection.execute("SELECT content,content_sha256,fetched_at FROM papersim.snapshots WHERE kind=%s "
                                 "AND source=%s AND fetched_at<=%s ORDER BY fetched_at DESC,content_sha256 DESC LIMIT 1",
                                 (archive._RECEIPT, source, before)).fetchone()
        if not rec:
            return (), None
        wire, digest, received = rec
        rc = json.loads(bytes(wire))
        if (sha256(wire).hexdigest() != digest or rc["request_key"] != source or rc["namespace"] != archive._NAMESPACE
                or rc["request"] != archive._request(sources.calendar_url(league, season), None)
                or _time(rc["received_at"]) != received or _time(rc["requested_at"]) > received
                or (exact_observed and received != exact_observed)):
            raise ValueError("european_calendar_receipt_unverified")
        games = sources.parse_calendar(league, season, raw_body(rc["body_sha256"]), observed_at=received)
        return games, {"received_at": received.isoformat(), "sha256": rc["body_sha256"], "receipt_sha256": digest}

    games, refs = {}, {}
    for league in LEAGUES:
        seasons = {sources.seasons_for(league, t)[1] for t in (start, end)}
        for season in sorted(seasons):
            try:
                current, ref = calendar(league, season)
            except _INPUT_ERRORS:
                refs[league] = {"status": "european_calendar_receipt_unverified"}
                continue
            if ref:
                refs[league] = ref
            for game in current:
                if game.phase == "regular" and start <= game.kickoff <= end:
                    games[league, game.fixture_id] = game
    documents = connection.execute(
        "SELECT source,content,content_sha256,fetched_at FROM papersim.snapshots WHERE kind=%s "
        "AND starts_with(source,%s) AND fetched_at BETWEEN %s AND %s ORDER BY fetched_at,source",
        (archive._DOCUMENT, archive._document_source(MODEL_VERSION + "/", prefix=True), start - markets.HORIZON, as_of)
    ).fetchall()
    def checked_observation(key, game, wire, digest, sealed):
        if sha256(wire).hexdigest() != digest:
            raise ValueError("european_forecast_digest_unverified")
        doc = archive._document(key, wire)
        ident = study._identity(game)
        forecast = doc.get("forecast")
        if not isinstance(forecast, dict):
            raise ValueError("european_model_fields_invalid")
        observed, cutoff = _time(doc.get("observed_at")), _time(forecast.get("as_of"))
        slot = doc.get("slot")
        if (doc.get("kind") != "observation" or doc.get("model_version") != MODEL_VERSION
                or doc.get("research_only") is not True or doc.get("amount_cny") != 0
                or doc.get("fixture") != ident or any(doc.get(k) != v for k, v in ident.items())
                or key != study._key(game) + str(slot) or doc.get("observation_id") != key
                or not cutoff or not observed or not cutoff <= observed <= sealed < game.kickoff
                or markets.capture_slot(game.kickoff, observed) != slot
                or markets.capture_slot(game.kickoff, cutoff) != slot):
            raise ValueError("european_forecast_identity_or_clock_unverified")
        if (forecast.get("version") != MODEL_VERSION or forecast.get("league") != game.league
                or forecast.get("fixture_id") != game.fixture_id or forecast.get("research_only") is not True
                or forecast.get("amount_cny") != 0):
            raise ValueError("european_model_identity_unverified")
        refs_for_game = [r for r in doc.get("calendar_receipts", []) if r.get("season") == game.season and
                         r.get("sha256") == doc.get("calendar_sha256")]
        if len(refs_for_game) != 1 or not (received := _time(refs_for_game[0].get("received_at"))) or received > cutoff:
            raise ValueError("european_model_calendar_reference_unverified")
        earlier_games, earlier_ref = calendar(game.league, game.season, received)
        if (not earlier_ref or earlier_ref["sha256"] != doc["calendar_sha256"] or
                sum(g.status == "scheduled" and study._identity(g) == ident for g in earlier_games) != 1):
            raise ValueError("european_model_calendar_fixture_unverified")
        if not isinstance(forecast.get("baseline"), (dict, type(None))) or not isinstance(forecast.get("reasons"), list):
            raise ValueError("european_model_fields_invalid")
        try:
            doc["verified_market_window"] = _window(doc, game)
            if doc["verified_market_window"]["status"] == "archived_market_batch":
                receipt, books = _verify_book(connection, raw_body, doc)
                families = {}
                for name in markets.FAMILIES:
                    try:
                        families[name] = _family(name, game, doc["markets"], books, gamma_page)
                    except _INPUT_ERRORS:
                        families[name] = "family_unverified"
                count = sum(status == "observed" for status in families.values())
                doc["verified_market_window"].update(receipt_sha256=receipt, families=families,
                                                     coverage=("unavailable", "partial", "complete")[count])
        except _INPUT_ERRORS:
            doc["verified_market_window"] = {"status": "market_batch_original_unverified"}
        return doc

    observations = defaultdict(list)
    for source, wire, digest, sealed in documents:
        key = source.removeprefix(archive._SOURCE_PREFIX)
        parts = key.split("/")
        if len(parts) != 8 or parts[-1] not in {"preview", "forward", "closing"}:
            continue
        game_key = (parts[1], parts[2])
        game = games.get(game_key)
        if game is None or game.status != "scheduled" or not start <= game.kickoff <= end:
            continue
        try:
            doc = checked_observation(key, game, wire, digest, sealed)
        except _INPUT_ERRORS:
            doc = None
        observations[game_key].append((doc, digest, sealed))
    return state, refs, games, observations


def _matches(info, game):
    ids = (info.get("fixture_id"), info.get("fotmob_home_id"), info.get("fotmob_away_id"))
    expected = (game.fixture_id, game.home_id, game.away_id)
    if any(v is not None and str(v) != target for v, target in zip(ids, expected, strict=True)):
        return False
    ours = [markets._names(game.league, [info.get(s), info.get(s + "_alias")]) for s in ("home", "away")]
    official = [markets._names(game.league, [n]) for n in (game.home_name, game.away_name)]
    return all(ours[i] & official[i] and not (ours[i] & official[1-i]) for i in (0, 1))


def _window(doc, game):
    book = doc.get("markets") or {}
    fixture = book.get("fixture") or {}
    if ((fixture.get("league"), fixture.get("fixture_id"), fixture.get("home"), fixture.get("away"),
         _time(fixture.get("kickoff"))) != (game.league, game.fixture_id, game.home_name, game.away_name, game.kickoff)):
        return {"status": "market_fixture_unverified"}
    received = _time(book.get("observed_at"))
    if not received:
        return {"status": "no_verified_market_batch"}
    if (not _time(doc["forecast"]["as_of"]) <= received <= _time(doc["observed_at"])
            or markets.capture_slot(game.kickoff, received) != doc["slot"]
            or book.get("window") != ("pregame" if doc["slot"] == "preview" else doc["slot"])):
        return {"status": "market_time_unverified"}
    digest = book.get("book_snapshot_sha256")
    if not digest or digest not in book.get("source_sha256s", []):
        return {"status": "no_verified_market_batch"}
    return {"status": "archived_market_batch", "received_at": received.isoformat(), "book_sha256": digest}


def _verify_book(connection, raw_body, doc):
    market = doc["markets"]
    digest, received = market["book_snapshot_sha256"], _time(market["observed_at"])
    books = json.loads(raw_body(digest))
    if not isinstance(books, list) or not books:
        raise ValueError("empty_european_book_body")
    assets = [book["asset_id"] for book in books]
    if len(set(assets)) != len(assets):
        raise ValueError("ambiguous_european_book_body")
    request = archive._request(pm.CLOB_BASE_URL + "/books", [{"token_id": t} for t in sorted(assets)])
    key = archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
    row = connection.execute("SELECT content,content_sha256 FROM papersim.snapshots "
                             "WHERE kind=%s AND source=%s AND fetched_at=%s",
                             (archive._RECEIPT, key, received)).fetchone()
    if not row or sha256(row[0]).hexdigest() != row[1]:
        raise ValueError("european_book_acquisition_missing")
    rc = json.loads(bytes(row[0]))
    if (rc["namespace"] != archive._NAMESPACE or rc["request"] != request or rc["request_key"] != key
            or rc["body_sha256"] != digest or _time(rc["received_at"]) != received
            or _time(rc["requested_at"]) > received):
        raise ValueError("european_book_acquisition_mismatch")
    return row[1], {item["asset_id"]: [item] for item in books}


def _gamma_page(connection, raw_body, digest, received, league, kind):
    rows = connection.execute("SELECT source,content,content_sha256 FROM papersim.snapshots "
                              "WHERE kind=%s AND fetched_at=%s AND starts_with(source,%s)",
                              (archive._RECEIPT, received, archive._NAMESPACE + "/requests/")).fetchall()
    for source, wire, signature in rows:
        if sha256(wire).hexdigest() != signature:
            continue
        rc = json.loads(bytes(wire))
        if rc.get("body_sha256") != digest:
            continue
        request = rc["request"]
        url = request["url"]
        query = parse_qs(urlsplit(url).query)
        if (rc.get("namespace") == archive._NAMESPACE and _time(rc["received_at"]) == received
                and _time(rc["requested_at"]) <= received and rc.get("request_key") == source
                and source == archive._NAMESPACE + "/requests/" + sha256(archive._encode(request)).hexdigest()
                and url.split("?", 1)[0] == pm.GAMMA_MARKETS_BY_CONDITION_URL
                and query.get("tag_id") == [markets.LEAGUE_TAGS[league]] and query.get("sports_market_types") == [kind]
                and request == archive._request(url, None)):
            payload = json.loads(raw_body(digest))
            if isinstance(payload, list):
                return markets.PublicResponse(payload, received, digest)
    raise ValueError("european_gamma_acquisition_missing")


def _family(name, game, market, books, gamma_page):
    """Rebuild the archived family from its original directed Gamma contracts and same-batch CLOB books."""
    family = market["families"][name]
    if family["status"] == "unavailable":
        return "unavailable"
    received = _time(market["observed_at"])
    if (family["status"] != "observed" or family["book_snapshot_sha256"] != market["book_snapshot_sha256"]
            or _time(family["observed_at"]) != received):
        return "family_unverified"
    kind = "moneyline" if name == "match_winner" else "totals"
    members = {}
    for leg in markets.FAMILIES[name]:
        contract = family["contracts"][leg]
        digest, gam_at = contract["gamma_snapshot_sha256"], _time(contract["gamma_received_at"])
        if digest not in market["source_sha256s"] or not gam_at or not timedelta(0) <= received - gam_at <= markets.MAX_AGE:
            return "family_unverified"
        page = gamma_page(digest, gam_at, game.league, kind)
        candidates = [markets._listing(game.league, row, kind, game.kickoff,
                                       game.kickoff + timedelta(seconds=1), page) for row in page.payload]
        choices = [item for item in candidates if item and item.leg == leg and
                   _matches({"home": item.home, "away": item.away}, game)]
        if len(choices) != 1 or choices[0].market_id != contract["market_id"]:
            return "family_unverified"
        members[leg] = choices
    items = [one for one, in members.values()]
    if (len({(item.event_slug, item.game_id) for item in items}) != 1
            or len({item.condition for item in items}) != len(items)
            or len({t for item in items for _, t in item.tokens}) != 2 * len(items)):
        return "family_unverified"
    earliest = received - markets.MAX_AGE
    slot = markets.capture_slot(game.kickoff, received)
    if slot in ("forward", "closing"):
        earliest = max(earliest, game.kickoff - timedelta(minutes=30 if slot == "forward" else 3))
    rebuilt = markets._observed_family(members, books, received, earliest)
    rebuilt.update(book_snapshot_sha256=market["book_snapshot_sha256"], observed_at=markets._timestamp(received))
    return "observed" if family == rebuilt else "family_unverified"


def _project(report, game, captures, as_of):
    try:
        _apply_projection(report, game, captures, as_of)
    except _INPUT_ERRORS:
        reason = "european_forecast_receipt_unverified"
        report.update(status=reason, reference_forecast=_unavailable(reason),
                      research_observation={"status": reason, "amount_cny": 0})


def _apply_projection(report, game, captures, as_of):
    report["research_fixture_id"] = game.fixture_id
    report["research_identity"] = study._identity(game)
    if game.status != "scheduled":
        report["status"] = "independent_fixture_no_longer_scheduled"
        report["reference_forecast"] = _unavailable(report["status"])
        report["research_observation"]["status"] = report["status"]
        return
    if not captures:
        return
    doc, digest, sealed = max(captures, key=lambda x: (x[2], x[1]))
    if doc is None:
        report["status"] = "european_forecast_receipt_unverified"
        report["reference_forecast"] = _unavailable(report["status"])
        report["research_observation"]["status"] = report["status"]
        return
    f = doc["forecast"]
    evidence = {"status": "sealed_research_window", "amount_cny": 0, "slot": doc["slot"], "sha256": digest,
                "observed_at": doc["observed_at"], "sealed_at": sealed.isoformat(), "market": doc["verified_market_window"]}
    report["research_observation"] = evidence
    base = f.get("baseline") or {}
    p = {key: base.get(field) for key, field in _PROBS.items()}
    if (f.get("status") not in {"team_baseline", "team_news_scenario"}
            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in p.values())
            or abs(sum(p[k] for k in ("home", "away", "draw")) - 1) > 1e-8
            or abs(p["under_2_5"] + p["over_2_5"] - 1) > 1e-8):
        evidence["reasons"] = list(f.get("reasons") or ["invalid_research_probability"])
        report["status"] = "research_model_unavailable"
        report["reference_forecast"] = _unavailable(report["status"])
        return
    # The next registered slot has its own forecast and observation clock.
    until = game.kickoff - timedelta(minutes={"preview": 30, "forward": 20, "closing": 0}[doc["slot"]])
    model = {"basis": "archived_european_research_baseline", "model_version": MODEL_VERSION,
             "observed_at": f["as_of"], "sha256": digest, "probabilities": p, "slot": doc["slot"],
             "valid_until": until.isoformat(), "report_only": True}
    report["status"] = "research_only"
    report["reference_forecast"] = {"basis": model["basis"], "reason": "sealed_pregame_research_only", "models": [model],
                                     "model_version": MODEL_VERSION, "probabilities": p, "archived": True,
                                     "expired": as_of >= until, "valid_until": until.isoformat(),
                                     "report_only": True, "receipt_sha256": digest, "recorded_at": sealed.isoformat()}


def read_references(rows, as_of, end, *, root=None):
    """Return one sealed research view for all registered market fixtures and independently scheduled fixtures."""
    as_of, end = _time(as_of), _time(end)
    if not as_of or not end or end < as_of:
        raise ValueError("invalid_european_report_interval")
    rows = [r for r in rows if isinstance(r.get("info"), dict) and r["info"].get("sport", "football") == "football"
            and r["info"].get("league") in LEAGUES and _time(r.get("kickoff")) and r.get("id")]
    start = min([as_of, *(_time(r["kickoff"]) for r in rows)])
    leagues = _league_summary()
    for r in rows:
        leagues[r["info"]["league"]]["market_fixture_rows"] += 1
    try:
        root = Path(root or os.environ.get("PAL_PREDICTION_STUDY_ROOT")
                    or Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")/"polymarket-alpha-lab"/"euro-soccer")
        if not root.is_absolute():
            raise ValueError("unverified_european_study_root")
        with closing(connect_managed(root)) as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            state, refs, games, observations = _read(connection, as_of, start, end)
    except Exception:
        state = {"status": "unavailable", "reason": "european_research_archive_unavailable"}
        for summary in leagues.values():
            summary["calendar_receipt"] = None
            summary["calendar_source"] = state
        return {"by_fixture": {r["id"]: _row_report(r, state["reason"], state) for r in rows},
                "archive_only": [], "calendar_source": state, "leagues": leagues}
    candidates = defaultdict(list)
    for key, game in games.items():
        candidates[game.league, game.kickoff].append(key)
    matches = {r["id"]: [key for key in candidates[r["info"]["league"], _time(r["kickoff"])]
                         if _matches(r["info"], games[key])] for r in rows}
    counts = Counter(k for keys in matches.values() for k in keys)
    by_fixture, archive_only, counted = {}, [], set()
    for league, summary in leagues.items():
        summary["calendar_receipt"] = refs.get(league)
        summary["calendar_source"] = state
    reason = "calendar_source_paused" if state["status"] == "paused" else "sealed_european_window_missing"
    for r in rows:
        ident = r["id"]
        keys = matches[ident]
        unique = len(keys) == 1 and counts[keys[0]] == 1
        status = reason if unique else "independent_fixture_ambiguous" if keys else "independent_fixture_missing"
        report = _row_report(r, status, state)
        if keys and not unique:
            leagues[r["info"]["league"]]["ambiguous_market_rows"] += 1
            report["candidate_research_fixture_ids"] = sorted(games[key].fixture_id for key in keys)
        if len(keys) == 1:
            report["count_as_distinct_fixture"] = keys[0] not in counted
            counted.add(keys[0])
        if unique:
            key = keys[0]
            _project(report, games[key], observations[key], as_of)
            leagues[key[0]]["market_fixture_bindings"] += 1
        by_fixture[ident] = report
    for key, game in sorted(games.items(), key=lambda item: (item[1].kickoff, item[0])):
        if not (as_of < game.kickoff <= end) or game.status != "scheduled":
            continue
        summary = leagues[game.league]
        summary["calendar_fixtures"] += 1
        if observations[key]:
            latest = max(observations[key], key=lambda x: (x[2], x[1]))
            summary["observed_fixtures"] += int(latest[0] is not None)
        if key not in counts:
            r = {"id": study._key(game) + "schedule", "info": {"league": game.league, "home": game.home_name,
                 "away": game.away_name}, "kickoff": game.kickoff}
            report = _row_report(r, reason, state)
            _project(report, game, observations[key], as_of)
            report["market_fixture_bound"] = False
            archive_only.append(report)
    return {"by_fixture": by_fixture, "archive_only": archive_only, "calendar_source": state, "leagues": leagues}
