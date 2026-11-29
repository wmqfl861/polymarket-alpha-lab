"""Read the preserved FX-48 Git objects and reconstruct only the fixed football review profile."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


REPOSITORY = Path(__file__).resolve().parents[3]
COMMIT = "7f73a3e5e2cf1519ee1b18104950eabacaf3be26"
PREFIX = "docs/paper-sim/runtime/"
FILES = {
    "scripts/football_legacy.py": "5dd7a74222194ce932cc5ac029dfdb4ea13096ff6f68740920e8693e1ee4411b",
    "legacy/window_runner.py": "67f74142cf3c146d18695fae13f37d88a82273151fcd5d4e446a251093a2afc1",
    "legacy/window_assessment.py": "f2c1d7bcc8e829b05ab72a3d3c8d1654ddf1a47b4b819d2c94576aa952cdb0d1",
    "legacy/example-assessment.json": "8cb8a7abb87ea44f06b85c82d1d4518b47cb228f0aab16abfdcf2322d401bd35",
}


def restore(destination):
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("choose a new disposable directory")
    with TemporaryDirectory(dir=destination.parent) as temporary:
        tree = Path(temporary) / "profile"
        for relative, expected in FILES.items():
            raw = subprocess.check_output(
                ["git", "--no-replace-objects", "cat-file", "blob", f"{COMMIT}:{PREFIX}{relative}"],
                cwd=REPOSITORY,
            )
            if sha256(raw).hexdigest() != expected:
                raise ValueError(f"registered public bytes differ: {relative}")
            output = tree / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(raw)
        tree.rename(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_directory", type=Path)
    restore(parser.parse_args().new_directory)
