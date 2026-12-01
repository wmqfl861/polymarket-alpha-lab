"""Compare the two pinned paper book-walk functions on the sealed Coventry–Ipswich asks."""

import argparse
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from polymarket_alpha_lab.papersim import store_psycopg as pg
from polymarket_alpha_lab.papersim.d1compare import acquire, frozenrun

from read_epl_fixture_total import SIDES, replay


MANIFEST = "cf5f4cfb25388ab86d84bfdf334300dc4c24b8a5c82f5842886dafaac9d306f2"
FROZEN = "1a2760bc411f1157647be6ec87a57cd368b2eb9a"
MANAGED = "15aaf2e689f1ca302da6fd20a1253e6429c948be"
MODULE = "polymarket_alpha_lab/papersim/gates.py"
REPO = Path(__file__).resolve().parents[4]

# Both verified gates modules depend only on the Python standard library.
WALK = """
from dataclasses import asdict
import json, runpy, sys
gates = runpy.run_path(sys.argv[1])
if gates["DEFAULT_NOTIONAL_USD"] != 250.0:
    raise ValueError("unexpected paper notional")
walks = {side: asdict(gates["walk_book"](levels, side="ask")) for side, levels in json.load(sys.stdin).items()}
print(json.dumps(walks, allow_nan=False))
"""


def compare(root):
    fixture = replay(root)
    with closing(pg.connect_managed(root)) as conn, pg.d1_read_view(conn):
        manifest, archives = frozenrun.read_staged_archives(MANIFEST, repo_root=root, _connection=conn)
        library = manifest["legs"]["soccer"]["library"]
        if library["commit"] != FROZEN:
            raise ValueError("unexpected frozen soccer library")
        with tarfile.open(fileobj=BytesIO(archives["soccer"]), mode="r:") as archive:
            member = archive.getmember(MODULE)
            if not member.isfile():
                raise ValueError("frozen gates module is not a regular file")
            frozen_source = archive.extractfile(member).read()
        books = {}
        for side in SIDES:
            reference = fixture["originals"]["books"][side]
            book = json.loads(acquire._snapshot(conn, reference["sha256"])["content"])
            if (not fixture["quotes"][side]["qualified"] or book["asset_id"] != fixture["tokens"][side]
                    or book["market"] != fixture["condition_id"]):
                raise ValueError("book does not bind to this fixture and outcome")
            books[side] = book["asks"]

    versions = {}
    with TemporaryDirectory(prefix="fx44-gates-") as temporary:
        module_path = Path(temporary) / "gates.py"
        for commit in (FROZEN, MANAGED):
            source = subprocess.run(["git", "cat-file", "blob", f"{commit}:src/{MODULE}"], cwd=REPO,
                                    env=frozenrun._GIT_ENV, check=True, capture_output=True, timeout=30).stdout
            if commit == FROZEN and source != frozen_source:
                raise ValueError("frozen archive differs from the pinned Git module")
            module_path.write_bytes(source)
            run = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", WALK, str(module_path)],
                                 cwd=temporary, env={"LC_ALL": "C", "TZ": "UTC"}, input=json.dumps(books),
                                 text=True, capture_output=True, check=True, timeout=30)
            versions[commit] = {"gates_sha256": sha256(source).hexdigest(), "asks": json.loads(run.stdout)}
    return {"fixture_id": fixture["fixture_id"], "condition_id": fixture["condition_id"],
            "observed_batch_sha256": fixture["envelope_sha256"], "as_of": fixture["cutoff"],
            "source_books": fixture["originals"]["books"], "tokens": fixture["tokens"],
            "staged_manifest_sha256": MANIFEST, "frozen_library_tar_sha256": library["archive_sha256"],
            "frozen_soccer_commit": FROZEN, "managed_research_commit": MANAGED, "versions": versions,
            "identical_ask_walks": versions[FROZEN]["asks"] == versions[MANAGED]["asks"],
            "compared_operation": "gates.walk_book on the original asks at the default USD 250 notional",
            "formal_comparison_days_added": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    print(json.dumps(compare(parser.parse_args().study_root.resolve()), indent=2, sort_keys=True, allow_nan=False))
