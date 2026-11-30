"""Retain full pytest diagnostics for failed tests in an isolated audit run."""

import ipaddress
import json
import os
from pathlib import Path
import re

import pytest


_PRIVATE_KEY = re.compile(
    r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----[\s\S]*?(?:-----END \1-----|\Z)")
_URI = re.compile(r"(?i)\b((?:https?|postgres(?:ql)?|ssh)://)[^\s/\x22'<>]+")
_EMAIL = re.compile(r"[\w.!%+\-]+@[\w.\-]+\.[A-Za-z]{2,}")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_CREDENTIAL = re.compile(
    r"\b(?:gh[pousr]_[\w]+|github_pat_[\w]+|AKIA[A-Z0-9]{16}|sk-[\w-]{24,})\b")
_AUTH = re.compile(r"(?i)\b(Bearer|Basic)[ \t]+[\w.+/=_-]+")
_FIELD = re.compile(
    r"""(?ix)(?<!\w)((?:api[_-]?key|access[_-]?token|password|passwd|secret|token|
        recipient(?:[_-]?id)?|chat[_-]?id|machine[_-]?id|host(?:name)?|port)\b
        ['"]?\s*[:=]\s*)(?:'[^'\n]*'|"[^"\n]*"|[^\s,'";)\]}]+)""")


def _mask_ipv6(match):
    candidate = match.group()
    if candidate == "::":
        return candidate
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return candidate
    return "[address]"


def safe_output(text):
    text = _PRIVATE_KEY.sub("[private key]", text)
    text = _URI.sub(r"\1[endpoint]", text)
    text = _EMAIL.sub("[email]", text)
    text = _IPV4.sub("[address]", text)
    text = _IPV6.sub(_mask_ipv6, text)
    text = _CREDENTIAL.sub("[credential]", text)
    text = _AUTH.sub(r"\1 [credential]", text)
    return _FIELD.sub(r"\1[redacted]", text)


def pytest_addoption(parser):
    parser.addoption("--failure-evidence", metavar="NEW_FILE", help=__doc__)


def pytest_configure(config):
    target = config.getoption("--failure-evidence")
    if target is None:
        return
    if config.option.tbstyle != "long" or config.option.showcapture != "all":
        raise pytest.UsageError("Failure evidence requires --tb=long --show-capture=all")
    if config.option.capture != "fd":
        raise pytest.UsageError("Failure evidence requires --capture=fd")
    if config.get_verbosity("assertions") < 2:
        raise pytest.UsageError("Failure evidence requires -o verbosity_assertions=2")
    path = Path(target)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        stream = os.fdopen(descriptor, "w", encoding="utf-8")
    except OSError as exc:
        raise pytest.UsageError("Cannot exclusively create the failure evidence file") from exc
    config.pluginmanager.register(FailureEvidence(stream))


class FailureEvidence:
    def __init__(self, stream):
        self.stream = stream
        self.failed_nodes = set()
        self.failure_reports = 0

    def write(self, row):
        self.stream.write(json.dumps(row, ensure_ascii=True) + "\n")
        self.stream.flush()

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed_nodes.add(report.nodeid)
            self.record(report, report.when)
        elif report.when == "teardown" and report.nodeid in self.failed_nodes:
            self.record(report, report.when)
        if report.when == "teardown":
            self.failed_nodes.discard(report.nodeid)

    def pytest_collectreport(self, report):
        if report.failed:
            self.record(report, "collection")

    def record(self, report, phase):
        self.failure_reports += int(report.failed)
        self.write({
            "type": "report",
            "node_id": safe_output(report.nodeid),
            "phase": phase,
            "outcome": report.outcome,
            "traceback": safe_output(report.longreprtext),
            "captured_sections": [
                {"title": safe_output(title), "content": safe_output(content)}
                for title, content in report.sections
            ],
        })

    def pytest_sessionfinish(self, session, exitstatus):
        self.write({"type": "sessionfinish", "pytest_exit": int(exitstatus),
                    "failure_reports": self.failure_reports})

    def pytest_unconfigure(self, config):
        self.stream.close()
