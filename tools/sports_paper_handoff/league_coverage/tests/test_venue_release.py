import os
from pathlib import Path
from shutil import copytree
import subprocess

from tools.sports_paper_handoff import verify_release as release


def test_withdrawn_coverage_installation_upgrades_and_rolls_back_without_mixing_generations(tmp_path):
    skills = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
    _, _, stages = release.staged_skills(tmp_path / "initial", skills)
    withdrawn = stages["candidate"]
    for patch in (release.RESEARCH_DISCOVERY_PATCH, release.PITCHAPI_FOCUS_PATCH, release.LINEUP_PAUSE_PATCH,
                  release.VERIFIED_MODEL_FOCUS_PATCH, release.CALENDAR_MODEL_REPORT_PATCH,
                  release.FOCUS_COMPETITION_PATCH, release.REPORT_COMPETITION_PATCH,
                  release.REPORT_AGE_PATCH, release.FOCUS_CLOCK_PATCH, release.REPORT_CLOCK_PATCH,
                  release.CALENDAR_FOCUS_PATCH, release.CALENDAR_REPORT_PATCH, release.COLLEGE_CONTRACT_PATCH,
                  release.WIRE_PATCH, release.COLLEGE_PATCH,
                  release.STUDY_PATCH, release.VENUE_PATCH):
        flags = ["--recount"] if patch == release.CALENDAR_MODEL_REPORT_PATCH else []
        subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", *flags, "--reverse", patch],
                       cwd=withdrawn / release.SPORTS.parent, check=True, capture_output=True)
    label, _, rebuilt = release.staged_skills(tmp_path / "rebuilt", withdrawn)
    assert "league-coverage" in label and label != "candidate"
    assert release.digest(withdrawn / release.VENUE_READER) == release.PINS[release.VENUE_READER][3]
    for kind, version in (("candidate", -1), ("baseline", 0)):
        for name, pins in release.PINS.items():
            assert release.digest(rebuilt[kind] / name) == pins[version]


def test_production_baed_and_withdrawn_7411_upgrade_and_rollback_to_exact_bytes(tmp_path):
    skills = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
    _, _, stages = release.staged_skills(tmp_path / "reference", skills)
    market = release.MARKET_ENTRY
    old = stages["formal_7411"]
    assert release.digest(old / release.VENUE_READER) == release.PINS[release.VENUE_READER][5]
    for name in release.WIRE_FILES:
        assert release.digest(old / name) == release.PINS[name][release.FORMAL_7411_REVISIONS[name]]
    before_verified_model = copytree(stages["candidate"], tmp_path / "competition_release")
    for patch in (release.RESEARCH_DISCOVERY_PATCH, release.PITCHAPI_FOCUS_PATCH, release.LINEUP_PAUSE_PATCH,
                  release.VERIFIED_MODEL_FOCUS_PATCH, release.CALENDAR_MODEL_REPORT_PATCH):
        flags = ["--recount"] if patch == release.CALENDAR_MODEL_REPORT_PATCH else []
        subprocess.run(["git", "apply", "--no-index", *flags, "--reverse", patch],
                       cwd=before_verified_model / release.SPORTS.parent, check=True, capture_output=True)
    before_competitions = copytree(before_verified_model, tmp_path / "body_age_release")
    for patch in (release.FOCUS_COMPETITION_PATCH, release.REPORT_COMPETITION_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--reverse", patch], cwd=before_competitions / release.SPORTS.parent,
                       check=True, capture_output=True)
    before_age = copytree(before_competitions, tmp_path / "clock_only_release")
    subprocess.run(["git", "apply", "--no-index", "--reverse", release.REPORT_AGE_PATCH],
                   cwd=before_age / release.SPORTS.parent, check=True, capture_output=True)
    before_clocks = copytree(before_age, tmp_path / "previous_calendar_release")
    for patch in (release.FOCUS_CLOCK_PATCH, release.REPORT_CLOCK_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--reverse", patch], cwd=before_clocks / release.SPORTS.parent,
                       check=True, capture_output=True)
    before_calendar = copytree(before_clocks, tmp_path / "previous_ncaa_release")
    for patch in (release.CALENDAR_FOCUS_PATCH, release.CALENDAR_REPORT_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--reverse", patch], cwd=before_calendar / release.SPORTS.parent,
                       check=True, capture_output=True)
    previous = copytree(before_calendar, tmp_path / "previous_wire_release")
    subprocess.run(["git", "apply", "--no-index", "--reverse", release.COLLEGE_CONTRACT_PATCH],
                   cwd=previous / release.SPORTS.parent, check=True, capture_output=True)
    for label, incoming in (("formal_7411", old), ("before_contract_coverage", previous), ("before_calendar", before_calendar),
                            ("before_clocks", before_clocks), ("before_age", before_age),
                            ("before_competitions", before_competitions), ("before_verified_model", before_verified_model),
                            ("candidate", stages["candidate"]), ("baed", old)):
        if label == "baed":
            for patch in (release.FORMAL_BOOK_PATCH, release.STUDY_PATCH, release.COLLEGE_PATCH):
                subprocess.run(["git", "apply", "--no-index", "--reverse", patch], cwd=old / release.SPORTS.parent,
                               check=True, capture_output=True)
            assert release.digest(old / market) == release.PINS[market][1]
        version, _, rebuilt = release.staged_skills(tmp_path / label, incoming)
        if label == "candidate":
            assert version == "candidate"
        elif label == "before_contract_coverage":
            assert "formal-wire-members" in version and "college-contract-coverage" not in version
            assert release.digest(incoming / release.VENUE_READER) == release.PINS[release.VENUE_READER][5]
        elif label == "before_calendar":
            assert "college-contract-coverage" in version and "approved-calendar" not in version
        elif label == "before_clocks":
            assert "approved-calendar-focus" in version and version != "candidate"
            assert release.digest(incoming / release.DAILY) == release.PINS[release.DAILY][2]
            assert release.digest(incoming / release.STUDY_READER) == release.PINS[release.STUDY_READER][5]
        elif label == "before_age":
            assert version != "candidate"
            assert release.digest(incoming / release.DAILY) == release.PINS[release.DAILY][3]
        elif label == "before_competitions":
            assert version != "candidate" and "calendar-competitions" not in version
            assert release.digest(incoming / release.DAILY) == release.PINS[release.DAILY][4]
            assert release.digest(incoming / release.STUDY_READER) == release.PINS[release.STUDY_READER][6]
        elif label == "before_verified_model":
            assert version != "candidate" and "calendar-competitions" in version
            assert release.digest(incoming / release.STUDY_READER) == release.PINS[release.STUDY_READER][7]
        else:
            assert version != "candidate" and "formal-wire-members" not in version
        assert release.digest(rebuilt["formal_7411"] / release.VENUE_READER) == release.PINS[release.VENUE_READER][5]
        for name, version in ((release.STUDY_READER, 4), (release.DAILY, 1)):
            assert release.digest(rebuilt["formal_7411"] / name) == release.PINS[name][version]
        for name, pins in release.PINS.items():
            assert release.digest(rebuilt["baseline"] / name) == pins[0]
            assert release.digest(rebuilt["candidate"] / name) == pins[-1]
            assert release.digest(rebuilt["rollback_baed"] / name) == release.digest(stages["rollback_baed"] / name)
            if label == "baed":
                assert release.digest(rebuilt["rollback_baed"] / name) == release.digest(incoming / name)
        assert release.digest(rebuilt["focus"] / market) == release.digest(incoming / market)
