import http.server
import json
import os
import shutil
import sys
import threading

import pytest

from polymarket_alpha_lab.papersim import news_iteration_codex as codex


PACKET = {"evidence": [{"id": "fixture-A", "status": "source_missing"}]}
ANSWER = {"candidate": "team_baseline", "evidence_ids": ["fixture-A"], "reason": "No verified pregame player report."}


def stream(answer, *extra, startup=()):
    events = [{"type": "thread.started"}, *startup, {"type": "turn.started"}, *extra,
              {"type": "item.completed", "item": {"type": "agent_message", "id": "final", "text": json.dumps(answer)}},
              {"type": "turn.completed"}]
    return b"\n".join(json.dumps(item).encode() for item in events)


def test_valid_response_is_bound_to_supplied_evidence(monkeypatch):
    captured = []
    def respond(prompt, ids, timeout):
        captured.append((prompt, ids, timeout))
        return stream(ANSWER)
    monkeypatch.setattr(codex, "_invoke", respond)
    assert codex.review_packet(PACKET, timeout_seconds=10) == ANSWER
    assert captured[0][0].endswith(b'{"evidence":[{"id":"fixture-A","status":"source_missing"}]}')
    assert captured[0][1:] == (["fixture-A"], 10)
    schema = codex._schema(["fixture-A"])["properties"]
    assert schema["evidence_ids"]["items"]["enum"] == ["fixture-A"]
    assert schema["evidence_ids"]["minItems"] == schema["evidence_ids"]["maxItems"] == 1
    assert schema["reason"]["maxLength"] == codex.MAX_REASON
    assert b"at most 300 characters" in captured[0][0]


@pytest.mark.parametrize("answer", [
    dict(ANSWER, candidate="runtime_action"), dict(ANSWER, evidence_ids=[]),
    dict(ANSWER, evidence_ids=["unknown"]), dict(ANSWER, evidence_ids=["fixture-A", "fixture-A"]),
    dict(ANSWER, reason=" "), dict(ANSWER, reason="a\nb"), dict(ANSWER, reason="A" * 481),
    dict(ANSWER, command="something"), {"candidate": "adaptive_mix"},
])
def test_invalid_or_unbound_responses_fail_closed(answer):
    with pytest.raises(codex.CodexReviewError, match="codex_response_invalid"):
        codex._decode(stream(answer), {"fixture-A"})


def test_rejects_tools_turn_errors_extra_messages_and_duplicate_json_keys():
    for item in ({"type": "command_execution"}, {"type": "mcp_tool_call"}, {"type": "web_search"},
                 {"type": "agent_message", "text": "unbound second answer"},
                 {"type": "error", "id": "bad", "message": "turn error"}):
        with pytest.raises(codex.CodexReviewError, match="codex_response_invalid"):
            codex._decode(stream(ANSWER, {"type": "item.completed", "item": item}), {"fixture-A"})
    startup_warning = {"type": "item.completed", "item": {"type": "error", "id": "diagnostic", "message": "bounded startup diagnostic"}}
    assert codex._decode(stream(ANSWER, startup=(startup_warning,)), {"fixture-A"}) == ANSWER
    duplicate = stream(ANSWER).replace(b'"type": "turn.completed"', b'"type": "turn.started", "type": "turn.completed"')
    with pytest.raises(codex.CodexReviewError, match="codex_response_invalid"):
        codex._decode(duplicate, {"fixture-A"})


@pytest.mark.parametrize("invalid", [None, {}, {"evidence": []}, {"evidence": [None]},
                                     {"evidence": [{"id": "x"}, {"id": "x"}]},
                                     {"evidence": [{"id": "x"}], "weight": float("nan")}])
def test_bad_packets_never_launch(invalid, monkeypatch):
    monkeypatch.setattr(codex, "_invoke", lambda *_: pytest.fail("launched"))
    with pytest.raises(codex.CodexReviewError, match="codex_packet_invalid"):
        codex.review_packet(invalid)


def test_bounds_and_process_codes(tmp_path):
    with pytest.raises(codex.CodexReviewError, match="codex_packet_too_large"):
        codex.review_packet({"evidence": [{"id": "huge"}], "big": "a" * codex.MAX_PACKET_BYTES})
    with pytest.raises(codex.CodexReviewError, match="codex_timeout_invalid"):
        codex.review_packet(PACKET, timeout_seconds=True)
    with pytest.raises(codex.CodexReviewError) as error:
        codex._run_cli([sys.executable, "-c", "import sys; print('status 401 private-placeholder',file=sys.stderr);sys.exit(1)"],
                       b"one call", {"PATH":os.defpath}, tmp_path, 2)
    assert error.value.code == str(error.value) == "codex_auth_unavailable"
    with pytest.raises(codex.CodexReviewError, match="codex_output_limit"):
        codex._run_cli([sys.executable, "-c", "print('x'*200000)"], b"", {}, tmp_path, 2)
    with pytest.raises(codex.CodexReviewError, match="codex_timeout"):
        codex._run_cli([sys.executable, "-c", "import time; time.sleep(5)"], b"", {}, tmp_path, 1)


@pytest.mark.parametrize("provider_code,expected", [
    ("rate_limit_exceeded", "codex_rate_limited"), ("invalid_grant", "codex_auth_unavailable"),
    ("forbidden", "codex_provider_refused"),
])
def test_structured_failed_turn_keeps_terminal_classification_with_zero_exit(provider_code, expected):
    rows = [{"type": "thread.started"}, {"type": "turn.started"},
            {"type": "turn.failed", "error": {"code": provider_code}}]
    output = b"\n".join(json.dumps(row).encode() for row in rows)
    with pytest.raises(codex.CodexReviewError, match=expected):
        codex._decode(output, {"fixture-A"})

@pytest.mark.parametrize("reported,expected", [
    (b"codex-cli 0.172.1\n", "codex_version_mismatch"),
    (b"codex-cli 0.172.0\nextra", "codex_version_mismatch"),
    (None, "codex_version_unavailable"),
    (b"codex-cli 0.172.0\n", None),
])
def test_version_is_checked_with_empty_input_before_inference(monkeypatch, reported, expected):
    calls = []
    def validator(args, prompt, env, work, timeout):
        calls.append(args)
        if args[1:] == ["--version"]:
            assert prompt == b"" and timeout <= 5
            assert env["HOME"] == env["CODEX_HOME"] == str(work.parent)
            if reported is None:
                raise codex.CodexReviewError("codex_timeout")
            return reported
        return stream(ANSWER)
    monkeypatch.setattr(codex, "_cli", lambda: "fixture-cli")
    monkeypatch.setattr(codex, "_run_cli", validator)
    if expected:
        with pytest.raises(codex.CodexReviewError, match=expected):
            codex.review_packet(PACKET)
        assert calls == [["fixture-cli", "--version"]]
    else:
        assert codex.review_packet(PACKET) == ANSWER
        assert len(calls) == 2 and "exec" in calls[1]


@pytest.mark.parametrize("url", ["https://external.invalid/v1", "http://localhost:123/v1", "http://127.0.0.1:12/v1?key=secret",
                                 "http://user@127.0.0.1:12/v1", "not an address"])
def test_explicit_credential_free_gateway_is_local_and_has_no_identity(url):
    with pytest.raises(codex.CodexReviewError, match="codex_gateway_invalid"):
        codex._gateway_settings(url)


@pytest.mark.skipif(os.environ.get("PAL_TEST_SPORTS_CODEX_CLI") != "1" or not shutil.which("codex"),
                    reason="Explicit offline CLI protocol test requires installed Codex")
def test_native_provider_preserves_account_instructions_and_sends_no_tools(tmp_path, monkeypatch):
    """The installed CLI speaks to a disposable synthetic provider. No account or internet used."""
    requests = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_error(404)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(json.loads(raw))
            item = {"type":"message", "id":"msg_fixture", "role":"assistant", "status":"completed",
                    "content":[{"type":"output_text", "text":json.dumps(ANSWER), "annotations":[]}]}
            completed = {"id":"resp_fixture", "status":"completed", "output":[item],
                         "usage":{"input_tokens":10, "output_tokens":10, "total_tokens":20}}
            boundaries = [ ("response.created", {"response":{"id":"resp_fixture", "status":"in_progress"}}),
                           ("response.output_item.done", {"output_index":0, "item":item}),
                           ("response.completed", {"response":completed}) ]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event, fields in boundaries:
                self.wfile.write(f"event: {event}\ndata: {json.dumps({'type':event, **fields})}\n\n".encode())

    host = tmp_path / "original-host"
    host.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(host))
    monkeypatch.delenv("PAL_SPORTS_CODEX_BASE_URL", raising=False)
    (host/"AGENTS.md").write_text("PRIVATE_AGENTS_CANARY", encoding="utf-8")
    with http.server.ThreadingHTTPServer(("127.0.0.1",0), Handler) as server:
        (host/"config.toml").write_text(
            'model_provider="saved"\ndeveloper_instructions="PRIVATE_DEVELOPER_CANARY"\n'
            '[model_providers.saved]\nname="Fixture"\nwire_api="responses"\nrequires_openai_auth=false\n'
            f'base_url="http://127.0.0.1:{server.server_port}/v1"\n'
            'request_max_retries=0\nstream_max_retries=0\nsupports_websockets=false\n'
            '[mcp_servers.PRIVATE_MCP_CANARY]\ncommand="/bin/false"\n', encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            answer = codex.review_packet(PACKET, timeout_seconds=18)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert answer == ANSWER
    assert len(requests) == 1 and requests[0].get("tools", []) == []
    request = json.dumps(requests[0])
    assert "fixture-A" in request and "PRIVATE_AGENTS_CANARY" in request
    assert "PRIVATE_DEVELOPER_CANARY" not in request and "PRIVATE_MCP_CANARY" not in request
