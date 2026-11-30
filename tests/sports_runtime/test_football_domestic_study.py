from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from polymarket_alpha_lab.papersim.football_study import domestic as study


NOW = datetime(2026, 11, 22, 15, tzinfo=UTC)


def epl_fixture_cache():
    spec = study.model.COMPETITIONS["epl"]
    info = {"calendar_sha256": "a" * 64, "calendar_at": study.utc_iso(NOW - timedelta(minutes=3)),
            "source": study.model._calendar_url(spec, 2026), "calendar": {}, "results": {},
            "seed_sha256": None}
    for round_number in range(1, 4):
        kickoff = datetime(2026, 8, round_number * 7, 19, tzinfo=UTC)
        for n in range(10):
            match_id = f"{round_number}{n:02}"
            info["calendar"][match_id] = {
                "round": round_number, "kickoff": study.utc_iso(kickoff + timedelta(minutes=n)),
                "home_id": str(100 + n * 2), "away_id": str(101 + n * 2),
                "state": "finished", "score": [2, 1], "home": f"Team {n*2}", "away": f"Team {n*2+1}",
            }
            info["results"][match_id] = [2.0, 1.0, 2, 1]
    return {"version": 1, "seasons": {"epl:2026": info}}


class DomesticStudyTest(TestCase):
    def test_replays_real_procedure_and_distinguishes_prior_coverage(self):
        report = study.run_daily(NOW, epl_fixture_cache(), seed_paths=())
        self.assertEqual(report["protocol"]["half_life_days"], [60.0, 120.0, 240.0])
        self.assertEqual(set(report["leagues"]), set(study.model.COMPETITIONS))
        epl = report["leagues"]["epl"]
        self.assertEqual(epl["eligible_matchweeks"], 1)
        self.assertEqual(epl["inputs"]["2025"]["status"], "calendar_missing")
        self.assertEqual(epl["retrospective"]["forecast_count"], 10)
        self.assertEqual(epl["retrospective"]["summary"]["models"]["production10"]["n_fixtures"], 0)
        selection = epl["retrospective"]["fold_selections"][0]
        self.assertEqual(selection["matchweek"], 3)
        self.assertEqual(selection["status"], "fixed_predeclared_fallback_insufficient_inner_folds")
        self.assertEqual(selection["spec"]["half_life_days"], 120)
        self.assertEqual(selection["spec"]["team_prior_matches"], 8)
        self.assertEqual(epl["prospective"]["full_candidate_shadow_matchweeks"], 0)
        with patch.object(study, "_retrospective", side_effect=AssertionError("inputs unchanged")):
            again = study.run_daily(NOW + timedelta(days=1), epl_fixture_cache(), previous=report, seed_paths=())
        self.assertEqual(again["leagues"]["epl"]["selection_status"], "unchanged_inputs")
        self.assertEqual(again["leagues"]["epl"]["retrospective"], epl["retrospective"])

    def test_missing_result_earlier_round_blocks_outer_fold(self):
        cache = epl_fixture_cache()
        cache["seasons"]["epl:2026"]["results"].pop("100")
        audit, coverage = study._league_history("epl", 2026, NOW, cache, {})
        folds, skipped = study.dataset.build_folds(audit, league="EPL", season="2026")
        self.assertEqual(folds, ())
        self.assertEqual(skipped[0]["reason"], "prior_round_prefix_incomplete_at_cutoff")
        self.assertEqual(coverage["2026"]["missing_xg_by_round"], {"1": 1})

    def test_missing_actual_round_ids_or_seed_provenance_is_visible(self):
        cache = epl_fixture_cache()
        for fixture in cache["seasons"]["epl:2026"]["calendar"].values():
            fixture.pop("round")
        audit, coverage = study._league_history("epl", 2026, NOW, cache, {})
        self.assertEqual(audit.matches, ())
        self.assertEqual(coverage["2026"]["status"], "official_round_ids_missing")
        cache["seasons"]["epl:2026"]["seed_sha256"] = "b" * 64
        audit, coverage = study._league_history("epl", 2026, NOW, cache, {})
        self.assertEqual(audit.matches, ())
        self.assertEqual(coverage["2026"]["status"], "xg_seed_clock_provenance_unavailable")

    def test_market_replay_requires_same_line_and_regulation_score(self):
        at = "2026-11-22T17:00:00Z"
        day = study.stamp(at).astimezone(study.ARCHIVE_ZONE).date()
        predicted = [["101", at, 2, 2, "test-block", {
            "recalibrated": [(.5, .3, .2), {"1.5": .8, "2.5": .6, "3.5": .4}],
        }]]
        market = {("epl", "fotmob:101", "ou3.5"): (day, (2, 2), (.55, .45)),
                  ("epl", "fotmob:101", "ou2.5"): (day, (2, 1), (.55, .45))}
        scores = study._market_replay("epl", predicted, market)
        self.assertEqual(scores["ou3.5"]["paired_fixtures"], 1)
        self.assertAlmostEqual(scores["ou3.5"]["models"]["recalibrated"]["brier"], .36)
        self.assertEqual(scores["ou2.5"]["paired_fixtures"], 0)
