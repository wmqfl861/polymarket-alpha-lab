"""Render the fixed historical football windows offline, with optional original morning research files."""
import argparse
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType

from tools.sports_paper_handoff.fx48.legacy_profile import FILES, restore


def rehearsal(profile, empty_stage_root, baseline, eredivisie):
    # The only caller of this guard is the one-shot rehearsal CLI.
    def offline(event, arguments):
        if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
            raise RuntimeError("external I/O is outside this offline rehearsal")
        if event == "open" and arguments[2] & (os.O_RDWR | os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            raise RuntimeError("writing is outside this read-only rehearsal")
    sys.dont_write_bytecode = True
    sys.addaudithook(offline)
    runner_path = profile / "legacy/window_runner.py"
    os.environ.update(PAL_LEGACY_RUNNER=str(runner_path), PAL_LEGACY_WINDOW_DIR=str(empty_stage_root))
    if baseline is not None:
        os.environ.update(PAL_LEGACY_BASELINE_DIR=str(baseline), PAL_LEGACY_EREDIVISIE_XG=str(eredivisie))
    entry = profile / "scripts/football_legacy.py"
    raw = entry.read_bytes()
    if sha256(raw).hexdigest() != FILES["scripts/football_legacy.py"]:
        raise ValueError("fixed review entry differs")
    loader = ModuleType("verified_football_legacy")
    loader.__file__ = str(entry)
    exec(compile(raw, str(entry), "exec"), loader.__dict__)
    runner = loader.load_runner()
    assessor = loader._window_module("_football_fixed_assessment", runner_path.with_name("window_assessment.py"))
    if set(runner.FIXTURES) != set(assessor.FIXTURES):
        raise ValueError("published profiles disagree on fixture scope")
    stages = []
    for fixture in sorted(runner.FIXTURES):
        for lead in (90, 30):
            stage = runner.get_stage(fixture, lead)
            row = {"legacy_id": fixture, "stage": f"t{lead}", "kickoff": stage.kickoff}
            times = (stage.starts_at - timedelta(seconds=1), stage.starts_at, stage.ends_at, stage.kickoff)
            results = [loader.review(row, at, wait=False) for at in times]
            codes = [result["reason_code"] for result in results]
            at_end = "at_or_after_kickoff" if lead == 30 else "window_expired"
            if (stage.ends_at == stage.kickoff) != (lead == 30) or codes != [
                    "window_not_open", "assessment_unavailable", at_end, "at_or_after_kickoff"]:
                raise ValueError(f"ordinary fixed review differs at {fixture}/t{lead}: {codes}")
            stages.append({"fixture": fixture, "lead": lead, "ordinary_reason_codes": codes})
    example = json.loads((profile / "legacy/example-assessment.json").read_bytes())
    example_results = []
    for minute, expected in ((2, ("paper", "qualified")), (7, ("watch", "clob_book_stale"))):
        result = runner.render("5781804", 90, example, now=datetime(2026, 11, 22, 12, minute, tzinfo=UTC))
        if (result["status"], result["reason_code"]) != expected:
            raise ValueError("archived synthetic example differs")
        example_results.append({"utc_minute": minute, "status": result["status"], "reason": result["reason_code"]})
    real = []
    if baseline is not None:
        leagues = {"5781804": "Eredivisie", "5795521": "EPL", "5802993": "Ligue_1", "5802994": "Ligue_1",
                   "5868133": "La_liga"}
        for fixture, league in leagues.items():
            stage = runner.get_stage(fixture, 90)
            model_history = assessor.model_snapshot(league, stage.kickoff)
            data = json.dumps(model_history, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            real.append({"fixture": fixture, "league": league, "model_history_sha256": sha256(data).hexdigest()})
    return {"ordinary_legacy_windows": stages, "synthetic_example": example_results,
            "verified_real_morning_model_inputs": real}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-baseline", type=Path, help="Retained original morning research directory")
    parser.add_argument("--eredivisie-xg", type=Path, help="Retained original Eredivisie model input")
    options = parser.parse_args()
    if (options.historical_baseline is None) != (options.eredivisie_xg is None):
        parser.error("provide both retained original input locations")
    if options.historical_baseline is not None:
        options.historical_baseline = options.historical_baseline.resolve(strict=True)
        options.eredivisie_xg = options.eredivisie_xg.resolve(strict=True)
    with TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        profile = restore(scratch / "profile")
        stages = scratch / "empty"
        stages.mkdir()
        print(json.dumps(rehearsal(profile, stages, options.historical_baseline, options.eredivisie_xg),
                         ensure_ascii=False, indent=2, sort_keys=True))
