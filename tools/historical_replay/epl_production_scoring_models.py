"""Use the existing WP-P4 inner selection, estimator and declared uncertainty envelope."""

from dataclasses import replace
from datetime import timedelta

from polymarket_alpha_lab.papersim.optimize import dataset
from polymarket_alpha_lab.papersim.optimize.families import soccer_recalib
from tools import wp_p4_walkforward as p4
from tools.historical_replay.epl_xg_asof import RESULT_LAG


def round_fold(audit, target, test, cutoff):
    train, groups = dataset.history_at(audit, 'EPL', target.season, cutoff,
                                       maximum_round=target.matchweek - 1,
                                       completion_lag_hours=RESULT_LAG.total_seconds() / 3600)
    late_groups = {(m.league, m.season, m.matchweek) for m in train
                   if m.available_at is not None and m.available_at >= cutoff}
    groups = groups - late_groups
    if any(('EPL', target.season, week) not in groups for week in range(1, target.matchweek)):
        return None
    train = tuple(m for m in train if (m.league, m.season, m.matchweek) in groups)
    return dataset.Fold('EPL', target.season, target.matchweek, cutoff, train, tuple(test), groups,
                        RESULT_LAG.total_seconds() / 3600)


class WalkForward:
    def __init__(self, audit, season):
        years = {season, str(int(season) - 1)}
        self.audit = replace(audit, matches=tuple(m for m in audit.matches if m.season in years),
                             schedule=tuple(s for s in audit.schedule if s.season in years))
        folds, _ = dataset.build_folds(self.audit, league='EPL', season=season,
                                       completion_lag_hours=RESULT_LAG.total_seconds() / 3600)
        self.inner = []
        for fold in folds:
            cutoff = min(m.kickoff for m in fold.test) - timedelta(hours=1)
            checked = round_fold(self.audit, fold.test[0], fold.test, cutoff)
            if checked is not None:
                self.inner.append(checked)
        self.grid_cache = {}
        self.last_key = None
        self.last_fit = None

    def predict(self, target):
        if target.matchweek is None:
            return {'status': 'missing_published_matchweek'}
        if target.matchweek < 3:
            return {'status': 'insufficient_completed_wp_p4_rounds'}
        cutoff = target.kickoff - timedelta(hours=1)
        key = (cutoff, target.matchweek)
        if self.last_key != key:
            fold = round_fold(self.audit, target, (target,), cutoff)
            self.last_fit = self.fit(fold) if fold is not None else None
            self.last_key = key
        if self.last_fit is None:
            return {'status': 'incomplete_wp_p4_prefix_at_cutoff'}
        estimators, selection, training = self.last_fit
        predictions = []
        for spec, fitted in estimators:
            p = soccer_recalib.SOCCER_RECALIB.predict(fitted, p4.model_fixture(target))
            if p is None:
                return {'status': 'wp_p4_prediction_refused', 'selection': selection}
            predictions.append({'params': dict(spec.params), 'winner': [p.home_win, p.draw, p.away_win],
                                'over_2_5': p.over_probability(2.5), 'lambdas': [p.lambda_home, p.lambda_away]})
        return {'status': 'available', 'selection': selection, 'training_fixtures': training,
                'winner': predictions[0]['winner'], 'over_2_5': predictions[0]['over_2_5'],
                'variants': predictions, 'lambdas': predictions[0]['lambdas']}

    def fit(self, fold):
        config, selection = p4.select_config(self.audit, fold, folds=self.inner, cache=self.grid_cache)
        center = soccer_recalib.spec_for_params({'half_life_days': config.half_life_days,
                                                 'team_prior_matches': config.team_prior_matches,
                                                 'completion_lag_hours': config.completion_lag_hours})
        history = dataset.to_model_history(fold)
        fits = [(spec, soccer_recalib.SOCCER_RECALIB.fit(history, spec, fold.cutoff))
                for spec in soccer_recalib.envelope_specs(center)]
        return fits, selection, len(fits[0][1].estimator.training_match_ids)
