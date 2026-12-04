"""Read the registered season members and bind the frozen production formula for research."""

from hashlib import sha256
import json
from pathlib import Path
from types import FunctionType

from polymarket_alpha_lab.papersim.basketball_scan import models as scan
from polymarket_alpha_lab.papersim.basketball_study import models as study
from tools.historical_replay import basketball_official
from tools.historical_replay.shared_history_reader import HistoryReader


ARCHIVE = basketball_official.ARCHIVE
REGISTRATION = "3dd18a9174e91b878396f824bc47e3bf822db33c"
PARAMETERS = "dba48075bc68d7e43391996ea3904aeab5585168aadb2d9b20ff54b75ceb2f62"
SCAN_MODEL = "eb8cc590daa4ce82020d528680c8180ac3f8290e41dd1ae7f28ddf9aa04c7f31"
STUDY_MODEL = "a22af1ac4a414ec19fa349d82e14023a033a0e632635e6089805094ccf766f7d"
INFO_PUBLICATION = ("alpha-europe-basketball-archived-seasons", "20261202-eligible-seasons-r1",
                    "ec2d53822f11a50283269c20343bb2eb7e2fa8f1ec11849723646150a531f33f")
SEASON_MEMBERS = {
    (basketball_official.DATASET, *basketball_official.PUBLICATION): [
        *(f"europe-basketball/U{year}.json" for year in range(2018, 2025)),
        "europe-basketball/U2026.json", "europe-basketball/VTB-api-2027.json",
    ],
    INFO_PUBLICATION: [f"vtb/infobasket/VTB-info-{year}.json" for year in range(2019, 2026)],
}
SCALES = {
    "EuroCup": (13.060402384799055, 12.806269179995228, 18.410035431629264, 17.604049482534307),
    "VTB United League": (14.543418483729555, 12.994825416493066, 17.14479656964956, 16.346072176934257),
}


def checked_file(path, expected):
    body = path.read_bytes()
    if sha256(body).hexdigest() != expected:
        raise ValueError(f"Frozen file changed: {path.name}")
    return body


def season_inputs(reader=None):
    reader = reader or HistoryReader()
    original = json.loads(checked_file(ARCHIVE / "source_manifest.json", basketball_official.SOURCE_MANIFEST))
    bodies, publications = {}, []
    for (dataset, version, digest), paths in SEASON_MEMBERS.items():
        manifest = reader.manifest(dataset, version, digest)
        selected = [entry for entry in manifest["files"] if entry["path"] in paths]
        if sorted(entry["path"] for entry in selected) != sorted(paths):
            raise ValueError("Missing or duplicated basketball season member")
        members = []
        for entry in selected:
            name = Path(entry["path"]).name
            reference = original["files"][name]
            if any(entry[key] != reference[key] for key in ("sha256", "bytes")):
                raise ValueError(f"Published basketball input differs from the original: {name}")
            members.append({"path": entry["path"], "bytes": entry["bytes"], "sha256": entry["sha256"]})
        # HistoryReader verifies the length and SHA-256 of the returned bytes for every member.
        for path, body in reader.read(manifest, selected).items():
            bodies[Path(path).name] = body
        publications.append({"dataset": dataset, "version": version, "manifest_sha256": digest,
                             "members": sorted(members, key=lambda item: item["path"])})
    return bodies, publications


def frozen_forecast():
    checked_file(Path(scan.__file__), SCAN_MODEL)
    checked_file(Path(study.__file__), STUDY_MODEL)
    published = json.loads(checked_file(ARCHIVE / "prediction_metrics.json", PARAMETERS))["leagues"]
    configs = {league: {key: published[league][key] for key in ("winner_candidate", "total_candidate", "margin_candidate")}
               for league in SCALES}
    # The deployed parameter loader also opens a CSV containing held-out outcomes. Give the same
    # function body a private globals dictionary with only the preregistered parameter source replaced.
    template = scan._euro_forecast
    namespace = {**template.__globals__, "euro_parameters": lambda: (configs, {}, SCALES)}
    formula = FunctionType(template.__code__, namespace, template.__name__, template.__defaults__, template.__closure__)

    def forecast(league, fixture, known, day):
        # Give the model fixture identity and pregame metadata only. Keep final labels in the scoring layer.
        keys = ("id", "provider", "kickoff", "season_year", "neutral", "home_id", "away_id", "home_code", "away_code")
        pregame = {key: fixture[key] for key in keys}
        info = {"id": fixture["id"], "kickoff": fixture["kickoff"], "league": league}
        result = formula(info, pregame, known, day)
        if result is None:
            return None
        return {"home_win": result["moneyline"][-1], "total": result["expected_total"], "margin": result["expected_margin"]}

    return forecast
