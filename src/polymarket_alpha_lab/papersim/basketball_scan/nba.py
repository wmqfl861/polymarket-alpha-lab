"""Registered basketball scan routines from basketball_nba_ratings."""
from __future__ import annotations
from ..basketball_study.nba_ratings import VARIANTS, cutoff_for, fit, prior_finals


VARIANT_NAMES = tuple(f"strength-{shift:+d}-dispersion-{width}" for shift, width, _ in VARIANTS)
