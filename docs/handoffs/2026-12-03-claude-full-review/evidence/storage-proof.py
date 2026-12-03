"""Reproduce the history increment boundary from local Git objects, using Python 3.11+.

Run `python3 storage-proof.py --repo /path/to/checkout`. The JSON goes to standard
output unless an output file is explicitly supplied. No database is required.
"""

import argparse
import contextlib
from datetime import UTC, datetime, timedelta
from hashlib import sha1, sha256
import io
import json
import operator
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from types import ModuleType
from unittest.mock import patch


sys.dont_write_bytecode = True
PIN = "3b9ead10e95fd0f08084bbff0bbec4f92f8e184e"
START = datetime(2001, 1, 1, tzinfo=UTC)
SOURCES = ("study", "runtime")
INVENTORY = "tools/historical_replay/shared_history_alpha_inventory.py"
INCREMENT = "tools/historical_replay/shared_history_increment.py"
RESEARCH = "docs/paper-sim/research/shared-history-20261202/"
FIRST_RECEIPT = RESEARCH + "increment-20261202T014000Z.json"
SECOND_RECEIPT = RESEARCH + "increment-20261202T024000Z.json"
GIT_BLOBS = {
    INVENTORY: "ebb2c5371150e55fb62bf04fc3b733b41a6f9a83",
    INCREMENT: "d66f106c67cd7f3cda019bcd2f563d7398869ce4",
    FIRST_RECEIPT: "433962d3afccc96549cefbe8200a5e0819670394",
    SECOND_RECEIPT: "0a3d6bb15f7a2fb155f1164d018c3b1268c9d532",
}
COMPARE = {"=": operator.eq, "<": operator.lt, "<=": operator.le,
           ">": operator.gt, ">=": operator.ge}


def read_git_objects(repo):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    objects = {}
    for path, expected in GIT_BLOBS.items():
        result = subprocess.run(["git", "-C", str(repo), "-c", "protocol.allow=never",
                                 "cat-file", "blob", f"{PIN}:{path}"],
                                stdin=subprocess.DEVNULL, capture_output=True, env=env)
        if result.returncode:
            raise SystemExit(f"Local Git object missing: {PIN}:{path}")
        raw = result.stdout
        if sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != expected:
            raise RuntimeError(f"Git blob verification failed for {path}")
        objects[path] = raw
    return objects


def confine_extraction(output):
    """After the four Git reads, allow only explicit output-file writes and no network/processes."""
    def guard(event, args):
        if event.startswith(("socket.", "subprocess.")) or event in {"os.system", "os.exec", "os.posix_spawn"}:
            raise RuntimeError("External I/O is disabled during the probe")
        if event == "open":
            name, _, flags = args
            if flags & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR | os.O_APPEND):
                if not isinstance(name, (str, os.PathLike)) or Path(name).resolve() != output:
                    raise RuntimeError("Explicit output file required")
    sys.addaudithook(guard)


class Results(list):
    def fetchone(self):
        return self[0] if self else None


class ReadSnapshot:
    """Return rows from a frozen Python sequence for the SQL shapes used by this fixture."""

    def __init__(self, source, rows):
        self.source = source
        self.rows = tuple(dict(row) for row in rows)
        self.in_transaction = False
        self.readonly = False

    @contextlib.contextmanager
    def transaction(self):
        self.in_transaction = True
        try:
            yield
        finally:
            self.in_transaction = False

    def close(self):
        assert not self.in_transaction

    def execute(self, sql, values=()):
        assert self.in_transaction
        sql = " ".join(sql.split())
        if sql == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY":
            self.readonly = True
            return Results()
        assert self.readonly
        if sql.startswith("WITH envelopes AS MATERIALIZED"):
            # These synthetic direct snapshots include zero historical HTTP envelopes.
            assert self.source == "study" and "kind=ANY(%s) AND fetched_at<=%s" in sql
            kinds, through = values
            assert not any(row["kind"] in kinds and row["fetched_at"] <= through for row in self.rows)
            return Results()
        match = re.fullmatch(r"SELECT (.+?) FROM ([\w.]+) WHERE (.+?)(?: ORDER BY (\w+))?", sql)
        if not match:
            raise AssertionError(f"Unsupported source query: {sql}")
        projection, table, where, order = match.groups()
        expected_table = "papersim.snapshots" if self.source == "study" else "football_notify.paper_book_response"
        assert table == expected_table
        rows = list(self.rows)
        # Read field names, comparison directions and bound values from the pinned query.
        for clause, value in zip(where.split(" AND "), values, strict=True):
            predicate = re.fullmatch(r"(\w+)(<=|>=|<|>|=)%s", clause)
            if not predicate:
                raise AssertionError(f"Unsupported source predicate: {clause}")
            column, comparison = predicate.groups()
            rows = [row for row in rows if COMPARE[comparison](row[column], value)]
        if order:
            rows.sort(key=lambda row: row[order])
        if projection.startswith("COUNT(*)"):
            length = "byte_length" if self.source == "study" else "octet_length(raw_body)"
            assert projection == f"COUNT(*) AS n,COALESCE(SUM({length}),0) AS size"
            size = sum(row["byte_length"] if self.source == "study" else len(row["raw_body"]) for row in rows)
            result = (len(rows), size) if self.source == "study" else {"n": len(rows), "size": size}
            return Results([result])
        fields = projection.split(",")
        if self.source == "study":
            return Results(tuple(row[field] for field in fields) for row in rows)
        return Results({field: row[field] for field in fields} for row in rows)


@contextlib.contextmanager
def load_extractor(repo, objects, sources):
    """Load the two pinned modules verbatim. Bind both connector imports to Python rows."""
    module_names = ("tools", "tools.historical_replay", "polymarket_alpha_lab",
                    "polymarket_alpha_lab.papersim", "polymarket_alpha_lab.papersim.store_psycopg",
                    "tools.historical_replay.shared_openfootball_consumer")
    modules = {name: ModuleType(name) for name in module_names}
    store = modules["polymarket_alpha_lab.papersim.store_psycopg"]
    consumer = modules["tools.historical_replay.shared_openfootball_consumer"]
    consumer.STUDY = object()

    def study_snapshot(source):
        assert source is consumer.STUDY
        return ReadSnapshot("study", sources["study"])

    def runtime_snapshot(*, read_only):
        assert read_only
        return ReadSnapshot("runtime", sources["runtime"])

    store.connect_managed = study_snapshot
    store.connect_sports_paper_peer = runtime_snapshot
    loaded = []
    with patch.dict(sys.modules, modules), patch.object(socket, "gethostname", return_value=""):
        for path in (INVENTORY, INCREMENT):
            name = path.removesuffix(".py").replace("/", ".")
            module = ModuleType(name)
            module.__file__ = str(repo / path)
            module.__package__ = name.rpartition(".")[0]
            sys.modules[name] = module
            exec(compile(objects[path], module.__file__, "exec"), module.__dict__)
            loaded.append(module)
        yield tuple(loaded)


def add_synthetic(sources, labels, label, second):
    stamp = START + timedelta(seconds=second)
    for source in SOURCES:
        body = json.dumps([source, label]).encode()
        digest = sha256(body).hexdigest()
        labels[source][digest] = label
        if source == "study":
            row = {"kind": "papersim_probe", "content_sha256": digest, "byte_length": len(body),
                   "fetched_at": stamp, "source": "synthetic", "content": body}
        else:
            row = {"response_sha256": digest, "raw_body": body, "first_received_at": stamp}
        sources[source].append(row)


def run_window(modules, stage_dir, lower, upper, labels):
    inventory, increment = modules
    selected, memory_files = {}, {}

    def save(path, data):
        if memory_files.setdefault(path, data) != data:
            raise AssertionError("In-memory staging content changed")
        return sha256(data).hexdigest()

    def capture(source, stage):
        def wrapped(*args):
            result = stage(*args)
            selected[source] = sorted(labels[source][row["sha256"]] for row in result[1])
            return result
        return wrapped

    argv = ["history-increment", "--after", (START + timedelta(seconds=lower)).isoformat(),
            "--through", (START + timedelta(seconds=upper)).isoformat(), "--output", str(stage_dir)]
    with contextlib.ExitStack() as stack:
        for module in (increment, inventory):
            stack.enter_context(patch.object(module, "persist", save))
        stack.enter_context(patch.object(increment, "stage_study", capture("study", increment.stage_study)))
        stack.enter_context(patch.object(increment, "stage_books", capture("runtime", increment.stage_books)))
        stack.enter_context(patch.object(sys, "argv", argv))
        stdout = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        increment.main()
    summary = json.loads(stdout.getvalue())
    return {"window_seconds": [lower, upper], "selected": selected,
            "cumulative": {source: summary[source + "_cumulative"] for source in SOURCES},
            "pinned_cli_completed_including_its_count_and_byte_gate": True}


def recorded_boundary(objects):
    previous, following = (json.loads(objects[path]) for path in (FIRST_RECEIPT, SECOND_RECEIPT))
    before, after = previous["source_window"], following["source_window"]
    assert before["through_inclusive_utc"] == after["after_exclusive_utc"]
    adjacent = following["preceding_interval"]
    assert adjacent["adjacent_source_clocks_and_cumulative_counts_equal"]
    assert adjacent["catalog_sha256"] == previous["catalog_sha256"]
    assert adjacent["center_readback_sha256"] == previous["producer_center_readback_sha256"]
    totals = {}
    for source in SOURCES:
        key = source + "_cumulative"
        assert before[key]["upper"] == after[key]["lower"]
        totals[source] = before[key]["upper"]
    return {"shared_boundary_utc": before["through_inclusive_utc"],
            "recorded_cumulative_totals_on_both_sides": totals,
            "preceding_catalog_and_readback_digests_matched": True,
            "last_source_through_utc": after["through_inclusive_utc"],
            "last_receipt_verified_utc": following["verified_at_utc"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="repository containing the pinned Git objects")
    parser.add_argument("--output", type=Path, help="write JSON to this file; default is standard output")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled")
    repo = args.repo.resolve()
    output = args.output.resolve() if args.output else None
    objects = read_git_objects(repo)
    confine_extraction(output)
    sources = {source: [] for source in SOURCES}
    labels = {source: {} for source in SOURCES}
    stage_dir = repo.parent / "history-proof-unmaterialized"
    with load_extractor(repo, objects, sources) as modules:
        add_synthetic(sources, labels, "first", 4)
        first = run_window(modules, stage_dir, 0, 10, labels)
        add_synthetic(sources, labels, "late", 8)
        add_synthetic(sources, labels, "on-time", 15)
        second = run_window(modules, stage_dir, 10, 20, labels)
        third = run_window(modules, stage_dir, 20, 30, labels)

    boundary_delta = {}
    for source in SOURCES:
        assert first["selected"][source] == ["first"]
        assert second["selected"][source] == ["on-time"]
        assert third["selected"][source] == []
        old_upper = first["cumulative"][source]["upper"]
        new_lower = second["cumulative"][source]["lower"]
        boundary_delta[source] = {key: new_lower[key] - old_upper[key] for key in ("rows", "bytes")}
        assert boundary_delta[source] == {"rows": 1, "bytes": len(json.dumps([source, "late"]).encode())}
        assert third["cumulative"][source]["upper"]["rows"] == 3

    receipt = {
        "revision": PIN,
        "method": "The pinned CLI runs both staging functions, their SQL, the package builder and the "
                  "interval count/byte checks. Two pure Python row sources take frozen copies at extraction "
                  "time and apply comparisons from the original SQL to synthetic rows. A dictionary stores "
                  "staged packages in memory. The fixture contains only direct research snapshots and "
                  "runtime order-book bodies. This probe covers application selection and count logic.",
        "git_blob_ids": GIT_BLOBS,
        "setup": "A source row dated at second 8 becomes visible only after window 1 completed. A positive "
                 "control dated at second 15 becomes visible at that same stage.",
        "windows": [first, second, third],
        "second_lower_minus_first_upper": boundary_delta,
        "external_boundary_reconciliation_would_detect_delta": True,
        "tracked_adjacent_windows": recorded_boundary(objects),
        "source_references": [f"{INCREMENT}:{line}" for line in (113, 129, 233, 265, 273)] + [
            "docs/paper-sim/design/shared-history/reading.md:67",
            "docs/paper-sim/design/shared-history/reading.md:77",
            f"{SECOND_RECEIPT}:91",
        ],
    }
    encoded = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if output:
        output.write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)


if __name__ == "__main__":
    main()
