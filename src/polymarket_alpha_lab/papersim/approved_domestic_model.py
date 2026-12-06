"""Read fixture-bound domestic forecasts carrying independent calendar and xG evidence."""

import re
from types import SimpleNamespace

from . import fixture_predictions as reports, soccer_model, xg
from .football_admission.calendar import COMPETITIONS, MODEL_AGE
from .football_evidence import public_data as feed
from .pipeline import MODEL_VERSION_SOCCER


PREFIX = "sports/approved-domestic-model/v1/"
FORMAT = "approved-domestic-model/v1"
CALENDAR_PREFIX = "sports/approved-calendar/v1/"
SEASONS = {"bun": ("bl1", 4937), "ere": ("ERE", 6027)}
SHA = re.compile(r"[0-9a-f]{64}")
ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError)


def _require(value):
    if not value:
        raise ValueError("unverified_domestic_model")


def _identity(doc, fixture):
    info = fixture.get("info", fixture)
    return (doc["fixture_id"] == fixture["id"] and type(doc["revision"]) is int and doc["revision"] == fixture["revision"]
            and reports._time(doc["kickoff"]) == reports._time(fixture["kickoff"]) and doc["league"] in SEASONS
            and all(doc[k] == info[k] for k in ("league", "home", "away"))
            and fixture.get("fixture_state", info.get("state", "scheduled")) == "scheduled")


def _digest_verified(doc, *, publication=False):
    omitted = {"sha256", "recorded_at"} if publication else {"sha256"}
    return reports._digest({k:v for k,v in doc.items() if k not in omitted}) == doc["sha256"]


def history_key(fixture, digest):
    return f"{reports.PREFIX}history/{fixture['id']}/{fixture['revision']}/{digest}"


def _clock(receipt, league, evaluated):
    shortcut, number = SEASONS[league]
    route = f"getmatchdata/{shortcut.lower()}/2026"
    dataset = "peer-openligadb-eleven-calendar"
    requested, headers, received, published = (reports._time(receipt[k]) for k in
        ("http_requested_at", "http_headers_received_at", "http_received_at", "center_published_at"))
    attested = reports._time(receipt.get("http_evidence_center_published_at", receipt["center_published_at"]))
    if "http_evidence_center_published_at" in receipt:
        _require(SHA.fullmatch(receipt["http_evidence_manifest_sha256"]) and receipt["http_evidence_version"]
                 and type(receipt["http_evidence_batch_id"]) is int and receipt["http_evidence_batch_id"] >= receipt["batch_id"])
    _require(receipt["source_competition"] == {"league":league, "shortcut":shortcut, "league_id":number, "season":2026}
             and receipt["dataset"] == dataset and receipt.get("http_evidence_dataset", dataset) == dataset
             and receipt["source_url"] == "https://api.openligadb.de/"+route
             and receipt["path"] == f"versions/{receipt['sha256']}/{route}.json"
             and all(SHA.fullmatch(receipt[k]) for k in ("manifest_sha256", "sha256", "http_receipt_sha256"))
             and re.fullmatch(r"pm861-http-observation-v1:[0-9a-f]{64}", receipt["http_event_receipt_id"])
             and type(receipt["bytes"]) is int and receipt["bytes"] > 0 and type(receipt["batch_id"]) is int
             and receipt["batch_id"] > 0 and type(receipt["http_status"]) is int and receipt["http_status"] == 200
             and requested <= headers <= received <= attested <= evaluated and published <= attested)
    return received


def bound_model(document, fixture, now):
    """Return a normal forecast while its original source clocks and fixture identity still qualify."""
    try:
        _require(document["format"] == FORMAT and _identity(document, fixture) and _digest_verified(document))
        league = document["league"]
        at, use, kickoff = map(reports._time, (document["evaluated_at"], now, document["kickoff"]))
        source = document["calendar_source"]
        current, prior = document["calendar_receipt"], document["previous_calendar_receipt"]
        received, older = _clock(current, league, at), _clock(prior, league, at)
        until = min(kickoff, received + MODEL_AGE)
        _require(older < received <= at <= use < kickoff and use <= until == reports._time(document["valid_until"])
                 and source["state"] == "fresh" and source["identity"] == "same_home_away" and source["clock"] == "exact"
                 and reports._time(source["kickoff_utc"]) == kickoff and source["unplayed"] is True
                 and source["reschedule"] == "unchanged" and source["reasons"] == []
                 and (source["receipt"], source["previous_receipt"]) == (current, prior)
                 and current["http_event_receipt_id"] != prior["http_event_receipt_id"])
        published = document["xg_publication"]
        model, = published["forecast"]["models"]
        basis = "verified_domestic_team_model"
        _require(_identity(published, fixture) and _digest_verified(published, publication=True)
                 and published["sha256"] == document["xg_publication_sha256"]
                 and published["recorded_at"] == document["xg_known_by"] and reports._time(published["recorded_at"]) <= at
                 and model == document["model"] and model["model_version"] == MODEL_VERSION_SOCCER
                 and model["basis"] == published["forecast"]["basis"] == "archived_team_model"
                 and model["observed_at"] == document["xg_calendar_at"]
                 and reports._time(model["observed_at"]) <= reports._time(published["recorded_at"])
                 and model["sha256"] == document["input_sha256"] == reports._digest(document["model_inputs"])
                 and model["archive"]["match_id"] == document["fotmob_match_id"] == document["model_inputs"]["fixture_id"]
                 and model["archive"]["team_ids"] == [document["fotmob_home_id"], document["fotmob_away_id"]]
                 and reports._time(document["model_inputs"]["kickoff"]) == kickoff
                 and document["fotmob_league_id"] == str(COMPETITIONS[league].fotmob_id)
                 and set(model["probabilities"]) == set(model["variant_probabilities"]) ==
                     {"home", "draw", "away", "over_2_5", "under_2_5"}
                 and all(len(vals) == 10 for vals in model["variant_probabilities"].values()))
        lineage = {k:document[k] for k in ("input_sha256", "xg_publication_sha256", "xg_known_by", "xg_calendar_at",
                                          "calendar_sha256", "calendar_receipt", "previous_calendar_receipt")}
        lineage["model_receipt_sha256"] = document["sha256"]
        identity = {k:document[k] for k in ("fotmob_match_id", "fotmob_home_id", "fotmob_away_id", "fotmob_league_id")}
        result = {**model, "basis":basis, "observed_at":received.isoformat(), "valid_until":until.isoformat(),
                  "xg_known_by":document["xg_known_by"], "xg_calendar_at":document["xg_calendar_at"], "lineage":lineage}
        return {**identity, "basis":basis, "model_version":MODEL_VERSION_SOCCER, "observed_at":result["observed_at"],
                "valid_until":result["valid_until"], "xg_known_by":result["xg_known_by"], "xg_calendar_at":result["xg_calendar_at"],
                "input_sha256":document["input_sha256"],
                "probabilities":result["probabilities"], "models":[result], "reason":"", "reason_code":"",
                "report_only":True, "lineage":lineage}
    except ERRORS:
        return None


def _read_verified(connection, fixture, now):
    try:
        if fixture.get("info", fixture).get("league") not in SEASONS:
            return None
        suffix = f"fixture/{fixture['id']}/{fixture['revision']}"
        row = connection.execute("""
            SELECT t.payload AS model,h.payload AS original,x.payload AS xg,c.payload AS calendar,ch.payload AS calendar_original,
                   f.id,f.revision,f.kickoff,f.fixture_state,f.info->>'home' AS home,f.info->>'away' AS away,f.info->>'league' AS league
              FROM football_notify.source_cache t JOIN football_notify.fixture f ON f.id=%s
              JOIN football_notify.source_cache h ON h.cache_key=%s || (t.payload->>'sha256')
              JOIN football_notify.source_cache x ON x.cache_key=%s || (t.payload->>'xg_publication_sha256')
              JOIN football_notify.source_cache c ON c.cache_key=%s
              JOIN football_notify.source_cache ch ON ch.cache_key=%s || (t.payload->>'calendar_sha256')
             WHERE t.cache_key=%s
            """, (fixture["id"], PREFIX+"receipt/", history_key(fixture, ""), CALENDAR_PREFIX+suffix,
                  CALENDAR_PREFIX+"receipt/", PREFIX+suffix)).fetchone()
        if not row or not _identity(row["model"], fixture) or not _identity(row["model"], row):
            return None
        doc = row["model"]
        forecast = bound_model(doc, fixture, now)
        if forecast is None:
            return None
        calendar = row["calendar"]
        if (row["original"] != doc or row["xg"] != doc["xg_publication"] or row["calendar_original"] != calendar
                or not reports._time(calendar["evaluated_at"]) <= reports._time(doc["evaluated_at"]) <= reports._time(now)
                or not _digest_verified(calendar) or not _identity(calendar, fixture) or calendar["sha256"] != doc["calendar_sha256"]):
            return None
        source = calendar["sources"]["openligadb"]
        if any(source.get(k) != doc["calendar_source"].get(k) for k in
               ("receipt", "previous_receipt", "state", "identity", "clock", "unplayed", "kickoff_utc", "reschedule", "reasons")):
            return None
        return forecast, doc
    except ERRORS:
        return None


def read_model(connection, fixture, now):
    """Reconcile the private pointer and return the lightweight forecast for reporting."""
    result = _read_verified(connection, fixture, now)
    return result[0] if result else None


def _projection(forecast, document, now):
    from .football_evidence.clubs import _season

    inputs = document["model_inputs"]
    year = str(_season(reports._time(inputs["kickoff"])))
    league = COMPETITIONS[document["league"]].model_league
    home, away = forecast["fotmob_home_id"], forecast["fotmob_away_id"]
    variants = soccer_model.fixture_variants(inputs["snapshot"], home, league, away, league, season=year)
    if not variants or len(variants) != 10:
        return None
    forms = [xg.recent_form(inputs["snapshot"], team, season=year) for team in (home, away)]
    complete = all(form and form.games == 5 for form in forms)
    hits = [form.over_2_5_hits for form in forms] if complete else None
    model = {"fixture_id":inputs["fixture_id"], "team_ids":[home,away], "league":league, "season":year,
             "kickoff":inputs["kickoff"], "observed_at":forecast["observed_at"], "valid_until":forecast["valid_until"],
             "sha256":forecast["input_sha256"], "variant_names":[v.spec.name for v in variants],
             "lambdas":[list(v.lambdas) for v in variants], "over_2_5_hits":sum(hits) if hits is not None else None,
             "team_over_2_5_hits":hits, "xg_known_by":forecast["xg_known_by"], "xg_calendar_at":forecast["xg_calendar_at"],
             "lineage":forecast["lineage"]}
    packet = {"fixture_id":inputs["fixture_id"], "kickoff":inputs["kickoff"], "fotmob_home_id":home, "fotmob_away_id":away,
              "model":model}
    result = feed._model_projection(packet, reports._time(now))
    if result is None:
        return None
    for name, kind, line, side in (("home","match_winner",None,"home"), ("draw","match_winner",None,"draw"),
            ("away","match_winner",None,"away"), ("over_2_5","total",2.5,"over"), ("under_2_5","total",2.5,"under")):
        quote = feed._model_quote(SimpleNamespace(kind=kind, line=line, team_side=None), SimpleNamespace(side=side), result[1])
        if (list(quote["qs_variants"]) != forecast["models"][0]["variant_probabilities"][name]
                or quote["model_median"] != forecast["probabilities"][name]):
            return None
    return result


def read_projection(connection, fixture, now):
    """Return (forecast, native projection) after recomputing the ten variants and both teams' recent form."""
    verified = _read_verified(connection, fixture, now)
    if not verified:
        return None
    try:
        projection = _projection(*verified, now)
    except (*ERRORS, ArithmeticError):
        return None
    return (verified[0], projection) if projection is not None else None
