"""Verify and import already-retained ESPN research finals into the notification PostgreSQL."""

import argparse
import base64
from dataclasses import dataclass
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb


PREFIX = "sports/research-fixture-result/v1/"
SEALED = "sports/prediction-report/v1/sealed/"
LEAGUES = {"epl": ("eng.1", "700"), "lal": ("esp.1", "740")}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def moment(value):
    d = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    require(d.utcoffset() is not None, "missing time zone")
    return d.astimezone(UTC)


def iso(value):
    return moment(value).isoformat().replace("+00:00", "Z")


def digest(data):
    return sha256(data).hexdigest()


@dataclass
class Wire:
    body: bytes
    receipt_body: bytes
    payload: dict
    observed: datetime

    @property
    def sha(self):
        return digest(self.body)


def load_wire(folder, basename, league, route, query):
    raw = (folder / (basename + ".json")).read_bytes()
    evidence = (folder / (basename + ".receipt.json")).read_bytes()
    receipt = json.loads(evidence)
    url = urlsplit(receipt["url"])
    require(url.scheme == "https" and url.netloc == "site.api.espn.com" and not url.fragment
            and url.path == f"/apis/site/v2/sports/soccer/{league}/{route}"
            and parse_qs(url.query, strict_parsing=True) == query, "ESPN receipt identity mismatch")
    require(type(receipt["bytes"]) is int and receipt["bytes"] == len(raw) and receipt["sha256"] == digest(raw),
            "ESPN original bytes differ from receipt")
    observed = moment(receipt["received_at"])
    if receipt.get("requested_at") is not None:
        require(moment(receipt["requested_at"]) <= observed, "ESPN receipt chronology invalid")
    return Wire(raw, evidence, json.loads(raw), observed)


def only(items, reason):
    require(isinstance(items, list) and len(items) == 1, reason)
    return items[0]


def full_time(status, *, require_period):
    typ = status.get("type", {})
    require(typ.get("name") == "STATUS_FULL_TIME" and typ.get("state") == "post" and typ.get("completed") is True
            and typ.get("shortDetail") == "FT" and typ.get("detail") == "FT", "result is not a regulation full-time final")
    require(status.get("period") == 2 if require_period else status.get("period") in (None, 2),
            "extra time or unidentified final period")


def sides(comp, *, final):
    teams = comp["competitors"]
    require(len(teams) == 2 and {x.get("homeAway") for x in teams} == {"home", "away"},
            "team orientations incomplete")
    ids, scores = {}, {}
    for team in teams:
        side, team_id = team["homeAway"], team.get("id")
        require(isinstance(team_id, str) and team_id.isascii() and team_id.isdigit()
                and team_id == team["team"].get("id"), "inconsistent team id")
        ids[side] = team_id
        require(not any(team.get(k) is not None for k in ("shootoutScore", "aggregateScore")),
                "aggregate or shootout score outside result scope")
        if final:
            score = team.get("score")
            require(isinstance(score, str) and score.isascii() and score.isdigit()
                    and str(int(score)) == score, "invalid regulation score")
            scores[side] = int(score)
    require(ids["home"] != ids["away"], "duplicate ESPN team identity")
    return ids, scores


def competition(header, event_id, kickoff):
    comp = only(header["competitions"], "multiple or missing competitions")
    require(header.get("id") == comp.get("id") == event_id and moment(comp["date"]) == kickoff,
            "ESPN event or kickoff mismatch")
    require(not any(container.get(k) is True for container in (header, comp) for k in
                    ("cancelled", "canceled", "postponed", "abandoned", "forfeit", "shootout")),
            "non-regulation event status")
    notes = (n.get("text", "") for node in (comp, header) for n in node.get("notes", []) if isinstance(n, dict))
    require(not any(re.search(r"\b(?:postponed|cancelled|canceled|abandoned|forfeited|penalty shootout|after extra time)\b",
                              text, re.I) for text in notes), "non-regulation event note")
    return comp


def verify_final(fixture, model, sealed, pre, board, summary, report_sha, models_sha):
    league, league_id = LEAGUES[model["league"]]
    event_id = model["espn_event"]
    kickoff = moment(model["kickoff_utc"])
    require(fixture["info"]["league"] == model["league"] and moment(fixture["kickoff"]) == kickoff
            and all(fixture["info"][s] == model[s] for s in ("home", "away")), "runtime fixture mismatch")
    require(sealed["fixture_id"] == fixture["id"] and sealed["revision"] == fixture["revision"]
            and moment(sealed["kickoff"]) == kickoff and sealed["espn_sha256"] == pre.sha
            and sealed["source_report_sha256"] == report_sha and sealed["model_file_sha256"] == models_sha
            and model["espn_status"] == "STATUS_SCHEDULED", "frozen pregame evidence mismatch")
    checked = moment(sealed["espn_at"])
    require(checked == moment(model["espn_verified_utc"]) and pre.observed <= checked < kickoff
            and min(board.observed, summary.observed) > kickoff, "pregame/final clock mismatch")
    for wire in (pre, summary):
        header = wire.payload["header"]
        require(header.get("timeValid") is True and header["league"]["slug"] == league
                and header["league"]["id"] == league_id and header["league"].get("isTournament") is False,
                "summary league or scheduled time uncertain")
    sc_league = only(board.payload["leagues"], "ambiguous scoreboard league")
    require((sc_league["slug"], sc_league["id"]) == (league, league_id), "scoreboard league mismatch")
    event = only([e for e in board.payload["events"] if e.get("id") == event_id], "scoreboard event missing or repeated")
    require(moment(event["date"]) == kickoff, "scoreboard fixture time mismatch")
    p = competition(pre.payload["header"], event_id, kickoff)
    preg = p["status"]["type"]
    require(preg.get("name") == "STATUS_SCHEDULED" and preg.get("state") == "pre" and preg.get("completed") is False,
            "retained forecast summary is not pregame")
    b = competition(event, event_id, kickoff)
    s = competition(summary.payload["header"], event_id, kickoff)
    require(b.get("timeValid") is True, "scoreboard time not confirmed")
    full_time(event["status"], require_period=True)
    full_time(b["status"], require_period=True)
    full_time(s["status"], require_period=False)
    fmt = summary.payload["format"]["regulation"]
    require(fmt["periods"] == 2 and fmt["clock"] == 2700 and fmt["slug"] == "half", "unknown regulation format")
    ids, _ = sides(p, final=False)
    board_ids, board_score = sides(b, final=True)
    summary_ids, summary_score = sides(s, final=True)
    require(ids == model["espn_team_ids"] == board_ids == summary_ids, "home/away ESPN identifiers differ")
    require(board_score == summary_score, "scoreboard and summary scores differ")
    return {
        "basis": "espn_research_final", "result_scope": "regulation_90_plus_stoppage", "fixture_id": fixture["id"],
        "revision": fixture["revision"], "kickoff": iso(kickoff), "league": model["league"],
        "home": model["home"], "away": model["away"], "home_score": board_score["home"], "away_score": board_score["away"],
        "official_event_id": event_id, "espn_league": league, "espn_league_id": league_id,
        "home_id": ids["home"], "away_id": ids["away"], "observed_at": iso(max(board.observed, summary.observed)),
        "pregame_report_sha256": report_sha, "pregame_model_file_sha256": models_sha,
        "prematch_summary_sha256": pre.sha, "prematch_summary_observed_at": iso(checked),
        "prematch_summary_received_at": iso(pre.observed), "prematch_receipt_sha256": digest(pre.receipt_body),
        "scoreboard_sha256": board.sha, "summary_sha256": summary.sha,
        "scoreboard_receipt_sha256": digest(board.receipt_body), "summary_receipt_sha256": digest(summary.receipt_body),
        "scoreboard_observed_at": iso(board.observed), "summary_observed_at": iso(summary.observed),
    }


def save_once(conn, key, value):
    row = conn.execute(
        "INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING cache_key",
        (key, jsonb(value)),
    ).fetchone()
    return row is not None


def saved_value(conn, key):
    row = conn.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()
    return row["payload"] if row else None


def wire_doc(blob):
    return {"encoding": "gzip+base64", "bytes": len(blob), "sha256": digest(blob),
            "body": base64.b64encode(gzip.compress(blob, mtime=0)).decode("ascii")}


def read_wire(data):
    require(data["encoding"] == "gzip+base64", "unsupported evidence encoding")
    raw = gzip.decompress(base64.b64decode(data["body"], validate=True))
    require(len(raw) == data["bytes"] and digest(raw) == data["sha256"], "stored wire does not verify")
    return raw


def retain_batch(conn, records, originals):
    """One transaction publishes the evidence and facts. Repeats preserve their original recorded_at."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (PREFIX,))
    now = moment(conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"])
    stored = []
    for sha, raw in originals.items():
        key = PREFIX + "wire/" + sha
        require(sha == digest(raw), "original digest mismatch")
        existing = saved_value(conn, key)
        if existing is None and not save_once(conn, key, wire_doc(raw)):
            existing = saved_value(conn, key)
        if existing is not None:
            require(read_wire(existing) == raw, "conflicting immutable raw evidence")
    for item in records:
        require(moment(item["observed_at"]) <= now, "cannot record a future observation")
        key = PREFIX + "verified/" + item["fixture_id"] + "/" + str(item["revision"])
        packet = dict(item, recorded_at=iso(now))
        if not save_once(conn, key, packet):
            previous = saved_value(conn, key)
            require({k: v for k, v in previous.items() if k != "recorded_at"} == item,
                    "conflicting immutable final result")
            packet = previous
        stored.append(packet)
    return stored


def import_finals(conn, pregame_dir, final_dir, *, write):
    models_raw = (pregame_dir / "soccer" / "models.json").read_bytes()
    report_raw = (pregame_dir / "report.json").read_bytes()
    models = json.loads(models_raw)
    originals = {digest(data): data for data in (models_raw, report_raw)}
    records, boards, event_ids = [], {}, set()
    with conn.transaction():
        for fixture_id, model in models.items():
            league = LEAGUES[model["league"]][0]
            event = model["espn_event"]
            require(isinstance(event, str) and event.isascii() and event.isdigit() and event not in event_ids,
                    "duplicate or invalid event binding")
            event_ids.add(event)
            row = conn.execute("SELECT id,revision,kickoff,info FROM football_notify.fixture WHERE id=%s", (fixture_id,)).fetchone()
            require(row is not None, "missing bound fixture")
            sealed = saved_value(conn, SEALED + fixture_id + "/" + str(row["revision"]))
            require(sealed is not None, "missing frozen forecast for this fixture revision")
            day = moment(row["kickoff"]).strftime("%Y%m%d")
            if (league, day) not in boards:
                boards[league, day] = load_wire(final_dir, "scoreboard-" + league, league, "scoreboard",
                                               {"dates": [day], "limit": ["100"]})
            board = boards[league, day]
            pre = load_wire(pregame_dir / "soccer", "summary-" + event, league, "summary", {"event": [event]})
            summary = load_wire(final_dir, "summary-" + event, league, "summary", {"event": [event]})
            for wire in (pre, board, summary):
                originals[wire.sha] = wire.body
                originals[digest(wire.receipt_body)] = wire.receipt_body
            records.append(verify_final(row, model, sealed, pre, board, summary, digest(report_raw), digest(models_raw)))
        require(bool(records), "no bound fixtures")
        if write:
            records = retain_batch(conn, records, originals)
    return {"fixture_count": len(records), "original_count": len(originals), "original_bytes": sum(map(len, originals.values())),
            "fixtures": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pregame-dir", required=True, type=Path)
    parser.add_argument("--final-dir", required=True, type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    from football_store import connect
    with connect(read_only=not args.write) as conn:
        result = import_finals(conn, args.pregame_dir, args.final_dir, write=args.write)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
