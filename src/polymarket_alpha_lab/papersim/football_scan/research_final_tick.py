"""Run the two-league research collector in the time left by an existing notification tick."""

import argparse
from contextlib import closing
import json
import math
import subprocess
import sys


MODULE = "polymarket_alpha_lab.papersim.football_scan.research_final_tick"
MAX_WORK_SECONDS = 15


def run_with_budget(connection, seconds_left):
    # The separate process also bounds DNS and blocking reads. Leave time for database and process cleanup.
    seconds = min(MAX_WORK_SECONDS, math.floor(seconds_left) - 3)
    if seconds < 4:
        return {"state": "deferred", "reason": "tick_time_reserved"}
    try:
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-m", MODULE, "--budget-seconds", str(seconds)],
            # The existing notification worker already verified its own database and role.
            # Its child uses those logical names to independently verify the registered peer.
            env={"PAL_PG_DATABASE": connection.info.dbname, "PAL_PG_ROLE": connection.info.user},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=seconds + 3, check=True,
        )
        result = json.loads(child.stdout)
        if (not isinstance(result, dict) or result.get("state") not in
                {"complete", "partial", "paused", "busy", "idle", "error"}):
            return {"state": "error", "reason": "invalid_collector_response"}
        return result
    except subprocess.TimeoutExpired:
        return {"state": "deferred", "reason": "collector_time_limit"}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {"state": "error", "reason": "collector_process_unavailable"}


def main():
    from ..store_psycopg import connect_sports_paper_peer
    from .research_finals import collect

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-seconds", type=int, required=True, choices=range(4, MAX_WORK_SECONDS + 1))
    args = parser.parse_args()
    try:
        with closing(connect_sports_paper_peer()) as connection:
            result = collect(connection, budget_seconds=args.budget_seconds)
    except Exception as exc:
        # Only report the exception type. A transport exception can contain request or connection details.
        result = {"state": "error", "reason": "research_final_collection_failed", "error_type": type(exc).__name__}
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
