"""Desk bounds claude-cli requests through a pre-spawn admission and the CLI output cap."""

import io
import json
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from src.config.accessor import get_env_config
from src.desk import lead_budget
from src.desk.lead_receipts import _chat_with_usage
from src.kernel.contracts import LLMResponse
from src.product.tool_policy import ToolPolicy
from src.providers import claude_cli, registry
from src.providers.bounded import AdmissionScoped


class _Policy:
    def offered_tools(self, tools, legacy_defaults=True):
        return tools

    def screen_calls(self, calls, names, legacy_defaults=True):
        return calls, []


def _final(text="done", output_tokens=7):
    return {"structured_output": {"action": "final", "content": text},
            "usage": {"input_tokens": 11, "output_tokens": output_tokens}}


def _decide(monkeypatch, payloads, **kwargs):
    calls = []

    def run_cli(**options):
        calls.append(options)
        return payloads.pop(0)

    monkeypatch.setattr(claude_cli, "_run_cli", run_cli)
    decision = claude_cli._decide(
        policy=_Policy(), model="m", messages=[{"role": "user", "content": "hi"}], tools=[],
        timeout=60, cancel_event=threading.Event(), **kwargs,
    )
    return decision, calls


def test_admission_runs_before_the_cli_with_the_quoted_limit(monkeypatch):
    order = []
    payloads = [_final()]
    _, calls = _decide(monkeypatch, payloads, max_output_tokens=512,
                       admission=lambda size, cap: order.append((cap, len(payloads))))
    assert order == [(512, 1)] and calls[0]["max_output_tokens"] == 512


def test_refused_admission_never_starts_the_cli(monkeypatch):
    def refuse(size, cap):
        raise ValueError("over budget")

    with pytest.raises(ValueError, match="over budget"):
        _decide(monkeypatch, [_final()], max_output_tokens=64, admission=refuse)


def test_admitted_decision_is_not_retried(monkeypatch):
    empty = {"structured_output": {"action": "final", "content": ""}, "usage": {}}
    with pytest.raises(RuntimeError, match="without content"):
        _decide(monkeypatch, [empty, _final()], max_output_tokens=64, admission=lambda size, cap: None)


def test_output_limit_maps_to_length(monkeypatch):
    limited = {"output_limited": True, "usage": {"input_tokens": 5, "output_tokens": 64}}
    decision, _ = _decide(monkeypatch, [limited], max_output_tokens=64)
    assert decision.finish_reason == "length"
    assert decision.usage["output_tokens"] == 64


class _StreamProc:
    """Popen stand-in that replays stream-json events and records a kill."""

    def __init__(self, events, returncode=0):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in events))
        self.stderr = io.StringIO("")
        self.returncode = returncode
        self.killed = False

    def kill(self):
        self.killed = True

    def wait(self):
        return self.returncode


def _run(monkeypatch, proc, cap=None, seen=None):
    def popen(cmd, **options):
        if seen is not None:
            seen.update(options["env"], cmd=cmd)
        return proc

    monkeypatch.setattr(claude_cli, "resolve_claude_cli", lambda env=None: "claude")
    monkeypatch.setattr(claude_cli.subprocess, "Popen", popen)
    return claude_cli._run_cli(system="s", user_input="u", allow_tools=False, model="m", timeout=30,
                               cancel_event=threading.Event(), environment={}, max_output_tokens=cap)


_RESULT = {"type": "result", "is_error": False, "structured_output": {"action": "final", "content": "x"},
           "usage": {"input_tokens": 3, "output_tokens": 4}}


def _assistant(output_tokens=1):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "…"}],
                                             "usage": {"input_tokens": 9, "output_tokens": output_tokens}}}


_CONTINUE = {"type": "user", "message": {"content": [
    {"type": "text", "text": "Output token limit hit. Resume directly — no apology."}]}}


def test_cli_child_streams_with_the_output_cap(monkeypatch):
    seen = {}
    payload = _run(monkeypatch, _StreamProc([_assistant(), _RESULT]), cap=256, seen=seen)
    assert seen[claude_cli._MAX_OUTPUT_ENV] == "256"
    assert "stream-json" in seen["cmd"]
    assert payload["structured_output"]["content"] == "x"


def test_continuation_past_the_cap_is_stopped_at_one_reply(monkeypatch):
    proc = _StreamProc([_assistant(5), _CONTINUE, _assistant(5), _CONTINUE, _RESULT])
    payload = _run(monkeypatch, proc, cap=64)
    assert proc.killed
    assert payload["output_limited"] is True
    assert payload["usage"] == {"input_tokens": 9, "output_tokens": 64}


def test_continuation_marker_is_ignored_without_a_cap(monkeypatch):
    proc = _StreamProc([_assistant(), _CONTINUE, _assistant(), _RESULT])
    payload = _run(monkeypatch, proc)
    assert not proc.killed and payload["structured_output"]["content"] == "x"


def test_cli_limit_error_is_reported_as_limited(monkeypatch):
    error = {"type": "result", "is_error": True, "usage": {"output_tokens": 64},
             "result": "Claude response exceeded the 64 output token maximum."}
    payload = _run(monkeypatch, _StreamProc([error], returncode=1), cap=64)
    assert payload["output_limited"] is True


def test_a_child_filling_stderr_does_not_stall_the_stream(monkeypatch):
    child = ("import json, sys; sys.stderr.write('x' * 200000); sys.stderr.flush(); "
             f"print(json.dumps({_RESULT!r}))")
    real_popen = subprocess.Popen
    monkeypatch.setattr(claude_cli, "resolve_claude_cli", lambda env=None: "claude")
    monkeypatch.setattr(claude_cli.subprocess, "Popen",
                        lambda cmd, **options: real_popen([sys.executable, "-c", child], **options))
    payload = claude_cli._run_cli(system="s", user_input="u", allow_tools=False, model="m", timeout=10,
                                  cancel_event=threading.Event(), environment={}, max_output_tokens=64)
    assert payload["structured_output"]["content"] == "x"


def test_stream_without_result_reports_stderr(monkeypatch):
    proc = _StreamProc([_assistant()], returncode=1)
    proc.stderr.write("boom")
    proc.stderr.seek(0)
    with pytest.raises(RuntimeError, match="no result message"):
        _run(monkeypatch, proc, cap=64)


def _cli():
    return claude_cli.ClaudeCliLLM(policy=ToolPolicy.from_config(get_env_config()), model="m")


def _model(llm, requests):
    class _Model:
        _llm = llm

        def chat(self, messages, tools=None, timeout=None):
            for size in requests:
                llm._admission(size, 32)
            return LLMResponse(content="ok")

    return _Model()


def test_claude_cli_is_an_admission_scoped_provider():
    assert isinstance(_cli(), AdmissionScoped)


def test_desk_admits_a_cli_request_once_through_the_provider_scope():
    llm, admitted = _cli(), []
    response = _chat_with_usage(_model(llm, [10]), [], admit=lambda size, cap: admitted.append((size, cap)))
    assert response.content == "ok" and admitted == [(10, 32)]
    assert llm._admission is None


def test_a_second_cli_request_in_one_scope_is_refused():
    llm = _cli()
    with pytest.raises(RuntimeError, match="additional request"):
        _chat_with_usage(_model(llm, [10, 10]), [], admit=lambda size, cap: None)
    assert llm._admission is None


def test_cli_output_without_admission_is_refused():
    with pytest.raises(RuntimeError, match="without pre-send admission"):
        _chat_with_usage(_model(_cli(), []), [], admit=lambda size, cap: None)


def test_bound_copy_shares_the_scope():
    llm, admitted = _cli(), []
    with llm.admitted(lambda size, cap: admitted.append(size)):
        llm.bind_tools([])._admission(7, 32)
    assert admitted == [7]


def test_desk_capability_declarations_match_the_former_backend_lists():
    former = {"openai_compatible", "anthropic", "deepseek", "claude_cli"}
    for row in registry._catalog():
        for name in (row["name"], *row.get("aliases", ())):
            caps = registry.get_provider_capabilities(name, "")
            assert caps.desk_output_cap == (caps.backend in former), name
            assert caps.metered_usage == (caps.backend != "claude_cli"), name


def _reservation(advisory):
    return lead_budget._Reservation("r", "lead", 10, 100, "research", 40, 50, None, advisory)


def _overrun():
    return {"input_tokens": 500, "output_tokens": 400}


@pytest.mark.parametrize(("advisory", "reason"), [
    (True, None), (False, "Provider usage exceeded the Desk request reservation"),
])
def test_only_unmetered_overruns_are_merely_logged(caplog, advisory, reason):
    account = SimpleNamespace(_reason=None, _exceeds_reservation=lead_budget.RunAccounting._exceeds_reservation)
    lead_budget.RunAccounting._check_reservation(account, _reservation(advisory), _overrun())
    assert account._reason == reason
    assert ("exceeded its reservation" in caplog.text) is advisory


def test_desk_model_rejects_a_malformed_effort():
    with pytest.raises(ValueError, match="reasoning_effort"):
        lead_budget.DeskModel(None, None, None, "lead", None, 1, None, None,
                              evidence_label=None, input_calibration=None, reasoning_effort="low; rm")
