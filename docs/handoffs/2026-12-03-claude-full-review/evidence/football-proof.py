"""Offline closing-quote probe. Put the pinned source tree on PYTHONPATH and run with -B."""

import io
import json
import sys
from contextlib import nullcontext, redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit


class OfflineViolation(BaseException):
    pass


def block_socket(event, args):
    if event.startswith("socket."):
        raise OfflineViolation("real socket disabled")


sys.addaudithook(block_socket)

from polymarket_alpha_lab.papersim import euro_soccer_store, fotmob
from polymarket_alpha_lab.papersim.football_evidence import __main__ as command, collect, service
from polymarket_alpha_lab.papersim.football_scan import calendar_access, database


COMMIT = "3b9ead10e95fd0f08084bbff0bbec4f92f8e184e"
SOURCE_BLOBS = {
    command: "3571d91d0b2f1e8355e770597fca615fb0eae163",
    service: "cbc56d420b17df60b56e65c5d321f8b5385fd439",
    collect: "acd66077aab1a6d24830d115be6d40cace07ca4e",
    database: "e77a5e5ec621eb79a2872846aad7d76f5c240864",
    calendar_access: "92f9d188cf98bb239e2738f6de52adf8ba523b10",
    euro_soccer_store: "8b66b4944a08ef0421b4879519ea03699877d8d9",
    fotmob: "9983d3073a7734689e6757e9d188d0d40b91b085",
}
EPOCH = datetime(2030, 1, 1, tzinfo=UTC)


class Rows(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return self


class MemoryConnection:
    """SQL boundary for one already-tracked EPL contract and its closing work record."""

    def __init__(self):
        self.info = SimpleNamespace(transaction_status=SimpleNamespace(name="IDLE"))
        self.now = EPOCH
        self.contract = {"fixture_key": "synthetic", "fixture_revision": 1, "fixture_id": "910001",
                         "provider_league_id": "47", "team_ids": ["910002", "910003"],
                         "kickoff": EPOCH + timedelta(minutes=2)}
        self.cache = {}
        self.work = []
        self.pause_reads = 0
        self.pause_writes = 0

    def transaction(self):
        return nullcontext()

    def execute(self, query, params=()):
        statement = query if isinstance(query, str) else query.as_string()
        sql = " ".join(statement.split())
        if sql.startswith("SET TRANSACTION") or sql.startswith("SELECT pg_advisory_unlock"):
            return Rows()
        if "FROM pg_catalog.pg_class" in sql:
            indexes = {"football_forward_contract_kickoff", "football_forward_recommendation_kickoff"}
            return Rows({"name": n, "kind": "i" if n in indexes else "r"} for n in params[0])
        if sql.startswith("SELECT pg_try_advisory_lock"):
            return Rows([{"granted": True}])
        if sql.startswith("SELECT clock_timestamp()"):
            return Rows([{"at": self.now}])
        if sql.startswith("SELECT payload FROM football_notify.source_cache WHERE cache_key = %s"):
            self.pause_reads += 1
            return Rows([{"payload": self.cache[params[0]]}]) if params[0] in self.cache else Rows()
        if sql.startswith("INSERT INTO football_notify.source_cache"):
            self.pause_writes += 1
            self.cache.setdefault(params[0], params[1].obj)
            return Rows()
        if sql.startswith("INSERT INTO source_cache"):
            self.cache[params[0]] = params[1].obj
            return Rows()
        if "SELECT * FROM unmet" in sql or "AS forecast_phase" in sql:
            return Rows()
        if "SELECT * FROM pending WHERE fixture_number" in sql:
            if params[0] == "settle":
                return Rows()
            phase, start, stop, check_at = params
            assert phase == "close" and start == check_at
            if start < self.contract["kickoff"] <= stop and (not self.work or self.work[-1][1] <= check_at):
                return Rows([self.contract])
            return Rows()
        if sql.startswith("INSERT INTO football_notify.football_forward_work"):
            key, revision, phase, next_at, reason = params
            assert (key, revision, phase) == ("synthetic", 1, "close")
            self.work.append((reason, next_at, self.now))
            return Rows()
        raise OfflineViolation("unexpected SQL")


def run():
    for module, expected in SOURCE_BLOBS.items():
        data = Path(module.__file__).read_bytes()
        assert sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == expected

    memory = MemoryConnection()
    events = database.CalendarEvents(memory)
    calendar_access.CalendarAccess(events).record_refusal(
        "epl", 2029, EPOCH - timedelta(minutes=5), fotmob.FotMobSourceRefusal("http_refused", 429)
    )
    before = calendar_access.CalendarAccess(events).status()
    assert before["status"] == "paused" and before["http_status"] == 429
    reads_before, writes_before = memory.pause_reads, memory.pause_writes
    transport = []
    classified = []
    results = []

    def refuse(request, *, timeout):
        target = urlsplit(request.full_url)
        assert request.get_method() == "GET" and target.path.endswith("/matchDetails")
        assert target.query == "matchId=" + memory.contract["fixture_id"]
        transport.append(401)
        raise HTTPError(request.full_url, 401, "synthetic refusal", None, io.BytesIO())

    original_get = fotmob._http_get_json

    def observe_get(*args, **kwargs):
        try:
            return original_get(*args, **kwargs)
        except fotmob.FotMobSourceRefusal as error:
            classified.append([error.category, error.http_status])
            raise

    def in_memory(*, read_only):
        assert read_only is False
        return nullcontext(memory)

    with patch.object(service, "connect", in_memory), patch.object(fotmob.urllib.request, "urlopen", refuse), \
            patch.object(fotmob, "_http_get_json", observe_get):
        for offset in (0, 10, 26):
            memory.now = EPOCH + timedelta(seconds=offset)
            output = io.StringIO()
            calls_before = len(transport)
            with redirect_stdout(output):
                command.main([])
            result = json.loads(output.getvalue())
            results.append({"second": offset, "state": result["state"], "closing_fixtures": result["closing_fixtures"],
                            "closing_quotes": result["closing_quotes"], "mock_http_calls": len(transport) - calls_before})

    reads, writes = memory.pause_reads - reads_before, memory.pause_writes - writes_before
    after = calendar_access.CalendarAccess(events).status()
    work = [{"reason": reason, "retry_after_seconds": int((retry - logged).total_seconds())}
            for reason, retry, logged in memory.work]
    assert all(r["state"] == "collected" and r["closing_quotes"] == 0 for r in results)
    assert [(r["closing_fixtures"], r["mock_http_calls"]) for r in results] == [(1, 1), (0, 0), (1, 1)]
    assert transport == [401, 401] and classified == [["http_refused", 401]] * 2
    assert before == after and reads == writes == 0
    assert work == [{"reason": "source_pending", "retry_after_seconds": 25}] * 2
    return {"commit": COMMIT, "scope": database.CALENDAR_SCOPE, "scenario": "synthetic_epl_closing_contract",
            "initial_scan_pause_http_status": before["http_status"], "runs": results,
            "transport_classifications": classified, "closing_work": work, "evidence_cli_pause_reads": reads,
            "evidence_cli_pause_writes": writes, "scan_pause_same_after": before == after,
            "database": "memory_double", "transport": "in_process_mock", "real_sockets": 0}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
