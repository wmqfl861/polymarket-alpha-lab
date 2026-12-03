"""Read the registered NCAA shortlist model inputs for caller-supplied fixture revisions."""

from contextlib import closing
from datetime import datetime
import json
import sys

from ..basketball_study.public_data import stamp, utc_iso
from ..store_psycopg import connect_sports_paper_peer
from .prediction_report import college_focus_inputs


def parse_request(packet):
    if not isinstance(packet, dict) or packet.keys() != {"as_of", "fixtures"} or not isinstance(packet["fixtures"], list):
        raise ValueError("invalid_focus_input_request")
    as_of = stamp(packet["as_of"])
    if not as_of:
        raise ValueError("invalid_focus_input_cutoff")
    wanted = {}
    for item in packet["fixtures"]:
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("invalid_fixture_tuple")
        key, revision, kickoff = item
        tip = stamp(kickoff)
        if not isinstance(key, str) or not key or "\x00" in key or type(revision) is not int or revision < 1 or not tip:
            raise ValueError("invalid_fixture_tuple")
        wanted.setdefault(key, set()).add((revision, tip))
    return as_of, wanted


def read(connection, as_of, wanted):
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = connection.execute(
            """SELECT id,revision,kickoff,info FROM football_notify.fixture
               WHERE id=ANY(%s) AND fixture_state='scheduled'
                 AND info->>'sport'='basketball' AND info->>'league' IN ('cbb','cwbb')
                 AND first_seen<=%s AND last_seen<=%s AND kickoff>%s
               ORDER BY kickoff,id""",
            (list(wanted), as_of, as_of, as_of),
        )
        fixtures = [row for row in rows if (row["revision"], row["kickoff"]) in wanted[row["id"]]]
        models = college_focus_inputs(connection, fixtures, as_of)
    forecasts = {}
    for fixture in fixtures:
        key = fixture["id"]
        if key not in models:
            continue
        model = models[key]
        observed = model["model_observed_at"]
        if not isinstance(observed, datetime) or observed.utcoffset() is None:
            raise ValueError("invalid_model_observation")
        forecasts[key] = {
            field: model[field] for field in (
                "official_id", "home_id", "away_id", "neutral", "home_probability", "source_url", "model_version",
            )
        } | {
            "ratings_through": model["ratings_through"].isoformat(),
            "model_observed_at": utc_iso(observed),
            "revision": fixture["revision"],
            "kickoff": utc_iso(fixture["kickoff"]),
        }
    return forecasts


def main():
    try:
        as_of, wanted = parse_request(json.load(sys.stdin))
        forecasts = {}
        if wanted:
            with closing(connect_sports_paper_peer(read_only=True)) as connection:
                forecasts = read(connection, as_of, wanted)
        result = json.dumps({"state": "complete", "forecasts": forecasts}, allow_nan=False)
    except Exception:
        # Database errors can contain connection information or rejected input. The caller only needs the status.
        print('{"state":"error","reason":"college_focus_inputs_unavailable"}')
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
