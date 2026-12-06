"""Verify the retired pricing suites, both notification versions and the effective schedule."""
import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from tools.sports_paper_handoff.fx57_retained.restore import restore


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SPORTS = Path("paper-football-weixin/scripts")
SENDER = Path("hc-hermes-weixin/scripts")
PATCH = HERE / "focus_quote_expiry/transport-margin.patch"
RECEIPT_ENTRY = SENDER / "invoke_hermes.ps1"
RECEIPT_PATCH = HERE / "delivery_diagnostics/owner-reply.patch"
MARKET_ENTRY = SPORTS / "basketball_feed.py"
MARKET_PATCH = HERE / "market_discovery/registered-markets.patch"
PAIRED_PATCH = HERE / "recommendation_quality/paired-focus-books.patch"
DISPLAY_PATCH = HERE / "recommendation_quality/market-probability-display.patch"
DIAGNOSTICS_PATCH = HERE / "recommendation_quality/focus-book-diagnostics.patch"
LEAGUE_PATCHES = tuple(HERE / "league_coverage" / name for name in ("football.patch", "basketball.patch", "coverage.patch"))
VENUE_PATCH = HERE / "league_coverage/european-venue.patch"
VENUE_READER = SPORTS / "basketball_focus.py"
STUDY_PATCH = HERE / "league_coverage/european-football-research.patch"
STUDY_READER = SPORTS / "football_focus.py"
COLLEGE_PATCH = HERE / "league_coverage/ncaa-identity.patch"
COLLEGE_CONTRACT_PATCH = HERE / "league_coverage/ncaa-contract-coverage.patch"
CALENDAR_REPORT_PATCH = HERE / "league_coverage/approved-calendar-report.patch"
CALENDAR_MODEL_REPORT_PATCH = HERE / "league_coverage/calendar-report-verified-domestic.patch"
CALENDAR_FOCUS_PATCH = HERE / "league_coverage/approved-calendar-focus.patch"
REPORT_CLOCK_PATCH = HERE / "league_coverage/calendar-report-revision-clock.patch"
FOCUS_CLOCK_PATCH = HERE / "league_coverage/calendar-focus-revision-clock.patch"
REPORT_AGE_PATCH = HERE / "league_coverage/calendar-report-body-age.patch"
REPORT_COMPETITION_PATCH = HERE / "league_coverage/calendar-report-competitions.patch"
FOCUS_COMPETITION_PATCH = HERE / "league_coverage/calendar-focus-competitions.patch"
VERIFIED_MODEL_FOCUS_PATCH = HERE / "league_coverage/verified-model-focus.patch"
LINEUP_PAUSE_PATCH = HERE / "league_coverage/formal-lineup-source-pause.patch"
RESEARCH_DISCOVERY_PATCH = HERE / "league_coverage/research-discovery-reason.patch"
PITCHAPI_FOCUS_PATCH = HERE / "league_coverage/pitchapi-focus-calendar.patch"
CALENDAR_SNAPSHOT = REPO / "tools/historical_replay/calendar_snapshot.py"
CALENDAR_READER_SHA = "31da88ebf1401869f1779b5a39c903e8f9e18cefd27d8405c3cf3dd2a016b63f"
DAILY = SPORTS / "football_daily.py"
LOCAL_DELIVERY = SPORTS / "local_weixin_delivery.py"
FORMAL_BOOK_PATCH = HERE / "league_coverage/formal-paired-books.patch"
WIRE_PATCH = HERE / "league_coverage/formal-wire-members.patch"
FOCUS_COMMON = SPORTS / "football_feed.py"
PREFERENCE = SPORTS / "focus_preference.py"
WIRE_FILES = (MARKET_ENTRY, FOCUS_COMMON, PREFERENCE)
LEAGUE_FILES = tuple(SPORTS / name for name in ("football_focus.py", "basketball_focus.py", "sports_focus.py"))
FOCUS_FILES = (FOCUS_COMMON, *(SPORTS / name for name in ("focus_preference.py", "basketball_focus.py", "football_focus.py", "sports_focus.py")))
PINS = {
    DAILY: ("39be679f5461c5da9a62c603591ac0ee677ff00e88e52cc2ff369fcaa6801231",
            "999e741b54d548c4e97031f8a8abf6f61dd0ab24b10d4c4c006935c9b48c6171",
            "0bf52ca922bf8370259c6ecd825ecfbf86d9cf80c3b2fa8035caa04050662198",
            "f5bdcc1be47f0c722743d23df7261440c99c4293ceeea5cf718de7746bc1200f",
            "f14a65c1e169452596b57abfefb69c63776a5ea6e95fcac51b9d8e711e3babf8",
            "e88511329a528a851f6ebfaa9648eed0a74a48051258ad5b1e423361244b8117",
            "126b776abd8933e3f505e51ac3d4cedf571b26da6b97c954dc7cd88076cf39a2",
            "f1e1cb447c3f9fea0e59ba254efbbbe971fef33ee32e5ed4810a1e0794552080"),
    SPORTS / "local_weixin_delivery.py": ("15cc8838990cb7d3324f1f64e061a239b6c37a45d6e109a1b69b567018d5e049",
                                          "f61e1a5b343a71c10c9be17fa611c7409887849acc3f6c7867a82db1bc2b30cb"),
    SPORTS / "basketball_focus.py": ("cac67d9a32291ac6eadef41058fb4d4820fe66bb5f603cdc4b461cbdbe80a3b0",
                                    "2b6b38e94d3c409ea923c09b064eb950e001dd8b6651a70d09cbb02007e92a58",
                                    "c1a64efff46ab5f2a708547012c3635b778b612e0680b1bb435a6400e1b5368e",
                                    "700e2f17fd9637034d746e22f4fcb654adaa96ac3304b058b7053f7a6044c7e3",
                                    "b5e5d44c7a6cef749ef08887f47e3a799c7b9d657733b82460f554b2882728cd",
                                    "908c74935e64373c989b0a178473856b4256909e6d5bd89ff1e49b377ce1baa8",
                                    "2e4798e8ae294498d44e09bb55dcd6c95d8487127b53662a232cd2e5204364e9"),
    SPORTS / "football_focus.py": ("49cfe846ddb5a339e27ebee39d367f882d9ad1b50e94be4d742c470bd983ace1",
                                  "893320fb67483e1b87f3029bce3e3ddce8c3108c5056d09a2c3fc69b0050bcc2",
                                  "268a6b4b5238c4dd64964ab5db3f39a853c8d8a1867bf7c931dbccd5415d4f52",
                                  "830f4b3e7e2984f7e9a3f698fcf127aa5dcc44f08dcd156f54df70b32897e14f",
                                  "4d5d8e0e8855268b7b26b3136e132f60e916b7b9ab7671bad7db26ed16f652e9",
                                  "34543e069e4c68e1580138838d6e470c57328e03ff4db411b9d040cb676c5a7f",
                                  "1cd244b8d1aa432e683838aa9fd4a7016fbedd59132cba7231447596e8608915",
                                  "83e0173e9311e10f72933c123f4a74e16779e257dabe422962a88a44e4dfad1a",
                                  "b7bebf61a04d53f90affb7e3217ad1cd0e898de503445dc3310bc704a3ff5970",
                                  "a6da45ff66b610f47fdcdc51715fbb7c1fe81aab056e4c14548ab07fd0776dba"),
    SPORTS / "focus_preference.py": ("9398b6dc4d17c410b3b4478b4a3c3adb3d56093e2c87d1a552309cdc608056ef",
                                    "812b8fbfa4a16861196e675f8f1fed5887494fbde9b97d6f5e36ff2ef8ab5856",
                                    "f7c5994b104212eee9c91f97eb8832fdc28d9731a9796eced0e34a2d4abec8db",
                                    "6da18bf91671d1ed09f0efb1e8b1dc53500cc3f60dcb84301f54c363dffeec3f"),
    SPORTS / "sports_focus.py": ("a91d9bada3f5e905b6075f90e75943530f1b4a890393b9a78d4063a79ef457e3",
                                "601d2ff59f77490d27cbfa154473f437941553a996ddca658fdb57f821e2e290",
                                "2532029be4ebf1c95e70e896355b151749068830d0319feee2ad6197d91ec898",
                                "b29c43b526eb943c448b2faf92d707d6335653760aab9aaf548c44075578491e"),
    FOCUS_COMMON: ("d1e6e71c0218e35dd2a6f6703339c5154d147e27cb49ac920566b2679ef177cb",
                   "8578f6c82b66bf2ab63724005e4360e1468f083929cdb5a1c5640276749bc9ec",
                   "72bdec92d43c59106a92d273afe16a343c89bdcb5e410445a51343d6bd2f04e1",
                   "78e3260fa934009a7743686762b4eaec5bda8a90e0c38b10cc4a8b41f7c0fcd7",
                   "e706b44747ea5f8fc3e321f8fb94a139137715f83dca6208afc96060a96a6ecc"),
    SPORTS / "football_store.py": ("334a55b6129ade18725a9f5c2a0e2956caa76fd936c0e23a3bdf7a623ec5465e",),
    SPORTS / "weixin_delivery.py": ("8edf943951d480520f840b0cf238fdf7dc5eab346268f96104010a4ea1f7ddb9",),
    SENDER / "send_weixin.py": ("b5844fd5f441aaeb232d86c6275b573524f6e6072568d05086c9456a4682f0ba",),
    RECEIPT_ENTRY: ("d1e842fb685ebb1f56c4624886aa859102a6f2436a7a72b89c20c534679f88ba",
                    "c1a559be3830e5fb6d460ddb5f90e24d43545cbb6efd1ad9752bd59a370351a0"),
    MARKET_ENTRY: ("ac1d098406aa5d1e6eeafe0b5a8ac0033b751324f6d220f501660289858d3e2c",
                   "65b0302bafaf7d4c19fc2e4eec11e71764ef27738b603519b0198794317801da",
                   "090d6dec9ee91dd4ea5944ab26a9c7b0b05bc0684026dc4cb06db88c692ca3ed",
                   "e83462a70abb97c09bdec0cf6aa7384a80a13134231d4a380f77ca798590ad64"),
}
ARCHIVED = ("tests", "fx57/tests", "fx57_deployed/tests", "fx57_retained/tests")
BASELINE = ("fixture_predictions/tests", "focus_quote_expiry/tests/test_focus_quote_expiry.py", "delivery_diagnostics/tests")
CANDIDATE_COMMON = ("fixture_predictions/tests", "focus_quote_expiry/tests/test_transport_margin.py",
                    "delivery_diagnostics/tests", "market_discovery/tests", "recommendation_quality/tests",
                    "league_coverage/tests")
CALENDAR_TESTS = ("league_coverage/calendar_report_tests", "league_coverage/calendar_focus_tests")
CANDIDATE = (*CANDIDATE_COMMON, "league_coverage/wire_tests", "league_coverage/ncaa_contract_tests", *CALENDAR_TESTS)
FORMAL_7411 = (*CANDIDATE_COMMON, "league_coverage/formal_tests")
# The archived suite must keep the exact reader revisions released with its pricing code.
FORMAL_7411_REVISIONS = {MARKET_ENTRY: 2, FOCUS_COMMON: 1, PREFERENCE: 2, VENUE_READER: 5, STUDY_READER: 4, DAILY: 1}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def staged_skills(tmp, skills):
    if digest(CALENDAR_SNAPSHOT) != CALENDAR_READER_SHA:
        raise ValueError("approved calendar reader digest mismatch")
    installed = {name: digest(skills / name) for name in PINS}
    for name, hashes in PINS.items():
        if installed[name] not in hashes:
            raise ValueError(f"unrecognized script digest: {name}")
    versions = {installed[name] in PINS[name][1:] for name in (DAILY, LOCAL_DELIVERY)}
    if len(versions) != 1:
        raise ValueError("partial notification installation")
    margin_installed = versions.pop()
    receipt_installed = installed[RECEIPT_ENTRY] == PINS[RECEIPT_ENTRY][-1]
    markets_installed = installed[MARKET_ENTRY] in PINS[MARKET_ENTRY][1:]
    formal_books_installed = installed[MARKET_ENTRY] in PINS[MARKET_ENTRY][2:]
    wire_installed = {name: installed[name] == PINS[name][-1] for name in WIRE_FILES}
    wire_installed[FOCUS_COMMON] = installed[FOCUS_COMMON] in PINS[FOCUS_COMMON][2:]
    lineup_pause = installed[FOCUS_COMMON] in PINS[FOCUS_COMMON][3:]
    research_discovery = installed[FOCUS_COMMON] == PINS[FOCUS_COMMON][-1]
    pitchapi_focus = installed[STUDY_READER] == PINS[STUDY_READER][-1]
    venue_installed = installed[VENUE_READER] in PINS[VENUE_READER][4:]
    college_installed = installed[VENUE_READER] in PINS[VENUE_READER][5:]
    college_contracts_installed = installed[VENUE_READER] == PINS[VENUE_READER][-1]
    study_installed = installed[STUDY_READER] in PINS[STUDY_READER][4:]
    calendar_report = installed[DAILY] in PINS[DAILY][2:]
    calendar_focus = installed[STUDY_READER] in PINS[STUDY_READER][5:]
    report_clock = installed[DAILY] in PINS[DAILY][3:]
    focus_clock = installed[STUDY_READER] in PINS[STUDY_READER][6:]
    report_competitions = installed[DAILY] in PINS[DAILY][5:]
    focus_competitions = installed[STUDY_READER] in PINS[STUDY_READER][7:]
    report_verified_domestic = installed[DAILY] in PINS[DAILY][6:]
    if calendar_focus and not calendar_report:
        raise ValueError("partial recommendation quality installation: calendar reader missing")
    if lineup_pause != (installed[DAILY] == PINS[DAILY][-1]) or (pitchapi_focus and not lineup_pause):
        raise ValueError("partial recommendation quality installation: formal lineup source guard missing")
    if focus_clock and not report_clock:
        raise ValueError("focus calendar expiry requires the matching report reader")
    if focus_competitions and not report_competitions:
        raise ValueError("focus calendar competition policy requires the matching report reader")
    calendar_changes = ((calendar_report, CALENDAR_REPORT_PATCH), (calendar_focus, CALENDAR_FOCUS_PATCH),
                        (report_clock, REPORT_CLOCK_PATCH), (focus_clock, FOCUS_CLOCK_PATCH),
                        (installed[DAILY] in PINS[DAILY][4:], REPORT_AGE_PATCH),
                        (report_competitions, REPORT_COMPETITION_PATCH), (focus_competitions, FOCUS_COMPETITION_PATCH),
                        (report_verified_domestic, CALENDAR_MODEL_REPORT_PATCH),
                        (installed[STUDY_READER] in PINS[STUDY_READER][8:], VERIFIED_MODEL_FOCUS_PATCH),
                        (lineup_pause, LINEUP_PAUSE_PATCH), (pitchapi_focus, PITCHAPI_FOCUS_PATCH),
                        (research_discovery, RESEARCH_DISCOVERY_PATCH))
    versions = {min(PINS[name].index(installed[name]), 3) for name in LEAGUE_FILES}
    if len(versions) != 1:
        raise ValueError("partial recommendation quality installation")
    focus_version = versions.pop()
    if formal_books_installed and focus_version < 2:
        raise ValueError("formal basketball pricing requires the paired focus reader")
    wire_focus = wire_installed[FOCUS_COMMON] and wire_installed[PREFERENCE]
    if (wire_installed[FOCUS_COMMON] != wire_installed[PREFERENCE]
            or (wire_focus and focus_version < 2) or (wire_installed[MARKET_ENTRY] and not wire_focus)
            or installed[FOCUS_COMMON] != PINS[FOCUS_COMMON][int(focus_version >= 2) + int(wire_focus)
                                                          + int(lineup_pause) + int(research_discovery)]
            or installed[PREFERENCE] != PINS[PREFERENCE][min(focus_version, 2) + int(wire_focus)]):
        raise ValueError("partial recommendation quality installation")
    changes = ((margin_installed, PATCH, SPORTS.parent), (receipt_installed, RECEIPT_PATCH, SENDER.parent),
               (markets_installed, MARKET_PATCH, SPORTS.parent), (formal_books_installed, FORMAL_BOOK_PATCH, SPORTS.parent))
    focus_changes = ((focus_version >= 1, PAIRED_PATCH, SPORTS.parent), (focus_version >= 1, DISPLAY_PATCH, SPORTS.parent),
                     (focus_version >= 2, DIAGNOSTICS_PATCH, SPORTS.parent),
                     *((focus_version >= 3, patch, SPORTS.parent) for patch in LEAGUE_PATCHES),
                     (venue_installed, VENUE_PATCH, SPORTS.parent), (study_installed, STUDY_PATCH, SPORTS.parent),
                     (college_installed, COLLEGE_PATCH, SPORTS.parent))
    staged = {}
    for label in ("baseline", "candidate", "focus", "formal_7411"):
        stage = tmp / label
        (stage / SPORTS).mkdir(parents=True)
        (stage / SENDER).mkdir(parents=True)
        for name in PINS:
            shutil.copyfile(skills / name, stage / name)
        new_readers = label in {"candidate", "focus"}
        if not new_readers:
            for applied, patch in reversed(calendar_changes):
                if applied:
                    flags = ["--recount"] if patch == CALENDAR_MODEL_REPORT_PATCH else []
                    subprocess.run(["git", "apply", "--no-index", *flags, "--reverse", patch], cwd=stage / SPORTS.parent,
                                   check=True, capture_output=True)
        if college_contracts_installed and label in {"baseline", "formal_7411"}:
            subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "--reverse", COLLEGE_CONTRACT_PATCH],
                           cwd=stage / SPORTS.parent, check=True, capture_output=True)
        def wire_transition(name, target):
            if wire_installed[name] != target:
                target_file = name.relative_to(SPORTS.parent).as_posix()
                subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "--include=" + target_file,
                                *([] if target else ["--reverse"]), WIRE_PATCH],
                               cwd=stage / SPORTS.parent, check=True, capture_output=True)
        if label in {"baseline", "formal_7411"}:
            for name in WIRE_FILES:
                wire_transition(name, False)
        # The final focus reader imports the reporting script. Its transport-margin peer must match.
        applicable = (changes[0], *focus_changes) if label == "focus" else (*changes, *focus_changes)
        candidate = label != "baseline"
        for applied, patch, subdir in (applicable if candidate else reversed(applicable)):
            if applied != candidate:
                cmd = ["git", "apply", "--no-index", "--whitespace=nowarn"]
                subprocess.run([*cmd, *([] if candidate else ["--reverse"]), patch], cwd=stage / subdir,
                               check=True, capture_output=True)
        if new_readers:
            if not college_contracts_installed:
                subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", COLLEGE_CONTRACT_PATCH],
                               cwd=stage / SPORTS.parent, check=True, capture_output=True)
            for name in WIRE_FILES:
                if label == "candidate" or name in FOCUS_FILES:
                    wire_transition(name, True)
            for applied, patch in calendar_changes:
                if not applied:
                    flags = ["--recount"] if patch == CALENDAR_MODEL_REPORT_PATCH else []
                    subprocess.run(["git", "apply", "--no-index", *flags, patch], cwd=stage / SPORTS.parent,
                                   check=True, capture_output=True)
        for name, hashes in PINS.items():
            target = hashes[-1] if candidate else hashes[0]
            if label == "formal_7411" and name in FORMAL_7411_REVISIONS:
                target = hashes[FORMAL_7411_REVISIONS[name]]
            if label == "focus" and name not in (*FOCUS_FILES, DAILY, LOCAL_DELIVERY):
                target = installed[name]
            if digest(stage / name) != target:
                raise ValueError(f"staged digest mismatch: {name}")
        staged[label] = stage
    rollback = tmp / "rollback_baed"
    shutil.copytree(staged["formal_7411"], rollback)
    for patch in (COLLEGE_PATCH, STUDY_PATCH, FORMAL_BOOK_PATCH):
        subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "--reverse", patch],
                       cwd=rollback / SPORTS.parent, check=True, capture_output=True)
    baed_versions = {MARKET_ENTRY: 1, FOCUS_COMMON: 1, PREFERENCE: 2, VENUE_READER: 4, STUDY_READER: 3, DAILY: 1}
    for name, pins in PINS.items():
        if digest(rollback / name) != pins[baed_versions.get(name, -1)]:
            raise ValueError(f"rollback digest mismatch: {name}")
    staged["rollback_baed"] = rollback
    releases = {(False, False): "baseline", (True, False): "transport-margin",
                (False, True): "owner-reply-only", (True, True): "owner-reply"}
    version = releases[margin_installed, receipt_installed]
    if markets_installed:
        version += "+market-discovery"
    if focus_version:
        version += "+recommendation-quality"
    if focus_version >= 2:
        version += "+book-diagnostics"
    if focus_version >= 3:
        version += "+league-coverage"
    if venue_installed:
        version += "+verified-venue"
    if study_installed:
        version += "+european-studies"
    if college_installed:
        version += "+college-identity"
    if college_contracts_installed:
        version += "+college-contract-coverage"
    if calendar_report:
        version += "+approved-calendar-report"
    if calendar_focus:
        version += "+approved-calendar-focus"
    if report_competitions:
        version += "+calendar-competitions"
    if report_verified_domestic:
        version += "+verified-domestic-calendar-report"
    if formal_books_installed:
        version += "+formal-paired-books"
    if wire_focus and not wire_installed[MARKET_ENTRY]:
        version += "+focus-wire-reader"
    if wire_installed[MARKET_ENTRY]:
        version += "+formal-wire-members"
    if all(installed[name] == pins[-1] for name, pins in PINS.items()):
        version = "candidate"
    return version, {str(k): v for k, v in installed.items()}, staged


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


def candidate_groups(staged, skills, tmp, pg, reference):
    """Run each price regression against the concrete release whose original contract it exercises."""
    helper_dir = (staged["candidate"] / SPORTS).parent / "tests"
    helper_dir.mkdir()
    shutil.copyfile(reference.parent / "tests/offline_postgres.py", helper_dir / "offline_postgres.py")
    by_version = {}
    for name, directories in (("formal_7411", FORMAL_7411), ("candidate", CANDIDATE)):
        scripts = staged[name] / SPORTS
        group = test_group(directories, [scripts, skills / SPORTS], staged[name], tmp, pg)
        group["pricing_script_sha256"] = {str(k): digest(staged[name] / k) for k in WIRE_FILES}
        group["basketball_focus_sha256"] = digest(staged[name] / VENUE_READER)
        group["calendar_entry_sha256"] = {str(k): digest(staged[name] / k) for k in (DAILY, STUDY_READER)}
        by_version[name] = group
    groups = list(by_version.values())
    totals = {key: sum(group.get(key, 0) for group in groups)
              for key in ("tests", "passed", "failures", "errors", "skipped")}
    return {**totals, "subgroups": by_version, "files": sorted({f for group in groups for f in group["files"]}),
            "failed_tests": [case for group in groups for case in group.get("failed_tests", [])],
            "exit_code": next((group["exit_code"] for group in groups if group["exit_code"]), 0)}


SCAN_WRAPPER_TEMPLATES = {
    "e5bb4c320c58a8926c0fdc08fccb41105fb98d9526cc6bb3fdb74c9e65fb1676": "legacy",
    "7ec204f274b872e23f5e83acee7c72174b9fa8123d3b84e90a7143df600a36ed": "acquisition",
}
SCAN_IMPORT_PROBE = """
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
import runpy
import sys
checkout, scripts, wrapper = map(Path, sys.argv[1:4])
sys.path[:0] = [str(checkout / 'src'), str(checkout), str(scripts)]
from polymarket_alpha_lab.papersim.basketball_scan import __main__, league_feed, service
import basketball_feed, basketball_focus, focus_preference, football_daily, football_feed, football_focus, sports_focus
core = checkout / 'src'
if not all(Path(module.__file__).resolve().is_relative_to(core) for module in (__main__, league_feed, service)):
    raise SystemExit(1)
if hasattr(football_focus, '_verified_projection'):
    from polymarket_alpha_lab.papersim import approved_domestic_model
    if (not Path(approved_domestic_model.__file__).resolve().is_relative_to(core)
            or not callable(approved_domestic_model.read_projection)):
        raise SystemExit(1)
adapters = (basketball_feed, basketball_focus, focus_preference, football_feed, football_focus, sports_focus)
if not all(Path(module.__file__).resolve().parent == scripts for module in adapters):
    raise SystemExit(1)
if (basketball_focus.basketball is not basketball_feed or basketball_focus.focus_preference is not focus_preference
        or football_focus.preference is not focus_preference or sports_focus.focus_rank is not focus_preference.focus_rank
        or focus_preference.feed is not football_feed or basketball_feed.common is not football_feed):
    raise SystemExit(1)
reader = getattr(football_daily, '_approved_calendar_module', None)
if reader is not None and (Path(football_daily.__file__).resolve().parent != scripts or reader() is None):
    raise SystemExit(1)
# Rehearse the actual scheduler wrapper and its two dynamic sport imports without opening any reader or transport.
database = object()
run_local = runpy.run_path(str(wrapper))['run_local']
cases = [('complete', 'complete', True), ('partial', 'partial', True), ('public_update_running', None, False)]
if sys.argv[4] == 'acquisition':
    cases.extend([('degraded', 'complete', True), ('blocked', 'complete', True)])
for overall, acquisition, should_publish in cases:
    scan_result = {'state': overall}
    if acquisition:
        scan_result['acquisition_state'] = acquisition
    with patch.object(service, 'scan', return_value=scan_result), patch.object(sports_focus, 'publish',
            return_value={'state': 'preview'}) as publish:
        result = run_local(database)
        if should_publish:
            assert result['owner_focus']['state'] == 'preview'
            publish.assert_called_once_with(database)
        else:
            publish.assert_not_called()
for name, adapter in (('basketball', basketball_focus), ('football', football_focus)):
    with patch.object(sports_focus.store, 'connect', return_value=nullcontext(database)) as connect, patch.object(
            adapter, 'candidates', return_value=[name]) as candidates:
        assert sports_focus._source(name, 1, 2) == [name]
        candidates.assert_called_once_with(database, 1, 2)
        connect.assert_called_once_with(read_only=True)
"""


def scan_binding(exec_start, working_directory, skills):
    """Verify the installed isolated wrapper, its Git guards and the import paths it actually uses."""
    entries = re.findall(r"argv\[\]=([^;]+)", exec_start)
    executables = re.findall(r"(?:\{|;)\s*path=([^;]+)", exec_start)
    if len(entries) != 1 or len(executables) != 1:
        raise ValueError("basketball_scan_exec_not_unique")
    argv = shlex.split(entries[0])
    interpreter = Path.home() / "polymarket-alpha-lab/.venv/bin/python"
    if len(argv) != 4 or argv[:3] != [str(interpreter), "-I", "-B"] or executables[0].strip() != str(interpreter):
        raise ValueError("basketball_scan_exec_changed")
    checkout = Path(working_directory).resolve(strict=True)
    wrapper = Path(argv[3])
    scripts = (skills / SPORTS).resolve(strict=True)
    if (not wrapper.is_absolute() or not wrapper.is_file()
            or scripts != (Path.home() / ".codex/skills" / SPORTS).resolve(strict=True)):
        raise ValueError("basketball_scan_paths_changed")

    def git(directory, *args):
        return subprocess.check_output(["/usr/bin/git", "--no-replace-objects", "-C", str(directory), *args],
                                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8).strip()

    revision = git(checkout, "rev-parse", "HEAD").decode("ascii")
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or git(checkout, "rev-parse", "--show-toplevel") != os.fsencode(checkout):
        raise ValueError("basketball_scan_checkout_not_exact")
    wire = wrapper.read_bytes()
    canonical = wire.replace(repr(revision).encode(), b"'@REVISION@'").replace(
        repr(str(checkout)).encode(), b"'@CHECKOUT@'")
    focus_trigger = SCAN_WRAPPER_TEMPLATES.get(sha256(canonical).hexdigest())
    if focus_trigger is None:
        raise ValueError("basketball_scan_wrapper_pin_mismatch")
    git(checkout, "diff", "--quiet", revision, "--", "src", "tools", "docs/paper-sim/research", "docs/paper-sim/design/fx-50")
    if git(checkout, "ls-files", "--others", "--exclude-standard", "--", "src", "tools"):
        raise ValueError("basketball_scan_checkout_has_untracked_sources")
    if digest(scripts / "football_store.py") != PINS[SPORTS / "football_store.py"][0]:
        raise ValueError("basketball_scan_connector_pin_mismatch")
    subprocess.run([str(interpreter), "-I", "-B", "-c", SCAN_IMPORT_PROBE, str(checkout), str(scripts), str(wrapper),
                    focus_trigger], cwd=checkout,
                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "TZ": "UTC", "HOME": str(Path.home())},
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True)
    tree = git(checkout, "rev-parse", "HEAD:src").decode("ascii")
    clean_tested_source = (not git(REPO, "diff", "--name-only", "HEAD", "--", "src")
                           and not git(REPO, "ls-files", "--others", "--exclude-standard", "--", "src"))
    return {"checkout_commit": revision, "source_tree": tree, "wrapper_sha256": sha256(wire).hexdigest(),
            "focus_route_verified": True,
            "installed_focus_candidate": all(digest(skills / name) == PINS[name][-1] for name in (*FOCUS_FILES, DAILY)),
            "source_matches_tested_commit": bool(clean_tested_source and tree == git(REPO, "rev-parse", "HEAD:src").decode("ascii"))}


def schedule(skills, *, field=False, focus_field=False, scan_readback=None):
    def prop(unit, key):
        return subprocess.check_output(["systemctl", "--user", "show", unit, "-p", key, "--value"],
                                       stderr=subprocess.DEVNULL, text=True, timeout=5).strip()

    timer = "pal-football-notify-tick.timer"
    tick = "pal-football-notify-tick.service"
    worker = "pal-football-notify-worker@urgent-1.service"
    scan_timer = "pal-sports-paper-scan.timer"
    scanner = "pal-sports-paper@basketball-scan.service"
    result = {"timer_active": prop(timer, "ActiveState") == "active", "timer_triggers_tick": tick in prop(timer, "Triggers").split()}
    result["basketball_timer_active"] = prop(scan_timer, "ActiveState") == "active"
    result["basketball_timer_triggers_scan"] = scanner in prop(scan_timer, "Triggers").split()
    for unit, script, command in ((tick, "football_daily.py", "tick"), (worker, "football_daily.py", "worker")):
        argv = re.findall(r"argv\[\]=([^;]+)", prop(unit, "ExecStart"))
        pattern = r"(?:^|\s)(/[^\s;]+/" + re.escape(script) + r")\s+" + re.escape(command) + r"(?:\s|$)"
        match = re.search(pattern, argv[0]) if len(argv) == 1 else None
        entry = Path(match[1]) if match else None
        result[f"{command}_runs_verified_script"] = bool(
            entry and entry.is_file() and entry.samefile(skills / SPORTS / script))
    try:
        binding = scan_binding(prop(scanner, "ExecStart"), prop(scanner, "WorkingDirectory"), skills)
    except (OSError, ValueError, subprocess.SubprocessError):
        binding = {}
    result["basketball-scan_runs_verified_script"] = bool(binding)
    if field:
        result["basketball_scan_runs_tested_source"] = binding.get("source_matches_tested_commit", False)
        reader = skills / MARKET_ENTRY
        result["formal_basketball_reader_installed"] = (
            reader.is_file() and digest(reader) == PINS[MARKET_ENTRY][-1]
        )
    if focus_field:
        result["scheduled_focus_uses_verified_candidate"] = bool(binding.get("focus_route_verified")
                                                                 and binding.get("installed_focus_candidate"))
    if scan_readback is not None:
        scan_readback.update(binding)
    return result


def main(argv=None):
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--skills-root", type=Path, required=True, help="directory containing the two installed skills")
    arg.add_argument("--pg-prefix", type=Path, required=True, help="native PG18 installation used by disposable fixtures")
    arg.add_argument("--inspect-schedule", action="store_true", help="require the effective timer and worker to use the verified scripts")
    arg.add_argument("--field", action="store_true", help="also require an active timer bound to the installed candidate")
    arg.add_argument("--focus-field", action="store_true", help="require the scheduled owner focus to use its verified readers and pricing diagnostics")
    args = arg.parse_args(argv)
    from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference

    skills, pg = args.skills_root.resolve(), args.pg_prefix.resolve()
    report = {"started_utc": datetime.now(UTC).isoformat(),
              "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip(),
              "patch_sha256": digest(PATCH), "receipt_patch_sha256": digest(RECEIPT_PATCH),
              "market_patch_sha256": digest(MARKET_PATCH), "paired_patch_sha256": digest(PAIRED_PATCH),
              "calendar_reader_sha256": digest(CALENDAR_SNAPSHOT),
              "focus_display_patch_sha256": digest(DISPLAY_PATCH), "focus_diagnostics_patch_sha256": digest(DIAGNOSTICS_PATCH),
              "league_patch_sha256": {patch.name: digest(patch)
                                      for patch in (*LEAGUE_PATCHES, VENUE_PATCH, STUDY_PATCH, COLLEGE_PATCH, COLLEGE_CONTRACT_PATCH,
                                                    FORMAL_BOOK_PATCH, WIRE_PATCH, CALENDAR_REPORT_PATCH, CALENDAR_FOCUS_PATCH,
                                                    REPORT_CLOCK_PATCH, FOCUS_CLOCK_PATCH, REPORT_AGE_PATCH,
                                                    REPORT_COMPETITION_PATCH, CALENDAR_MODEL_REPORT_PATCH,
                                                    FOCUS_COMPETITION_PATCH, VERIFIED_MODEL_FOCUS_PATCH,
                                                    LINEUP_PAUSE_PATCH, PITCHAPI_FOCUS_PATCH, RESEARCH_DISCOVERY_PATCH)}}
    with TemporaryDirectory(prefix="sports-release-") as directory:
        tmp = Path(directory)
        version, manifest, staged = staged_skills(tmp, skills)
        reference = restore_reference(tmp / "reference")
        corrected = tmp / "corrected"
        restore(reference, corrected)
        for file in corrected.iterdir():
            shutil.copyfile(file, reference / file.name)
        groups = {"historical": test_group(ARCHIVED, [reference], staged["baseline"], tmp, pg)}
        for name, suite in (("baseline", BASELINE), ("focus", ("recommendation_quality/tests", "league_coverage/tests",
                                                               "league_coverage/ncaa_contract_tests", *CALENDAR_TESTS))):
            groups[name] = test_group(suite, [staged[name] / SPORTS, skills / SPORTS], staged[name], tmp, pg)
        groups["candidate"] = candidate_groups(staged, skills, tmp, pg, reference)
        covered = {file for group in groups.values() for file in group["files"]}
        found = {str(path.relative_to(REPO)) for path in HERE.rglob("test_*.py")}
        report.update(installed_release=version, installed_scripts=manifest, suites=groups,
                      uncovered_test_files=sorted(found - covered), candidate_scripts={str(k): v[-1] for k, v in PINS.items()},
                      rollback_baed_scripts={str(k): digest(staged["rollback_baed"] / k) for k in PINS})
    if args.inspect_schedule or args.field or args.focus_field:
        report["basketball_scan_binding"] = {}
        report["schedule"] = schedule(skills, field=args.field, focus_field=args.focus_field or args.field,
                                      scan_readback=report["basketball_scan_binding"])
    passed = all(group["exit_code"] == 0 and group.get("passed") and group["tests"] == group["passed"] for group in groups.values())
    report["verified"] = bool(passed and not report["uncovered_test_files"] and all(report.get("schedule", {}).values())
                              and (not args.field or version == "candidate"))
    report["finished_utc"] = datetime.now(UTC).isoformat()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
