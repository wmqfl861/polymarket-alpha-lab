"""Registered football study routines from football_daily."""

from __future__ import annotations
from datetime import timedelta


SCAN_HOURS = 72


def stage_windows(kickoff, watch, legacy_owner):
    advance_end = 90 if watch or legacy_owner else 15
    windows = [("advance", 180, advance_end)]
    if watch or legacy_owner:
        windows.extend((("t90", 90, 30), ("t30", 30, 0 if legacy_owner else 15)))
    windows.append(("safety", 15, 0))
    return [(stage, kickoff - timedelta(minutes=start), kickoff - timedelta(minutes=end)) for stage, start, end in windows]
