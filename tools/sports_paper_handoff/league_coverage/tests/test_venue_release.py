import os
from pathlib import Path
import subprocess

from tools.sports_paper_handoff import verify_release as release


def test_withdrawn_coverage_installation_upgrades_and_rolls_back_without_mixing_generations(tmp_path):
    skills = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
    _, _, stages = release.staged_skills(tmp_path / "initial", skills)
    withdrawn = stages["candidate"]
    for patch in (release.COLLEGE_PATCH, release.STUDY_PATCH, release.VENUE_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "--reverse", patch],
                       cwd=withdrawn / release.SPORTS.parent, check=True, capture_output=True)
    label, _, rebuilt = release.staged_skills(tmp_path / "rebuilt", withdrawn)
    assert "league-coverage" in label and label != "candidate"
    assert release.digest(withdrawn / release.VENUE_READER) == release.PINS[release.VENUE_READER][3]
    for kind, version in (("candidate", -1), ("baseline", 0)):
        for name, pins in release.PINS.items():
            assert release.digest(rebuilt[kind] / name) == pins[version]
