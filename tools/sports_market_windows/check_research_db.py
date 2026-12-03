"""Bounded database readiness for the existing European research service."""

from contextlib import closing
from pathlib import Path
import subprocess
import sys

from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


UNAVAILABLE = 69


def probe():
    try:
        # connect_managed checks the registered instance and role and verifies a query.
        with closing(connect_managed(Path.cwd())):
            pass
    except Exception:
        return UNAVAILABLE
    return 0


def main():
    try:
        result = subprocess.run([sys.executable, "-B", __file__, "--probe"], timeout=10,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            return 0
    except (OSError, subprocess.TimeoutExpired):
        pass
    print("research_database=unavailable", flush=True)
    return UNAVAILABLE


if __name__ == "__main__":
    raise SystemExit(probe() if sys.argv[1:] == ["--probe"] else main())
