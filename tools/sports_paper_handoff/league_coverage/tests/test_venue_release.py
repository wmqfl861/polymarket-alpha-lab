import os
from pathlib import Path
import subprocess

from tools.sports_paper_handoff import verify_release as release


def test_withdrawn_coverage_installation_upgrades_and_rolls_back_without_mixing_generations(tmp_path):
    skills = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
    _, _, stages = release.staged_skills(tmp_path / "initial", skills)
    withdrawn = stages["candidate"]
    for patch in (release.WIRE_PATCH, release.COLLEGE_PATCH, release.STUDY_PATCH, release.VENUE_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "--reverse", patch],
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
    for name in release.WIRE_FILES:
        assert release.digest(old / name) == release.PINS[name][-2]
    for label in ("formal_7411", "candidate", "baed"):
        if label == "baed":
            for patch in (release.FORMAL_BOOK_PATCH, release.STUDY_PATCH, release.COLLEGE_PATCH):
                subprocess.run(["git", "apply", "--no-index", "--reverse", patch], cwd=old / release.SPORTS.parent,
                               check=True, capture_output=True)
            assert release.digest(old / market) == release.PINS[market][1]
        incoming = old if label == "baed" else stages[label]
        version, _, rebuilt = release.staged_skills(tmp_path / label, incoming)
        if label == "candidate":
            assert version == "candidate"
        else:
            assert version != "candidate" and "formal-wire-members" not in version
        for name, pins in release.PINS.items():
            assert release.digest(rebuilt["baseline"] / name) == pins[0]
            assert release.digest(rebuilt["candidate"] / name) == pins[-1]
            assert release.digest(rebuilt["rollback_baed"] / name) == release.digest(stages["rollback_baed"] / name)
            if label == "baed":
                assert release.digest(rebuilt["rollback_baed"] / name) == release.digest(incoming / name)
        assert release.digest(rebuilt["focus"] / market) == release.digest(incoming / market)
