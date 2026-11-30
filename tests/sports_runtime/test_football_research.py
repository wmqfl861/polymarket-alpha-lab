from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
import copy
import unittest

from polymarket_alpha_lab.papersim.football_admission import registry
from polymarket_alpha_lab.papersim.football_evidence import research as evidence
from polymarket_alpha_lab.papersim.football_study import research


def first_forecast(*args):
    return next(iter(evidence.available_forecasts(*args)), None)


AS_OF = datetime(2026, 11, 22, 15, tzinfo=UTC)
KICKOFF = datetime(2026, 11, 22, 21, 30, tzinfo=UTC)
FIXTURE = {
    "id": "gamma:bra:90104950", "league": "bra", "state": "scheduled",
    "kickoff": research.utc_iso(KICKOFF), "home": "Fluminense FC", "away": "Mirassol FC",
}


def forecast_cache():
    block = {
        "calendar_at": research.utc_iso(AS_OF), "sha256": "a" * 64,
        "source": "https://www.fotmob.com/api/data/leagues?id=268&season=2026",
        "matches": [["5103714", FIXTURE["kickoff"], "9863", "975619", "fluminense", "mirassol"]],
        "results": [
            ["5103700", "2026-11-19T20:00:00Z", "fluminense", "mirassol", 0, 2],
            ["5103701", "2026-11-21T20:00:00Z", "fluminense", "mirassol", 88, 0],
        ],
    }
    return {"research": {"version": 1, "seasons": {"bra:2026": block}}}


class ResearchTest(unittest.TestCase):
    def test_archive_scopes_are_exact(self):
        scopes = tuple(registry.registered_scopes())
        self.assertEqual(len(scopes), 30)
        self.assertIn(("bra", "total", 3.5, None), scopes)
        self.assertIn(("col2", "total", 2.5, None), scopes)
        self.assertIn(("uzb1", "match_winner", None, None), scopes)
        self.assertNotIn(("col", "total", 2.5, None), scopes)
        self.assertTrue(research._in_scope("aseanc", "Group Stage - Round 1"))
        self.assertFalse(research._in_scope("aseanc", "Quarter-finals"))
        self.assertFalse(research._in_scope("col2", "Clausura - Final"))
        evidence = registry.historical_evidence("bra", "total", 3.5)
        self.assertEqual(evidence["original_finalist"]["n"], 341)

    def test_two_day_delay_matches_archive(self):
        day = date(2026, 11, 22)
        older = research.Match("old", day - timedelta(days=2), "home", "away", 1, 2)
        yesterday = research.Match("yesterday", day - timedelta(days=1), "home", "away", 20, 10)
        same_day = research.Match("same_day", day, "home", "away", 7, 0)
        later = research.Match("later", day + timedelta(days=1), "home", "away", 13, 13)
        all_games = [older, yesterday, same_day, later]
        available = research.Ratings([older], 300, older.day)
        future = research.Ratings(all_games, 300, older.day)
        for x in (available, future):
            x.advance(day)
        self.assertEqual(available.state("home", "away"), future.state("home", "away"))
        future.advance(day + timedelta(days=1))
        self.assertNotEqual(available.state("home", "away"), future.state("home", "away"))

    def test_prematch_forecast_is_replayable_and_source_pinned(self):
        raw = forecast_cache()
        forecast = first_forecast(FIXTURE, AS_OF, raw)
        self.assertIsNotNone(forecast)
        self.assertEqual(forecast.model_version, registry.model_version("bra"))
        self.assertEqual(forecast.evidence["last_result_day"], "2026-11-19")
        self.assertEqual(forecast.evidence["history_count"], len(registry._archive().matches["bra"]) + 1)
        self.assertEqual(forecast.fixture["fixture_id"], "5103714")
        self.assertEqual(forecast.fixture["fotmob_league_id"], "268")
        key = SimpleNamespace(kind="total", line=3.5, team_side=None)
        over, under = (SimpleNamespace(side=s) for s in ("over", "under"))
        quote = forecast.market_quote(key, over)
        self.assertEqual(len(quote["qs_variants"]), 10)
        self.assertEqual(len(set(quote["qs_variants"])), 10)
        self.assertAlmostEqual(sum(p for p in (quote["model_median"], forecast.market_quote(key, under)["model_median"])), 1)
        self.assertEqual(len(forecast.baseline_quote(key, over)["qs_variants"]), 1)
        self.assertEqual(evidence.from_fixture(forecast.fixture, AS_OF).market_quote(key, over), quote)
        self.assertIsNone(evidence.from_fixture(forecast.fixture, AS_OF + timedelta(minutes=26)))
        self.assertIsNone(evidence.from_fixture(forecast.fixture | {"home": "São Paulo"}, AS_OF))
        tampered = copy.deepcopy(forecast.fixture)
        tampered["research"]["variant_rates"]["ou3.5"][0][0] += .1
        self.assertIsNone(evidence.from_fixture(tampered, AS_OF))
        self.assertIsNone(forecast.market_quote(SimpleNamespace(kind="total", line=0.5), over))
        self.assertIsNone(forecast.market_quote(SimpleNamespace(kind="btts", line=None), over))

    def test_research_requires_fresh_unique_calendar(self):
        raw = forecast_cache()
        self.assertIsNone(first_forecast(FIXTURE, AS_OF - timedelta(seconds=1), raw))
        self.assertIsNone(first_forecast(FIXTURE, AS_OF + timedelta(minutes=11), raw))
        self.assertIsNone(first_forecast(FIXTURE | {"kickoff": "2026-11-22T21:31:00Z"}, AS_OF, raw))
        saved = raw["research"]["seasons"]["bra:2026"]
        saved["matches"].append(["1234", *saved["matches"][0][1:]])
        self.assertIsNone(first_forecast(FIXTURE, AS_OF, raw))

    def test_bookmaker_scope_and_market_time(self):
        price = {"kickoff": "2026-11-22T21:00:00Z", "prices": {"ou3.5": {
            "valid": [[2.0, "2026-11-22T20:00:00Z"], [2.0, "2026-11-22T20:00:00Z"]],
            "at_kickoff": [[2.0, "2026-11-22T21:00:00Z"], [2.0, "2026-11-22T21:00:00Z"]],
            "stale": [[2.2, "2026-11-21T20:59:00Z"], [1.5, "2026-11-21T20:59:00Z"]],
            "one_side": [[2.2, "2026-11-22T20:00:00Z"]],
        }}}
        day = date(2026, 11, 22)
        self.assertEqual(research._bookmaker_consensus(price, "ou3.5", day), (.5, .5))
        self.assertIsNone(research._bookmaker_consensus(price, "ou2.5", day))
        self.assertIsNone(research._bookmaker_consensus(price, "ou3.5", day - timedelta(days=1)))

    def test_forward_match_requires_full_concordant_scope(self):
        group = {
            "fixture_id": "5103714", "fixture_key": FIXTURE["id"], "league": "bra", "fixture_revision": 1,
            "market_id": "100", "market_kind": "total", "line": 3.5, "kickoff": KICKOFF,
            "observed_at": KICKOFF - timedelta(minutes=25), "book_observed_at": KICKOFF - timedelta(minutes=26),
            "home_goals": 2, "away_goals": 2,
        }
        over = group | {"side": "over", "market_price": .41, "won": True}
        under = group | {"side": "under", "market_price": .59, "won": False}
        exact = research._forward_consensus([over, under])
        self.assertEqual(exact["bra", "fotmob:5103714", "ou3.5"], (KICKOFF.date(), (2, 2), (.41, .59)))
        for invalid in ([over], [over, under | {"market_id": "99"}], [over, under | {"fixture_revision": 2}],
                        [over, under | {"won": True}], [over, under | {"market_price": .7}, under]):
            self.assertEqual(research._forward_consensus(invalid), {})

    def test_actual_archival_replay_separates_baseline_and_challenger(self):
        report, cache = research.optimize(AS_OF, {}, use_network=False)
        bra = report["leagues"]["bra"]
        active = bra["active"]["ou3.5"]
        challenger = bra["challenger"]["ou3.5"]
        assert active["prematch_market"]["matches"] == 341
        assert challenger["prematch_market"]["matches"] == 164
        assert bra["active_version"] != bra["challenger_version"]
        assert active["polymarket_prematch"]["matches"] == 0
        assert active["unmatched_market"] == 1
        assert active["outcomes"]["over"]["prematch_market"]["outcome_count"] == 87
        interval = active["prematch_market"]["gain"]["candidate_vs_market"]["brier_ci95"]
        assert interval[0] < 0 < interval[1]
        assert research.optimize(AS_OF + timedelta(hours=1), cache, use_network=False)[0] == report
        cache["research"]["seasons"] = forecast_cache()["research"]["seasons"]
        assert len(evidence.available_forecasts(FIXTURE, AS_OF, cache)) == 1
        after = research.stamp(report["generated_at"]) + timedelta(seconds=1)
        archived, trained = evidence.available_forecasts(FIXTURE, after, cache)
        assert archived.model_version == bra["active_version"]
        assert trained.model_version == bra["challenger_version"]
        assert trained.evidence["registered_at"] == cache["research"]["model_registry"][trained.model_version]["registered_at"]
        restored = evidence.from_fixture(trained.fixture, after, version=trained.model_version)
        assert restored.model_version == trained.model_version
        market = SimpleNamespace(kind="total", line=3.5, team_side=None)
        option = SimpleNamespace(side="over")
        assert restored.market_quote(market, option) == trained.market_quote(market, option)
        assert trained.market_quote(market, option) != archived.market_quote(market, option)
        assert trained.baseline_quote(market, option) == archived.baseline_quote(market, option)
        assert [entry.model_version for entry in evidence.available_forecasts(trained.fixture, after)] == [
            archived.model_version, trained.model_version,
        ]
        changed = copy.deepcopy(trained.fixture)
        changed["research"]["challengers"][trained.model_version]["spec"]["variant_parameters"]["ou3.5"][0]["rho"] = -.16
        assert evidence.from_fixture(changed, after, version=trained.model_version) is None


if __name__ == "__main__":
    unittest.main()
