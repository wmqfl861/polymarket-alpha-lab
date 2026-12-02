"""Read point-in-time football projections for reporting without acquiring new inputs."""
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlencode

from ..football_admission.calendar import COMPETITIONS, MODEL_AGE, _calendar_url
from ..football_evidence import public_data as feed
from ..football_evidence import research
from ..football_evidence.database import is_hex
from ..pipeline import MODEL_VERSION_SOCCER
from . import clubs


_MARKETS = (
    ("home", "match_winner", None, "home"),
    ("draw", "match_winner", None, "draw"),
    ("away", "match_winner", None, "away"),
    ("over_2_5", "total", 2.5, "over"),
    ("under_2_5", "total", 2.5, "under"),
)


def _missing(code, reason):
    return {"probabilities": {}, "models": [], "reason_code": code, "reason": reason}


def _prematch(info, as_of):
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        return _missing("invalid_as_of", "预测时刻缺少可核对的时区。")
    if not isinstance(info, dict) or info.get("sport", "football") not in ("football", "soccer"):
        return _missing("invalid_football_fixture", "缺少足球赛事资料。")
    if not isinstance(info.get("league"), str) or not info["league"]:
        return _missing("invalid_football_league", "赛程缺少可核对的联赛标识。")
    kickoff = feed.stamp(info.get("kickoff"))
    if kickoff is None or as_of >= kickoff or info.get("state") != "scheduled":
        return _missing("fixture_not_prematch", "赛事状态或开球时间无法证明仍在赛前。")
    return None


def _forecast_row(version, basis, evidence, quote):
    probabilities, variants = {}, {}
    for key, kind, line, side in _MARKETS:
        price = quote(SimpleNamespace(kind=kind, line=line, team_side=None), SimpleNamespace(side=side))
        probabilities[key] = price["model_median"]
        variants[key] = list(price["qs_variants"])
    return {"model_version": version, "basis": basis, "observed_at": evidence["observed_at"],
            "sha256": evidence["sha256"], "probabilities": probabilities, "variant_probabilities": variants}


def _result(models):
    first = models[0]
    return {"probabilities": first["probabilities"], "models": models, "basis": first["basis"],
            "model_version": first["model_version"], "reason": "", "reason_code": ""}


def _research_row(forecast, basis):
    evidence = forecast.evidence
    row = _forecast_row(forecast.model_version, basis, evidence, forecast.market_quote)
    row["role"] = "registered_challenger" if "registered_at" in evidence else "registered_reference"
    if "registered_at" in evidence:
        row["registered_at"] = evidence["registered_at"]
    return row


def _team_model(info, as_of, basis):
    data = feed.record(info.get("model"))
    if not data:
        return _missing("team_model_missing", "赛程尚未附上两队的现役模型输入。")
    competition = COMPETITIONS[info["league"]]
    identity = [feed.numeric_id(info.get(k)) for k in ("fixture_id", "fotmob_home_id", "fotmob_away_id")]
    if (not all(identity) or identity[1] == identity[2]
            or feed.numeric_id(info.get("fotmob_league_id")) != str(competition.fotmob_id)
            or data.get("league", competition.model_league) != competition.model_league):
        return _missing("team_model_identity", "赛程与模型所属联赛、比赛或主客队标识未核齐。")
    observed = feed.stamp(data.get("observed_at"))
    if observed is None or observed > as_of:
        return _missing("team_model_clock", "模型输入缺少有效的赛前观测时刻。")
    if as_of - observed > MODEL_AGE:
        return _missing("team_model_stale", "附着的现役模型输入超过有效期。")
    if not is_hex(data.get("sha256")):
        return _missing("team_model_digest", "模型输入缺少可核对的 SHA-256 摘要。")
    projected = feed._model_projection(info, as_of)
    if projected is None:
        return _missing("team_model_unverified", "附着模型的比赛身份或十变体参数未通过原有核验。")
    _, outputs, _ = projected
    return _result([_forecast_row(MODEL_VERSION_SOCCER, basis, data,
                                  lambda market, side: feed._model_quote(market, side, outputs))])


def football_predictions(info, *, as_of):
    """Return verified attached forecasts. Each probability is its own original variant median."""
    gap = _prematch(info, as_of)
    if gap:
        return gap
    league = info.get("league")
    if league in COMPETITIONS:
        return _team_model(info, as_of, "attached_team_model")
    if league not in research.COMPETITIONS:
        return _missing("model_not_registered", "该联赛没有已登记的现役或研究模型。")
    if not feed.record(info.get("research")):
        return _missing("research_forecast_missing", "该赛事未附上已登记的赛前研究预测。")
    try:
        forecasts = research.available_forecasts(info, as_of)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return _missing("research_forecast_unverified", "原研究预测的输入格式或摘要无效。")
    if not forecasts:
        return _missing("research_forecast_unverified", "所附研究预测的有效期、赛事身份、摘要或登记未通过核验。")
    return _result([_research_row(f, "registered_research_forecast") for f in forecasts])


def _archived_research(info, as_of):
    saved = feed.record(info.get("research"))
    rows = []
    for version, packet in [(None, saved), *feed.record(saved.get("challengers")).items()]:
        data = feed.record(packet)
        observed = feed.stamp(data.get("observed_at"))
        calendar = feed.stamp(data.get("calendar_observed_at"))
        if (calendar is None or observed is None or not calendar <= observed <= as_of
                or observed - calendar > research.CALENDAR_AGE
                or not all(is_hex(data.get(k)) for k in ("calendar_sha256", "history_sha256", "archive_history_sha256"))):
            continue
        try:
            forecast = research.from_fixture(info, observed, version=version)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        if (forecast is None or forecast.evidence["sha256"] != data.get("sha256")
                or forecast.model_observed_at != observed or version is not None and version != forecast.model_version):
            continue
        row = _research_row(forecast, "archived_registered_research_forecast")
        row["archive"] = {k:forecast.evidence.get(k) for k in ("calendar_observed_at", "calendar_sha256",
                                                               "history_sha256", "archive_history_sha256",
                                                               "history_count", "last_result_day")}
        rows.append(row)
    if not rows:
        return _missing("research_archive_unverified", "原始时刻未能核验该场的研究模型、赛历与登记。")
    return _result(rows) | {"report_only": True}


def cached_research_prediction(info, *, as_of, research_cache):
    """Replay registered score models from the complete research/1 payload at its calendar cutoff."""
    gap = _prematch(info, as_of)
    if gap:
        return gap
    league = info["league"]
    competition = research.COMPETITIONS.get(league)
    if competition is None:
        return _missing("research_league_unsupported", "该联赛没有登记这套赛果研究模型。")
    _, archive = research._cache(research_cache)
    seasons = archive["seasons"]
    kickoff = feed.stamp(info["kickoff"])
    season = research._season(league, kickoff.astimezone(research.ARCHIVE_ZONE).date())
    block = feed.record(seasons.get(f"{league}:{season}"))
    cutoff = feed.stamp(block.get("calendar_at"))
    if cutoff is None or not cutoff <= as_of < kickoff:
        return _missing("research_archive_clock", "归档赛历在预测截止时刻之前不可用。")
    for key, candidate in seasons.items():
        if not isinstance(key, str) or not key.startswith(league + ":"):
            continue
        candidate = feed.record(candidate)
        captured = feed.stamp(candidate.get("calendar_at"))
        if captured is None or captured > cutoff:
            continue
        query = urlencode({"id": competition.fotmob_id, "season": key.partition(":")[2]})
        if (candidate.get("source") != f"https://{feed.fotmob.HOST}/api/data/leagues?{query}"
                or not is_hex(candidate.get("sha256"))):
            return _missing("research_archive_source", "参与重建的联赛赛历来源或摘要不符。")
    aliases = [{research._team(league, info.get(side)), research._team(league, info.get(side + "_alias"))} - {""}
               for side in ("home", "away")]
    try:
        schedule = block["matches"]
        matched = [m for m in schedule if len(m) == 6 and feed.stamp(m[1]) == kickoff
                   and m[4] in aliases[0] and m[5] in aliases[1]]
        if len(matched) != 1:
            return _missing("research_archive_fixture_unmatched", "原赛历在已登记赛段内未能按开球和主客队唯一匹配。")
        mid, _, home, away, _, _ = matched[0]
        ids = {"fixture_id": mid, "fotmob_league_id": str(competition.fotmob_id),
               "fotmob_home_id": home, "fotmob_away_id": away}
        if (not all(feed.numeric_id(v) for v in ids.values()) or home == away
                or any(info.get(k) is not None and feed.numeric_id(info[k]) != v for k, v in ids.items())):
            return _missing("research_archive_identity", "归档比赛或双方球队的身份有冲突。")
        if any(set(m[2:4]).intersection((home, away)) and cutoff <= feed.stamp(m[1]) <= as_of
               for m in schedule if len(m) == 6):
            return _missing("research_archive_intervening_fixture", "该队在归档后已有另一场比赛到开球时间，赛果尚未核实。")
        forecasts = research._forecasts(info, cutoff, archive)
        if not forecasts:
            return _missing("research_archive_history", "已匹配赛程，归档的球队赛果或已登记参数不足。")
        result = _archived_research(forecasts[0].fixture, as_of)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return _missing("research_archive_invalid_inputs", "归档的比赛记录、赛果或登记参数不完整。")
    if not result["models"]:
        return result
    basis = "reconstructed_registered_research_forecast"
    for model in result["models"]:
        model["basis"] = basis
        model["archive"].update(match_id=mid, team_ids=[home, away])
    return result | {"basis": basis}


def archived_football_prediction(info, *, as_of, seasons):
    """Recover registered research evidence or rebuild a domestic model at its original cutoff."""
    gap = _prematch(info, as_of)
    if gap:
        return gap
    league = info.get("league")
    if league in research.COMPETITIONS:
        return _archived_research(info, as_of)
    if league not in COMPETITIONS:
        return _missing("archive_league_unsupported", "该联赛不在现役俱乐部 xG 模型的归档范围内。")
    kickoff = feed.stamp(info["kickoff"])
    year = clubs._season(kickoff)
    competition = COMPETITIONS[league]
    seasons = feed.record(seasons)
    blocks = [feed.record(seasons.get(f"{league}:{season}")) for season in (year - 1, year)]
    observed = []
    for block, season in zip(blocks, (year - 1, year), strict=True):
        recorded = feed.stamp(block.get("calendar_at"))
        if (not feed.record(block.get("calendar")) or not isinstance(block.get("results"), dict)
                or block.get("source") != _calendar_url(competition, season) or not is_hex(block.get("calendar_sha256"))):
            return _missing("archive_inputs_missing", "本季或上季的赛历、xG 原件、来源或摘要不齐。")
        if recorded is None or recorded > as_of or recorded >= kickoff:
            return _missing("archive_clock_invalid", "归档时间缺失或晚于本次预测可用时间。")
        observed.append(recorded)
    previous, current = blocks
    prior_at, cutoff = observed
    if prior_at > cutoff:
        return _missing("archive_previous_later_than_cutoff", "上季归档取得时间晚于本季模型输入截止时刻。")
    fixture = {"home_alias": "", "away_alias": ""} | info
    try:
        matched = clubs._match_fixture(fixture, current["calendar"])
        if matched is None:
            return _missing("archive_fixture_unmatched", "原赛历未能按同一开球时间和主客双方唯一匹配。")
        match_id, match = matched
        ids = {"fixture_id": match_id, "fotmob_home_id": match["home_id"], "fotmob_away_id": match["away_id"],
               "fotmob_league_id": str(competition.fotmob_id)}
        if (match["state"] != "scheduled" or not all(feed.numeric_id(v) for v in ids.values())
                or ids["fotmob_home_id"] == ids["fotmob_away_id"]
                or any(fixture.get(k) is not None and feed.numeric_id(fixture[k]) != v for k, v in ids.items())):
            return _missing("archive_fixture_conflict", "原赛历中的赛事状态、比赛或球队标识有冲突。")
        teams = {match["home_id"], match["away_id"]}
        for row in current["calendar"].values():
            if not teams.intersection((row["home_id"], row["away_id"])):
                continue
            starts = feed.stamp(row["kickoff"])
            if (starts <= as_of and row["state"] not in {"cancelled", "postponed", "awarded"}
                    and (starts >= cutoff or row["state"] != "finished")):
                return _missing("archive_intervening_fixture", "归档赛历中两队另有已到开球时间的比赛，结果或 xG 尚未核实。")
        for block, at in zip(blocks, observed, strict=True):
            finished = clubs._finished(block["calendar"], at)
            if block is previous and len(finished) != competition.matches_per_season:
                return _missing("archive_previous_season_incomplete", "上一完整赛季的已完赛样本数不足。")
            for key, row in finished.items():
                if block is previous or teams.intersection((row["home_id"], row["away_id"])):
                    if clubs._known_result(block["results"].get(key), row) is None:
                        return _missing("archive_unsigned_result", "所需历史比赛的原赛果或 xG 未能逐场核对。")
        fixture = fixture | ids
        model = clubs._fixture_model(fixture, match, (year, competition), current, previous, cutoff)
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return _missing("archive_invalid_inputs", "归档赛历、逐场赛果或 xG 字段不完整。")
    if model is None:
        return _missing("archive_incomplete_model", "已核对的归档资料不足以生成全部十个变体。")
    result = _team_model(fixture | {"model": model}, cutoff, "archived_team_model")
    if not result["models"]:
        return result
    result["models"][0]["archive"] = {
        "calendar_scope": "domestic_league_only", "current_calendar_at": current["calendar_at"],
        "current_calendar_sha256": current["calendar_sha256"], "prior_calendar_at": previous["calendar_at"],
        "prior_calendar_sha256": previous["calendar_sha256"], "history_count": model["history_count"],
        "match_id": match_id, "team_ids": model["team_ids"], "per_match_xg_receipt_times_available": False,
    }
    result["report_only"] = True
    return result
