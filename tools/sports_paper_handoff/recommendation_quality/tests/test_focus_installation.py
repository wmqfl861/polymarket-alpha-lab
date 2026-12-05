import os
from pathlib import Path
from shutil import copyfile, copytree

import pytest

from tools.sports_paper_handoff import verify_release as release


def test_focus_release_rejects_partial_upgrades_and_can_run_with_either_market_discovery(tmp_path):
    skills = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
    _, _, staged = release.staged_skills(tmp_path / "reference", skills)
    installed = tmp_path / "installed"
    copytree(staged["baseline"], installed)
    # The current focus imports the calendar reader in the daily report. Install its paired transport scripts first.
    for name in (release.DAILY, release.LOCAL_DELIVERY):
        copyfile(staged["candidate"] / name, installed / name)
    for name in release.FOCUS_FILES:
        copyfile(staged["candidate"] / name, installed / name)
        if name != release.FOCUS_FILES[-1]:
            with pytest.raises(ValueError, match="partial recommendation quality"):
                release.staged_skills(tmp_path / "incomplete", installed)
    for baseline in (True, False):
        market = release.MARKET_ENTRY
        source = staged["baseline" if baseline else "candidate"] / market
        copyfile(source, installed / market)
        label, _, builds = release.staged_skills(tmp_path / ("old" if baseline else "new"), installed)
        assert "recommendation-quality" in label
        assert ("market-discovery" in label) == (not baseline)
        assert release.digest(builds["focus"] / market) == release.digest(source)
        for name in release.FOCUS_FILES:
            assert release.digest(builds["focus"] / name) == release.PINS[name][-1]
    for name in (release.DAILY, release.LOCAL_DELIVERY):
        copyfile(staged["baseline"] / name, installed / name)
    with pytest.raises(ValueError, match="calendar reader missing"):
        release.staged_skills(tmp_path / "missing_calendar_reader", installed)
