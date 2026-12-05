"""Verify the retired pricing suites, both notification versions and the effective schedule."""
import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference
from tools.sports_paper_handoff.fx57_retained.restore import restore


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SPORTS = Path("paper-football-weixin/scripts")
SENDER = Path("hc-hermes-weixin/scripts")
PATCH = HERE / "focus_quote_expiry/transport-margin.patch"
RECEIPT_ENTRY = SENDER / "invoke_hermes.ps1"
RECEIPT_PATCH = HERE / "delivery_diagnostics/owner-reply.patch"
PINS = {
    SPORTS / "football_daily.py": ("39be679f5461c5da9a62c603591ac0ee677ff00e88e52cc2ff369fcaa6801231",
                                   "999e741b54d548c4e97031f8a8abf6f61dd0ab24b10d4c4c006935c9b48c6171"),
    SPORTS / "local_weixin_delivery.py": ("15cc8838990cb7d3324f1f64e061a239b6c37a45d6e109a1b69b567018d5e049",
                                          "f61e1a5b343a71c10c9be17fa611c7409887849acc3f6c7867a82db1bc2b30cb"),
    SPORTS / "basketball_focus.py": ("cac67d9a32291ac6eadef41058fb4d4820fe66bb5f603cdc4b461cbdbe80a3b0",),
    SPORTS / "football_store.py": ("334a55b6129ade18725a9f5c2a0e2956caa76fd936c0e23a3bdf7a623ec5465e",),
    SPORTS / "weixin_delivery.py": ("8edf943951d480520f840b0cf238fdf7dc5eab346268f96104010a4ea1f7ddb9",),
    SENDER / "send_weixin.py": ("b5844fd5f441aaeb232d86c6275b573524f6e6072568d05086c9456a4682f0ba",),
    RECEIPT_ENTRY: ("d1e842fb685ebb1f56c4624886aa859102a6f2436a7a72b89c20c534679f88ba",
                    "c1a559be3830e5fb6d460ddb5f90e24d43545cbb6efd1ad9752bd59a370351a0"),
}
ARCHIVED = ("tests", "fx57/tests", "fx57_deployed/tests", "fx57_retained/tests")
BASELINE = ("fixture_predictions/tests", "focus_quote_expiry/tests/test_focus_quote_expiry.py", "delivery_diagnostics/tests")
CANDIDATE = ("fixture_predictions/tests", "focus_quote_expiry/tests/test_transport_margin.py", "delivery_diagnostics/tests")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def staged_skills(tmp, skills):
    installed = {name: digest(skills / name) for name in PINS}
    for name, hashes in PINS.items():
        if installed[name] not in hashes:
            raise ValueError(f"unrecognized script digest: {name}")
    versions = {installed[name] == hashes[-1] for name, hashes in PINS.items()
                if len(hashes) == 2 and name != RECEIPT_ENTRY}
    if len(versions) != 1:
        raise ValueError("partial notification installation")
    margin_installed = versions.pop()
    receipt_installed = installed[RECEIPT_ENTRY] == PINS[RECEIPT_ENTRY][-1]
    changes = ((margin_installed, PATCH, SPORTS.parent), (receipt_installed, RECEIPT_PATCH, SENDER.parent))
    staged = {}
    for label, candidate in (("baseline", False), ("candidate", True)):
        stage = tmp / label
        (stage / SPORTS).mkdir(parents=True)
        (stage / SENDER).mkdir(parents=True)
        for name in PINS:
            shutil.copyfile(skills / name, stage / name)
        for applied, patch, subdir in changes:
            if applied != candidate:
                cmd = ["git", "apply", "--no-index", "--whitespace=nowarn"]
                subprocess.run([*cmd, *([] if candidate else ["--reverse"]), patch], cwd=stage / subdir,
                               check=True, capture_output=True)
        for name, hashes in PINS.items():
            if digest(stage / name) != hashes[-1 if candidate else 0]:
                raise ValueError(f"staged digest mismatch: {name}")
        staged[label] = stage
    releases = {(False, False): "baseline", (True, False): "transport-margin",
                (False, True): "owner-reply-only", (True, True): "candidate"}
    return releases[margin_installed, receipt_installed], {str(k): v for k, v in installed.items()}, staged


def test_group(directories, scripts, skills, tmp, pg):
    cases = sorted({file for name in directories for file in (
        (HERE / name).glob("test_*.py") if (HERE / name).is_dir() else [HERE / name])})
    env = {"HOME": str(tmp), "PATH": os.pathsep.join([str(pg / "bin"), "/usr/bin", "/bin"]),
           "LANG": "C.UTF-8", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
           "POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES": "1", "POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX": str(pg),
           "PYTHONPATH": os.pathsep.join(map(str, [*scripts, REPO / "src", REPO])),
           "SPORTS_HANDOFF_TEST_SKILLS": str(skills), "PAPERSIM_MANAGED_REPO_ROOT": str(REPO)}
    xml = tmp / "group.xml"
    xml.unlink(missing_ok=True)
    argv = [sys.executable, "-B", "-m", "pytest", "-q", "--tb=no", "-p", "no:cacheprovider",
            "--junitxml", str(xml), *cases]
    result = subprocess.run(argv, cwd=REPO, env=env, capture_output=True, timeout=600)
    summary = {"files": [str(path.relative_to(REPO)) for path in cases], "exit_code": result.returncode}
    if not xml.is_file():
        summary["error"] = "missing_pytest_report"
        return summary
    suites = ET.parse(xml).getroot().findall("testsuite")
    for key in ("tests", "failures", "errors", "skipped"):
        summary[key] = sum(int(item.attrib[key]) for item in suites)
    summary["passed"] = summary["tests"] - summary["failures"] - summary["errors"] - summary["skipped"]
    summary["failed_tests"] = [c.attrib["name"] for s in suites for c in s.findall("testcase")
                               if c.find("failure") is not None or c.find("error") is not None]
    return summary


def schedule(skills):
    def prop(unit, key):
        return subprocess.check_output(["systemctl", "--user", "show", unit, "-p", key, "--value"],
                                       stderr=subprocess.DEVNULL, text=True, timeout=5).strip()

    timer = "pal-football-notify-tick.timer"
    tick = "pal-football-notify-tick.service"
    worker = "pal-football-notify-worker@urgent-1.service"
    result = {"timer_active": prop(timer, "ActiveState") == "active", "timer_triggers_tick": tick in prop(timer, "Triggers").split()}
    for unit, command in ((tick, "tick"), (worker, "worker")):
        argv = re.findall(r"argv\[\]=([^;]+)", prop(unit, "ExecStart"))
        match = re.search(r"(?:^|\s)(/[^\s;]+/football_daily\.py)\s+" + command + r"(?:\s|$)", argv[0]) if len(argv) == 1 else None
        entry = Path(match[1]) if match else None
        result[f"{command}_runs_verified_script"] = bool(
            entry and entry.is_file() and entry.samefile(skills / SPORTS / "football_daily.py"))
    return result


def main(argv=None):
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--skills-root", type=Path, required=True, help="directory containing the two installed skills")
    arg.add_argument("--pg-prefix", type=Path, required=True, help="native PG18 installation used by disposable fixtures")
    arg.add_argument("--inspect-schedule", action="store_true", help="require the effective timer and worker to use the verified scripts")
    arg.add_argument("--field", action="store_true", help="also require an active timer bound to the installed candidate")
    args = arg.parse_args(argv)
    skills, pg = args.skills_root.resolve(), args.pg_prefix.resolve()
    report = {"started_utc": datetime.now(UTC).isoformat(),
              "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip(),
              "patch_sha256": digest(PATCH), "receipt_patch_sha256": digest(RECEIPT_PATCH)}
    with TemporaryDirectory(prefix="sports-release-") as directory:
        tmp = Path(directory)
        version, manifest, staged = staged_skills(tmp, skills)
        reference = restore_reference(tmp / "reference")
        corrected = tmp / "corrected"
        restore(reference, corrected)
        for file in corrected.iterdir():
            shutil.copyfile(file, reference / file.name)
        groups = {"historical": test_group(ARCHIVED, [reference], staged["baseline"], tmp, pg)}
        for name, suite in (("baseline", BASELINE), ("candidate", CANDIDATE)):
            groups[name] = test_group(suite, [staged[name] / SPORTS, skills / SPORTS], staged[name], tmp, pg)
        covered = {file for group in groups.values() for file in group["files"]}
        found = {str(path.relative_to(REPO)) for path in HERE.rglob("test_*.py")}
        report.update(installed_release=version, installed_scripts=manifest, suites=groups,
                      uncovered_test_files=sorted(found - covered), candidate_scripts={str(k): v[-1] for k, v in PINS.items()})
    if args.inspect_schedule or args.field:
        report["schedule"] = schedule(skills)
    passed = all(group["exit_code"] == 0 and group.get("passed") and group["tests"] == group["passed"] for group in groups.values())
    report["verified"] = bool(passed and not report["uncovered_test_files"] and all(report.get("schedule", {}).values())
                              and (not args.field or version == "candidate"))
    report["finished_utc"] = datetime.now(UTC).isoformat()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
