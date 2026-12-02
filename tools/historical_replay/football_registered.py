"""Score the five registered non-European research competitions without retuning."""

from datetime import date

import football_research as study
import football_store as store

from tools.historical_replay.football_registered_inputs import history_for_clock


def replay(now, history_digests, *, training=None):
    with store.connect(read_only=True) as connection, connection.transaction():
        connection.execute("set transaction isolation level repeatable read, read only")

        readback = store.db_now(connection)
        data = connection.execute(
            "select payload->'research' scope from source_cache where cache_key='research/1'"
        ).fetchone()["scope"]
        prior = connection.execute(
            "select report from football_learning_study where (report->>'generated_at')::timestamptz <= %s order by study_day desc limit 1",
            (now,),
        ).fetchone()["report"]
        market = study._forward_consensus(study._forward_market_rows(connection, now))
    archive = study._archive()
    result = {
        "read_at_utc": now.isoformat(),
        "previous_daily_read_at_utc": prior["generated_at"],
        "cohorts": {
            "all_results": "Chronological scores; fixed two-calendar-day delay.",
            "prematch_market": "Same-match, same-line de-vigged bookmaker prices.",
            "polymarket_prematch": "Complete contemporaneous two-way CLOB midpoints. Historical model comparison only.",
        },
        "leagues": {},
    }
    for league in sorted(study.COMPETITIONS):
        registered_games = training.model_matches(study, league) if training is not None else None
        for clock in (now, readback):
            candidates = history_for_clock(study, archive, league, data, clock, registered_games)
            day_limit = now.astimezone(study.ARCHIVE_ZONE).date() - study.DAY
            games = tuple(row for row in candidates if row.day < day_limit)
            actual_digest = study.document_digest(study._training_records(games))
            if actual_digest == history_digests[league]:
                break
        else:
            raise ValueError("Registered match history unavailable for " + league)
        old = prior["leagues"][league]
        active = archive.models[league]
        candidate = study._restore_model(
            league,
            old["challenger_spec"],
            date.fromisoformat(old["challenger_spec"]["holdout_start"]),
        )
        assert candidate and candidate.version == old["challenger_version"]
        assert active.version == old["active_version"]
        assert len({(g.day, g.home, g.away) for g in games}) == len(games)
        summary = {
            "history_matches": len(games),
            "last_history_result": games[-1].day.isoformat(),
            "history_sha256": study.document_digest(study._training_records(games)),
            "models": {},
        }
        for label, version, reference in [
            ("active", active, None),
            ("challenger", candidate, active),
        ]:
            full = study._score_comparison(
                league, games, version, reference, archive, market
            )
            out = {
                "version": version.version,
                "holdout_start": version.holdout_start.isoformat(),
                "previous_study_holdout_fixtures": old[label]["1x2"]["all_results"][
                    "matches"
                ],
                "groups": {},
            }
            for market_name, cohorts in sorted(full.items()):
                out["groups"][market_name] = {
                    key: {
                        k: v
                        for k, v in cohorts[key].items()
                        if k in ("matches", "first_date", "last_date", "models", "gain")
                    }
                    for key in ("all_results", "prematch_market", "polymarket_prematch")
                }
            summary["models"][label] = out
        result["leagues"][league] = summary
    return result
