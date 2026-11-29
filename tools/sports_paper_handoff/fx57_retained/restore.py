"""Reconstruct the three corrected quote readers from the published FX-57 and FX-50 sources."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


RELEASE = Path(__file__).resolve().parent


def checked_sources(directory, manifest):
    result = {}
    for line in (RELEASE / manifest).read_text().splitlines():
        digest, name = line.split()
        content = (directory / name).read_bytes()
        if sha256(content).hexdigest() != digest:
            raise ValueError(f"{manifest} mismatch for {name}")
        result[name] = content
    return result


def restore(reference, destination):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / "readers"
        staged.mkdir()
        for name, content in checked_sources(reference, "before.sha256").items():
            (staged / name).write_bytes(content)
        subprocess.run(
            ["git", "apply", "--no-index", "--whitespace=error-all", RELEASE / "parse-retained-quotes.patch"],
            cwd=staged, env={**os.environ, "GIT_CEILING_DIRECTORIES": temporary}, check=True,
        )
        checked_sources(staged, "after.sha256")
        staged.rename(destination)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("reference", type=Path, help="restored FX-57 scripts with the FX-50 ordinary guards applied")
    args.add_argument("destination", type=Path, help="new directory for the three verified readers")
    paths = args.parse_args()
    restore(paths.reference.resolve(), paths.destination.absolute())
