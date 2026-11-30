"""Exercise the real pytest reporting hooks using an isolated synthetic collection."""

import json
import os
from pathlib import Path
import subprocess
import sys


PLUGIN_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"


def run_collection(directory, source, *flags):
    (directory / "test_synthetic.py").write_text(source, encoding="utf-8")
    evidence = directory / "failure-evidence.jsonl"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "pytest_failure_evidence",
         "--tb=long", "--show-capture=all", "--capture=fd", "-o", "verbosity_assertions=2",
         "--failure-evidence", str(evidence), *flags, "test_synthetic.py"],
        cwd=directory, env={**os.environ, "PYTHONPATH": str(PLUGIN_DIRECTORY),
                            "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True, timeout=60,
    )
    rows = [json.loads(line) for line in evidence.read_text().splitlines()] if evidence.exists() else []
    return result.returncode, rows


def test_failure_evidence_keeps_the_trace_and_every_captured_phase(tmp_path):
    result, rows = run_collection(tmp_path, """
import logging
import sys
import pytest

@pytest.fixture
def prepared():
    print("setup output")
    yield
    print("teardown output")

def inner():
    raise ValueError("first line\\nlast line")

def test_case(prepared):
    print("call output")
    print("call error", file=sys.stderr)
    logging.warning("captured log")
    inner()
""")
    assert result == 1
    failure, teardown, end = rows
    assert end == {"type": "sessionfinish", "pytest_exit": 1, "failure_reports": 1}
    assert failure["node_id"] == "test_synthetic.py::test_case"
    assert failure["phase"] == "call"
    assert "inner()" in failure["traceback"] and "ValueError: first line" in failure["traceback"]
    assert "last line" in failure["traceback"]
    sections = {section["title"]: section["content"] for section in teardown["captured_sections"]}
    assert sections["Captured stdout setup"] == "setup output\n"
    assert sections["Captured stdout call"] == "call output\n"
    assert sections["Captured stderr call"] == "call error\n"
    assert sections["Captured stdout teardown"] == "teardown output\n"
    assert "captured log" in sections["Captured log call"]
    assert (tmp_path / "failure-evidence.jsonl").stat().st_mode & 0o077 == 0


def test_call_and_teardown_failures_both_survive(tmp_path):
    result, rows = run_collection(tmp_path, """
import pytest
@pytest.fixture
def prepared():
    yield
    raise RuntimeError("second failure")
def test_case(prepared):
    assert False, "first failure"
""")
    assert result == 1
    assert [(row["phase"], row["outcome"]) for row in rows[:-1]] == [
        ("call", "failed"), ("teardown", "failed")]
    assert "first failure" in rows[0]["traceback"] and "second failure" in rows[1]["traceback"]
    assert rows[-1]["failure_reports"] == 2


def test_collection_error_is_retained(tmp_path):
    result, rows = run_collection(tmp_path, 'raise RuntimeError("collection signal")\n')
    assert result == 2
    assert rows[0]["phase"] == "collection" and "collection signal" in rows[0]["traceback"]
    assert rows[-1]["failure_reports"] == 1


def test_setup_failure_redacts_values_without_losing_neighboring_lines(tmp_path):
    result, rows = run_collection(tmp_path, """
import pytest
@pytest.fixture
def setup_failure():
    print("first")
    print("password=" + "".join(["made", "up"]))
    print("mailbox " + "local" + "@" + "test.invalid")
    print("last")
    raise RuntimeError("setup signal")
def test_case(setup_failure): pass
""")
    assert result == 1
    fail, _, end = rows
    assert fail["phase"] == "setup" and end["failure_reports"] == 1
    output = fail["captured_sections"][0]["content"]
    assert output == "first\npassword=[redacted]\nmailbox [email]\nlast\n"


def test_passing_and_skipped_nodes_leave_only_the_completion_record(tmp_path):
    result, rows = run_collection(tmp_path, """
import pytest
def test_ok():
    print("ignored")
def test_skip():
    pytest.skip("synthetic")
""")
    assert result == 0
    assert rows == [{"type": "sessionfinish", "pytest_exit": 0, "failure_reports": 0}]
    assert run_collection(tmp_path, "def test_case(): pass\n")[0] == 4
    assert [json.loads(line) for line in (tmp_path / "failure-evidence.jsonl").read_text().splitlines()] == rows
