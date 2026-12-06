"""Keep the original bytes of the college scan's existing pregame schedule requests."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from os import environ
from pathlib import Path

from .. import euro_soccer_store, store_psycopg
from ..basketball_study import public_data
from . import basketball, college


def board_url(league, day):
    gender = college.LEAGUES[league][0]
    return f"{basketball.ESPN}/{gender}-college-basketball/scoreboard?dates={day:%Y%m%d}&groups=50&limit=200"


def configured_root():
    value = environ.get("PAL_PREDICTION_STUDY_ROOT")
    if value:
        return Path(value)
    if environ.get("PAL_PG_DATABASE") and environ.get("PAL_PG_ROLE"):
        return Path(environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "polymarket-alpha-lab/euro-soccer"
    return None


def read_boards(read, keys, capture_keys, clock, deadline, *, root):
    def one(key):
        if root is None or key not in capture_keys:
            return read(*key, clock, deadline), None
        captured = []
        expected = board_url(*key)

        def observed(url, raw, requested, received):
            if url == expected and requested <= received:
                captured.append((url, raw, requested, received))

        token = public_data.response_observer.set(observed)
        try:
            parsed = read(*key, clock, deadline)
        finally:
            public_data.response_observer.reset(token)
        return parsed, captured[0] if len(captured) == 1 else None

    with ThreadPoolExecutor(max_workers=4) as pool:
        observations = dict(zip(keys, pool.map(one, keys), strict=True))
    boards = {key: values[0] for key, values in observations.items()}
    if not capture_keys or root is None:
        return boards, None

    references, counts = {}, Counter()
    captured = [(key, raw) for key, (_, raw) in observations.items() if key in capture_keys and raw is not None]
    counts["request_without_body"] = len(capture_keys) - len(captured)
    if captured:
        try:
            if not root.is_absolute() or not root.joinpath(".local/postgres/instance.json").is_file():
                raise ValueError("unbound_study")
            with closing(store_psycopg.connect_managed(root)) as connection:
                store = euro_soccer_store.StudyStore(connection)
                for (league, day), (url, raw, requested, received) in captured:
                    request = {"method": "GET", "url": url, "body": None}
                    body_sha, receipt_sha = store._seal_response(request, raw, requested, received)
                    references[f"{league}/{day}"] = {"source": url, "sha256": body_sha, "receipt_sha256": receipt_sha,
                                                      "received_at": public_data.utc_iso(received)}
        except (OSError, RuntimeError, ValueError, *store_psycopg.optional_driver_errors()):
            counts["archive_unavailable"] = len(captured) - len(references)
        except ModuleNotFoundError as error:
            if error.name != 'psycopg':
                raise
            counts["archive_unavailable"] = len(captured) - len(references)
    return boards, {"state": "complete" if len(references) == len(capture_keys) else "partial",
                    "expected": len(capture_keys), "references": references, "gaps": dict(+counts)}
