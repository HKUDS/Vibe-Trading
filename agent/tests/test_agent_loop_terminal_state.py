"""Regression tests for AgentRuntime terminal-state result dict (issue #114).

Before the fix, AgentRuntime.run() returned a dict missing the `reason` field
on the cancelled and max-iter-failed branches even though state.json on
disk recorded a useful reason. SessionService then surfaced
'Execution failed: unknown' to the chat UI.

These tests exercise both terminal paths with a stubbed LLM so the loop
exits without hitting any real API.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from src.agent.runtime import AgentRuntime
from src.providers.response import ProviderStreamError


class _StubLLMResponse:
    """Minimal stand-in for ChatLLM's response object."""

    def __init__(self) -> None:
        self.content = ""
        self.tool_calls: list[Any] = []
        self.reasoning_content: str | None = None
        self.has_tool_calls = False


class _StubLLMNoFinal:
    """LLM stub that always returns an empty answer with no tool calls.

    Triggers the 'pipeline did not complete' branch on the first iteration
    because `final_content` stays empty and no `metrics.csv` is written.
    """

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        return _StubLLMResponse()

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMWithUsage:
    model_name = "stub-model"

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        response = _StubLLMResponse()
        response.content = "done"
        response.usage_metadata = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        return response

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMSuccess:
    """LLM stub that records calls and returns a final answer."""

    def __init__(self) -> None:
        self.calls = 0

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        self.calls += 1
        response = _StubLLMResponse()
        response.content = "done"
        return response

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMCancelMidStream:
    """LLM stub that cancels the loop from inside the LLM call.

    Mimics the user pressing the cancel button while waiting on the
    provider; the loop must surface 'cancelled by user' to the UI.
    """

    def __init__(self, agent_ref: "list[AgentRuntime]") -> None:
        self._agent_ref = agent_ref

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        # Set _cancelled on the bound agent so the next loop iteration check
        # picks it up.  We still need a valid response so the current
        # iteration completes cleanly.
        self._agent_ref[0].activity.cancel.set()
        return _StubLLMResponse()

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMEmptyOnForcedText:
    """Tool call on the regular iteration, then an empty text-only reply on the
    forced last iteration; the retry after the nudge gets a real answer."""

    def __init__(self) -> None:
        self._text_calls = 0

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        resp = _StubLLMResponse()
        if tools is not None:
            resp.has_tool_calls = True
            resp.tool_calls = [
                type("TC", (), {"id": "tc_1", "name": "compact", "arguments": {}})()
            ]
            return resp
        self._text_calls += 1
        if self._text_calls == 1:
            return resp
        resp.content = "Final answer after the nudge."
        resp.has_tool_calls = False
        return resp

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


def _build_agent(llm: Any, max_iter: int = 3, tmp_run_dir: Path | None = None) -> AgentRuntime:
    """Build an AgentRuntime with a real (but empty) registry and a stub LLM."""
    from src.tools import build_registry
    from src.memory.store import MemoryStore

    pm = MemoryStore()
    agent = AgentRuntime(
        registry=build_registry(policy=ToolPolicy.from_config(get_env_config()), persistent_memory=pm, include_shell_tools=False),
        llm=llm,
        event_callback=None,
        max_iterations=max_iter,
        persistent_memory=pm,
    )
    if tmp_run_dir is not None:
        tmp_run_dir.mkdir(parents=True, exist_ok=True)
        agent.memory.run_dir = str(tmp_run_dir)
    return agent


def test_empty_model_response_returns_specific_reason(
    tmp_path: Path,
) -> None:
    """Two consecutive empty no-tool outputs fail with the specific reason.

    The first empty completion is retried with a nudge; the run fails on the
    second consecutive empty response, and the reason names that iteration.
    """
    agent = _build_agent(_StubLLMNoFinal(), max_iter=3, tmp_run_dir=tmp_path / "run")

    result = agent.run(user_message="anything")

    assert result["status"] == "failed"
    assert result["reason"].startswith("empty_model_response")
    assert "iteration 2" in result["reason"]
    assert result["iterations"] >= 1
    assert result["max_iterations"] == 3


def test_failed_turn_redacts_persisted_reason(tmp_path):
    llm = _StubLLMNoFinal()
    llm.model_name = "example?api_key=synthetic-marker"
    agent = _build_agent(llm, tmp_run_dir=tmp_path / "run")
    result = agent.run(user_message="test")
    state = json.loads((Path(result["run_dir"]) / "state.json").read_text())
    assert state["status"] == "failed"
    assert state["reason"] == result["reason"]
    assert "synthetic-marker" not in state["reason"]
    assert "empty_model_response" in state["reason"]


def test_cancelled_terminal_returns_reason(tmp_path: Path) -> None:
    """Cancelled-by-user runs must also surface a meaningful reason."""
    agent_ref: list[AgentRuntime] = []
    agent = _build_agent(
        _StubLLMCancelMidStream(agent_ref),
        max_iter=3,
        tmp_run_dir=tmp_path / "run",
    )
    agent_ref.append(agent)

    result = agent.run(user_message="anything")

    assert result["status"] == "cancelled"
    assert result["reason"] == "cancelled by user"
    assert result["max_iterations"] == 3


def test_cancel_before_first_run_is_not_cleared(tmp_path: Path) -> None:
    """A cancellation accepted while queued must stop before the LLM call."""
    llm = _StubLLMSuccess()
    agent = _build_agent(llm, max_iter=1, tmp_run_dir=tmp_path / "run")

    agent.cancel()
    cancelled = agent.run(user_message="stale request")

    assert cancelled["status"] == "cancelled"
    assert cancelled["reason"] == "cancelled by user"
    assert llm.calls == 0

    reused = agent.run(user_message="new request")

    assert reused["status"] == "success"
    assert llm.calls == 1


class _StubLLMCancelWithToolCalls:
    """LLM stub that cancels mid-stream while returning a tool-calling response.

    Mimics the user pressing Stop during the model's turn. The loop must end
    the run as cancelled WITHOUT executing the turn's tool calls (#229).
    """

    def __init__(self, agent_ref: "list[AgentRuntime]") -> None:
        self._agent_ref = agent_ref

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        self._agent_ref[0].activity.cancel.set()
        resp = _StubLLMResponse()
        resp.has_tool_calls = True
        resp.tool_calls = [SimpleNamespace(id="c1", name="get_market_data", arguments={})]
        return resp

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


def test_cancel_mid_stream_skips_tool_execution(tmp_path: Path) -> None:
    """Cancelling during the stream ends the run before any tool runs (#229)."""
    agent_ref: list[AgentRuntime] = []
    agent = _build_agent(
        _StubLLMCancelWithToolCalls(agent_ref),
        max_iter=3,
        tmp_run_dir=tmp_path / "run",
    )
    agent_ref.append(agent)

    processed = {"tools": False}
    original = agent.tools.process

    def _spy(*args: Any, **kwargs: Any):
        processed["tools"] = True
        return original(*args, **kwargs)

    agent.tools.process = _spy  # type: ignore[method-assign]

    result = agent.run(user_message="anything")

    assert result["status"] == "cancelled"
    assert result["reason"] == "cancelled by user"
    assert processed["tools"] is False


def test_session_service_renders_meaningful_error_from_result(tmp_path: Path) -> None:
    """End-to-end guard for the original UI symptom in #114: with the new
    `reason` field populated, `result.get('reason', 'unknown')` returns the
    meaningful string SessionService passes to attempt.mark_failed."""
    agent = _build_agent(_StubLLMNoFinal(), max_iter=2, tmp_run_dir=tmp_path / "run")

    result = agent.run(user_message="anything")
    ui_error = result.get("reason", "unknown")

    assert ui_error != "unknown"
    assert "empty_model_response" in ui_error
    assert "iteration 2" in ui_error


def test_usage_metadata_is_persisted_to_run_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider usage should remain auditable after the live SSE event is gone."""
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "pytest-provider")
    agent = _build_agent(_StubLLMWithUsage(), max_iter=2, tmp_run_dir=tmp_path / "run")

    result = agent.run(user_message="anything")

    assert result["status"] == "success"
    usage_path = tmp_path / "run" / "llm_usage.json"
    payload = json.loads(usage_path.read_text(encoding="utf-8"))
    assert payload["provider"] == "pytest-provider"
    assert payload["model"] == "stub-model"
    assert payload["totals"] == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "calls": 1,
    }
    assert payload["per_iteration"] == [
        {"iter": 1, "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    ]
    assert payload["updated_at"].endswith("Z")


class _StubLLMAlwaysToolCalls:
    """LLM stub that returns tool calls until tools=None forces text."""

    def __init__(self) -> None:
        self._counter = 0

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        resp = _StubLLMResponse()
        if tools is not None:
            self._counter += 1
            resp.has_tool_calls = True
            resp.tool_calls = [
                type("TC", (), {"id": f"tc_{self._counter}", "name": "compact", "arguments": {}})()
            ]
        else:
            resp.content = "Final answer from forced text-only."
            resp.has_tool_calls = False
        return resp

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMIgnoresForcedTextOnly:
    """LLM stub that keeps returning tool calls even when tools=None."""

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        resp = _StubLLMResponse()
        resp.has_tool_calls = True
        resp.tool_calls = [
            type("TC", (), {"id": "tc_1", "name": "compact", "arguments": {}})()
        ]
        return resp

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


class _StubLLMStreamFailure:
    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None,
    ) -> _StubLLMResponse:
        raise ProviderStreamError(
            provider="deepseek",
            model="deepseek-v4-pro",
            original=RuntimeError("stream exploded"),
        )

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> _StubLLMResponse:
        return _StubLLMResponse()


def test_provider_stream_error_returns_structured_failure(tmp_path: Path, caplog) -> None:
    """Provider stream failures should stay diagnosable at the session boundary."""
    caplog.set_level("DEBUG", logger="src.agent.runtime")
    agent = _build_agent(_StubLLMStreamFailure(), max_iter=3, tmp_run_dir=tmp_path / "run")

    result = agent.run(user_message="anything")

    assert result["status"] == "failed"
    assert result["error_code"] == "provider_stream_error"
    errors = [r.getMessage() for r in caplog.records if "AgentRuntime" in r.getMessage()]
    assert any("provider_stream_error" in line for line in errors)
    assert all("Traceback" not in line and "stream exploded" not in line for line in errors)
    assert "provider_stream_error" in result["reason"]
    assert result["iterations"] == 1
    assert result["max_iterations"] == 3


def test_true_max_iterations_still_returns_max_iteration_reason(tmp_path: Path) -> None:
    """A provider that ignores the forced text-only last turn is still max-iter."""
    agent = _build_agent(
        _StubLLMIgnoresForcedTextOnly(), max_iter=1, tmp_run_dir=tmp_path / "run"
    )

    result = agent.run(user_message="do something")

    assert result["status"] == "failed"
    assert result["reason"] == "reached max iterations (1) without final answer"
    assert result["iterations"] == 1


def test_force_text_only_on_last_iteration(tmp_path: Path) -> None:
    """When the LLM keeps calling tools, the last iteration forces text-only
    output by passing tools=None, producing a final answer instead of failure."""
    agent = _build_agent(
        _StubLLMAlwaysToolCalls(), max_iter=5, tmp_run_dir=tmp_path / "run"
    )
    result = agent.run(user_message="do something")

    assert result["status"] == "success"
    assert "Final answer" in result["content"]
    assert result["iterations"] == 5


def test_empty_reply_on_forced_last_iteration_gets_the_final_answer_retry(tmp_path: Path) -> None:
    """An empty reply on the forced text-only last iteration is nudged and
    retried, the same as the tool-call syntax recovery path."""
    agent = _build_agent(
        _StubLLMEmptyOnForcedText(), max_iter=2, tmp_run_dir=tmp_path / "run"
    )
    result = agent.run(user_message="do something")

    assert result["status"] == "success"
    assert "Final answer after the nudge." in result["content"]


def test_failed_turn_redacts_reason_before_return(tmp_path, monkeypatch):
    agent = _build_agent(_StubLLMStreamFailure(), max_iter=3, tmp_run_dir=tmp_path / "run")
    monkeypatch.setattr(agent, "_run_bound", lambda *args: {
        "status": "failed", "reason": "Rejected api_key=private-test-detail",
    })
    result = agent.run(user_message="anything")
    assert "Rejected" in result["reason"]
    assert "private-test-detail" not in result["reason"]


def test_hook_exception_keeps_denial_without_logging_credentials(caplog):
    def fail(*args):
        raise ValueError("api_key=test-hook-secret")

    runtime = SimpleNamespace(_hooks=SimpleNamespace(run=fail))
    decision = AgentRuntime._run_hook(runtime, "PreToolUse", {})
    assert decision.denied
    assert "test-hook-secret" not in decision.reason + caplog.text


def test_waiting_turn_never_executes_or_replays_the_unanswered_write(tmp_path, monkeypatch):
    from src.kernel.contracts import ToolCallRequest

    class QuestionThenAnswer(_StubLLMNoFinal):
        turns = 0

        def stream_chat(self, messages, **kwargs):
            self.turns += 1
            reply = _StubLLMResponse()
            if self.turns == 1:
                reply.has_tool_calls = True
                reply.tool_calls = [
                    ToolCallRequest(id="q", name="ask_user", arguments={
                        "prompt": "Save the report?", "options": ["Save", "Discard"],
                    }),
                    ToolCallRequest(id="w", name="write_file", arguments={
                        "path": "report.md", "content": "not approved",
                    }),
                ]
            else:
                reply.content = "Discarded."
            return reply

    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    agent = _build_agent(QuestionThenAnswer(), tmp_run_dir=tmp_path / "run")
    paused = agent.run(user_message="Ask before saving the report.")
    assert paused["status"] == "waiting_user"
    assert not (Path(paused["run_dir"]) / "report.md").exists()
    receipts = [json.loads(m["content"]) for m in agent._conversation.delta
                if m.get("tool_call_id") == "w"]
    assert len(receipts) == 1 and receipts[0].get("skipped"), receipts
    resumed = agent.run(user_message="Discard")
    assert resumed["status"] == "success"
    for result in (paused, resumed):
        assert not (Path(result["run_dir"]) / "report.md").exists()
