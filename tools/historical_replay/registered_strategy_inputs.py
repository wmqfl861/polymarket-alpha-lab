"""Read the three published strategy inputs by their registered path and independent digest."""

from hashlib import sha256
from pathlib import Path

from tools.historical_replay.shared_history_reader import HistoryReader


ROOT = Path(__file__).resolve().parents[2]
RESEARCH = ROOT / "docs/paper-sim/research"
INPUTS = {
    "epl": "epl-history-20261201/predictions.json.gz",
    "seven": "league-admission-20261119/europe-football/comparison-inputs.json.gz",
    "development": "recheck-20261201/opt15-development-v2.json.gz",
}
# Published input identities from full-review-20261201/{cohort}-tables.json.
# A replay can recreate those result files without needing their contents at run time.
SOURCE_SHA256 = {
    "epl": "b867d68092be9cbde660437511357be8d89d8b7f10547ed889d085299e35224b",
    "seven": "d045b252675b7246880f8bc412114c36d33e5523db33ca03db22a67ab2d7d086",
    "development": "89fb594aa06bd8db74cf20a40e49ba4bfa786dce8ef05e0ce7c2106ffdf4ffdc",
}
DATASET = "alpha-repository-sports-history"
PUBLICATION = ("20261201T234000Z-r3", "bd70e500881e131def06e7541de64e84c8c6fe13f531e29919aeb3ed4c0106d0")


def add_source(parser, default=PUBLICATION):
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument("--origin", dest="center_publication", action="store_const", const=None,
                         help="Read the original frozen files")
    choices.add_argument("--center-publication", dest="center_publication", nargs=2,
                         metavar=("VERSION", "MANIFEST_SHA256"), help="Override the pinned center publication")
    parser.set_defaults(center_publication=default)


def load(cohort, publication=PUBLICATION, *, reader=None):
    return registered_file(RESEARCH / INPUTS[cohort], SOURCE_SHA256[cohort], publication, reader=reader)


def registered_file(source, expected, publication, *, reader=None):
    if publication is None:
        body = source.read_bytes()
    else:
        version, manifest_sha256 = publication
        reader = reader or HistoryReader()
        manifest = reader.manifest(DATASET, version, manifest_sha256)
        path = source.relative_to(ROOT).as_posix()
        members = [entry for entry in manifest["files"] if entry["path"] == path]
        if len(members) != 1 or members[0]["sha256"] != expected:
            raise ValueError("Center manifest lacks the registered frozen input")
        body = reader.read(manifest, members)[path]
    if sha256(body).hexdigest() != expected:
        raise ValueError("Frozen input differs from the published reference SHA-256")
    return body
