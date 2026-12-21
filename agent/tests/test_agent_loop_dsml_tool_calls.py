"""Regression tests for DSML textual tool calls in the ReAct loop."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


from tests.provider_helpers import chat_with_adapter

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from src.agent.runtime import AgentRuntime
from src.kernel.progress import emit_progress
from src.agent.tools import BaseTool, ToolRegistry
from src.memory.store import MemoryStore
from src.kernel.contracts import LLMResponse, ToolCallRequest


class _Chunk:
    """Minimal LangChain AIMessageChunk stand-in."""

    def __init__(self, content: str) -> None:
        self.content = content
        self.tool_calls: list[dict[str, Any]] = []
        self.additional_kwargs: dict[str, Any] = {}
        self.response_metadata = {"finish_reason": "stop"}
        self.usage_metadata = None

    def __add__(self, other: "_Chunk") -> "_Chunk":
        return _Chunk(f"{self.content}{other.content}")


class _ScriptedStreamingLLM:
    """Return one scripted response per stream_chat call."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses

    def bind_tools(self, tools: list[dict[str, Any]]) -> "_ScriptedStreamingLLM":
        return self

    def stream(self, messages: list[dict[str, Any]], config: dict[str, Any] | None = None):
        yield _Chunk(self._responses.pop(0))


class _EchoProbeTool(BaseTool):
    """Safe test tool proving DSML calls reach the normal tool executor."""

    name = "echo_probe"
    description = "Echo a marker for DSML tool-call regression tests."
    parameters = {
        "type": "object",
        "properties": {"marker": {"type": "string"}},
        "required": ["marker"],
    }
    repeatable = True
    is_readonly = False

    def execute(self, **kwargs: Any) -> str:
        emit_progress("echoing", current=1, total=1)
        return json.dumps({"status": "ok", "marker": kwargs.get("marker")})


def _chat_llm(fake_llm: _ScriptedStreamingLLM):
    return chat_with_adapter(fake_llm, model="deepseek-v4-pro")


@pytest.mark.parametrize("tag_space, wrapper", [("", "tool_calls"), (" ", "calls")])
def test_agent_loop_executes_dsml_textual_tool_call(
    tmp_path: Path,
    monkeypatch,
    tag_space: str,
    wrapper: str,
) -> None:
    """A pure DSML response must execute as a tool call instead of final text."""
    class _ImmediateHeartbeatTimer:
        def __init__(self, tool_name: str, interval: float, emit) -> None:
            del interval
            self._tool_name = tool_name
            self._emit = emit

        def __enter__(self):
            self._emit({"tool": self._tool_name, "elapsed_s": 0.01})
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    monkeypatch.setattr(
        "src.product.tool_invocation.HeartbeatTimer", _ImmediateHeartbeatTimer
    )
    tag = f"｜｜DSML｜｜{tag_space}"
    dsml = "\n".join((
        f'<{tag}{wrapper}>',
        f'<{tag}invoke name="echo_probe">',
        f'<{tag}parameter name="marker" string="true">ran-dsml</{tag}parameter>',
        f'</{tag}invoke>',
        f'</{tag}{wrapper}>',
    ))
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_EchoProbeTool())
    memory = MemoryStore(tmp_path / "memory")
    events: list[tuple[str, dict[str, Any]]] = []
    agent = AgentRuntime(
        registry=registry,
        llm=_chat_llm(_ScriptedStreamingLLM([dsml, "final answer"])),
        event_callback=lambda event_type, payload: events.append((payload.get("kind", event_type), payload)),
        max_iterations=2,
        persistent_memory=memory,
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("use the probe")

    assert result["status"] == "success"
    assert result["content"] == "final answer"
    tool_events = {
        event_type: payload
        for event_type, payload in events
        if event_type
        in {"tool.started", "tool.progress", "tool.progress", "tool.completed"}
    }
    assert any(p.get("heartbeat") is True for k, p in events if k == "tool.progress")
    assert any(p.get("heartbeat") is False for k, p in events if k == "tool.progress")
    assert set(tool_events) == {
        "tool.started",
        "tool.progress",
        "tool.progress",
        "tool.completed",
    }
    assert {
        (payload.get("item") or payload.get("progress"))["tool_call_id" if "item" in payload else "call_id"] for payload in tool_events.values()
    } == {"dsml_call_1"}
    assert {
        (payload.get("item") or payload.get("progress"))["name" if "item" in payload else "tool"] for payload in tool_events.values()
    } == {"echo_probe"}

def test_agent_loop_never_releases_tool_call_syntax_as_a_final_answer(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Forced-text final answers containing tool-call DSL are not released raw.

    On the last iteration tools are withheld to guarantee a plain-text answer,
    but a model can still emit its native tool-call markup as prose (plain or
    fullwidth-vbar mojibake). That markup is not an answer: the loop must
    retry when budget remains, otherwise release a deterministic message and
    mark the run degraded instead of leaking ``<...tool_calls>`` to the user.
    """
    class _ImmediateHeartbeatTimer:
        def __init__(self, tool_name: str, interval: float, emit) -> None:
            del interval
            self._tool_name = tool_name
            self._emit = emit

        def __enter__(self):
            self._emit({"tool": self._tool_name, "elapsed_s": 0.01})
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    monkeypatch.setattr(
        "src.product.tool_invocation.HeartbeatTimer", _ImmediateHeartbeatTimer
    )
    # The fullwidth-vbar (U+FF5C) form is what the real failure looked like; the
    # streaming DSML parser does not recognize it, so it arrives as text.
    garbage = "<││DSML││tool_calls><││invoke name=\"trading_quote\">"
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    events: list[tuple[str, dict[str, Any]]] = []
    agent = AgentRuntime(
        registry=registry,
        llm=_chat_llm(_ScriptedStreamingLLM([garbage, garbage])),
        event_callback=lambda event_type, payload: events.append((payload.get("kind", event_type), payload)),
        max_iterations=1,  # the single iteration is the forced-text last one
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("hello")

    assert result["status"] == "success"
    assert result.get("degraded") is True
    assert result["iterations"] == 2
    assert "tool-call syntax" in result["content"]
    assert "<" not in result["content"]
    assert not any(
        event_type == "answer" and "<" in str(payload)
        for event_type, payload in events
    )


def test_final_iteration_definitions_keep_only_completion_writes() -> None:
    from src.agent.loop_driver import _final_iteration_definitions
    from src.agent.tools import BaseTool

    class _WriteProbe(BaseTool):
        name = "write_file"
        description = "test write"
        parameters = {"type": "object", "properties": {}, "required": []}

        def execute(self, **kwargs):
            return "{}"

    class _ReadProbe(BaseTool):
        name = "read_file"
        description = "test read"
        parameters = {"type": "object", "properties": {}, "required": []}

        def execute(self, **kwargs):
            return "{}"

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_ReadProbe())
    registry.register(_WriteProbe())

    names = [
        definition["function"]["name"]
        for definition in _final_iteration_definitions(registry)
    ]
    assert names == ["write_file"]


def test_closing_dsml_tags_alone_are_tool_call_syntax() -> None:
    """A DeepSeek draft once ended in closing tags only, inside its figures block;
    the opening-tag pattern missed them and the gate got three unreadable lines."""
    from src.product.tool_results import _looks_like_tool_call_syntax

    tail = "\n".join(
        [
            "```figures",
            "0.3897 | observed | weight | rp",
            "</｜｜DSML｜｜parameter>",
            "</｜｜DSML｜｜invoke>",
            "</｜｜DSML｜｜tool_calls>",
        ]
    )

    assert _looks_like_tool_call_syntax("Report.\n\n" + tail)
    assert _looks_like_tool_call_syntax("done </||DSML||invoke>")
    assert not _looks_like_tool_call_syntax("| 标的 | 权重 |\n|---|---|\n| 000001.SZ | 38.97% |")


@pytest.mark.parametrize("max_iterations", [1, 3])
def test_final_tool_syntax_gets_one_text_only_retry(
    tmp_path: Path, max_iterations: int
) -> None:
    """A withheld final answer can be re-emitted after research hits its cap."""
    dsml = (
        '<｜｜DSML｜｜tool_calls><｜｜DSML｜｜invoke name="echo_probe">'
        '<｜｜DSML｜｜parameter name="marker" string="true">ready</｜｜DSML｜｜parameter>'
        "</｜｜DSML｜｜invoke></｜｜DSML｜｜tool_calls>"
    )
    garbage = '<││DSML││tool_calls><││invoke name="echo_probe">'
    responses = [dsml] * (max_iterations - 1) + [garbage, "The report is ready."]
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_EchoProbeTool())
    events: list[tuple[str, dict[str, Any]]] = []
    agent = AgentRuntime(
        registry=registry,
        llm=_chat_llm(_ScriptedStreamingLLM(responses)),
        event_callback=lambda kind, payload: events.append((payload.get("kind", kind), payload)),
        max_iterations=max_iterations,
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("use the probe and report")

    assert result["status"] == "success"
    assert result["content"] == "The report is ready."
    assert result["iterations"] == max_iterations + 1
    assert not result.get("degraded")
    assert sum(kind == "tool.completed" for kind, _ in events) == max_iterations - 1
    assert not responses
    shown = ""
    for kind, payload in events:
        if kind == "text.reset":
            shown = ""
        elif kind == "text.delta":
            shown += payload["delta"]
    assert shown == "The report is ready."


class _AnswerRetryLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = responses
        self.offered_tools: list[list[dict[str, Any]] | None] = []
        self.requests: list[list[dict[str, Any]]] = []

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        self.offered_tools.append(tools)
        self.requests.append([dict(message) for message in messages])
        response = self.responses.pop(0)
        if on_text_chunk and response.content:
            on_text_chunk(response.content)
        return response


@pytest.mark.parametrize("repeats", [False, True], ids=["native-call", "repeated-markup"])
def test_main_tool_syntax_gets_one_correction_with_tools(
    tmp_path: Path, repeats: bool,
) -> None:
    """Let the model reissue a native call once while tools can still be offered."""
    markup = '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="echo_probe">'
    native = LLMResponse(tool_calls=[
        ToolCallRequest(id="corrected", name="echo_probe", arguments={"marker": "ready"})
    ])
    llm = _AnswerRetryLLM([
        LLMResponse(content=markup), LLMResponse(content=markup) if repeats else native,
        LLMResponse(content="The report is ready."),
    ])
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_EchoProbeTool())
    events = []
    agent = AgentRuntime(
        registry=registry, llm=llm, max_iterations=4,
        persistent_memory=MemoryStore(tmp_path / "memory"),
        event_callback=lambda kind, data: events.append(data.get("kind", kind)),
    )
    agent.memory.run_dir = str(tmp_path)

    result = agent.run("Use the probe and report.")

    assert result["iterations"] == (2 if repeats else 3)
    assert llm.offered_tools[1]
    assert sum(
        "was not executed" in msg.get("content", "") and "tool-calling interface" in msg["content"]
        for msg in llm.requests[1]
    ) == 1
    assert events.count("tool.completed") == (0 if repeats else 1)
    if repeats:
        assert result.get("degraded") is True
        assert "tool-call syntax" in result["content"]
        assert markup not in result["content"]
    else:
        assert result["content"] == "The report is ready."


def test_final_answer_retry_cannot_execute_unoffered_tools(tmp_path: Path) -> None:
    """A provider ignoring text-only mode cannot reopen tool execution."""
    garbage = '<││DSML││tool_calls><││invoke name="echo_probe">'
    llm = _AnswerRetryLLM(
        [
            LLMResponse(content=garbage),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="retry-call",
                        name="echo_probe",
                        arguments={"marker": "unexpected"},
                    )
                ],
            ),
        ]
    )
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_EchoProbeTool())
    events: list[tuple[str, dict[str, Any]]] = []
    agent = AgentRuntime(
        registry=registry,
        llm=llm,
        event_callback=lambda kind, payload: events.append((payload.get("kind", kind), payload)),
        max_iterations=1,
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("report")

    assert not any(kind in {"tool.started", "tool.completed"} for kind, _ in events)
    assert llm.offered_tools == [None, None]
    assert result["iterations"] == 2
    assert result.get("degraded") is True
    assert "tool-call syntax" in result["content"]


@pytest.mark.parametrize("token_budget, expected_calls", [(10, 1), (100, 2)])
def test_answer_retry_obeys_goal_budget_and_accounts_usage(
    tmp_path: Path, monkeypatch, token_budget: int, expected_calls: int
) -> None:
    from src.goal import GoalStore

    monkeypatch.setenv("VIBE_TRADING_GOAL_DB_PATH", str(tmp_path / "goals.db"))
    monkeypatch.setattr("src.agent.runtime.SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr("src.agent.tuning.GOAL_MAX_CONTINUATIONS", 1, raising=False)
    store = GoalStore()
    goal = store.replace_goal(
        session_id="retry-session",
        objective="Write a report.",
        criteria=["Deliver the report"],
        token_budget=token_budget,
    )
    garbage = '<││DSML││tool_calls><││invoke name="echo_probe">'
    llm = _AnswerRetryLLM(
        [
            LLMResponse(content=garbage, usage_metadata={"total_tokens": 15}),
            LLMResponse(
                content="The report is ready.", usage_metadata={"total_tokens": 20}
            ),
        ]
    )
    agent = AgentRuntime(
        registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
        llm=llm,
        max_iterations=1,
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("Write a report.", session_id="retry-session")

    assert len(llm.offered_tools) == expected_calls
    updated = store.get_goal(goal.goal_id)
    assert updated.tokens_used == (15 if expected_calls == 1 else 35)
    assert updated.turns_used == 1
    usage = json.loads((Path(result["run_dir"]) / "llm_usage.json").read_text())
    assert usage["totals"]["calls"] == expected_calls
    assert usage["totals"]["total_tokens"] == updated.tokens_used
    if expected_calls == 1:
        assert "budget" in result["reason"]
        assert not result["content"]
    else:
        assert result["content"] == "The report is ready."
        assert [row["iter"] for row in usage["per_iteration"]] == [1, 2]


def test_cancel_after_rejected_answer_prevents_retry(tmp_path: Path) -> None:
    garbage = '<││DSML││tool_calls><││invoke name="echo_probe">'
    llm = _AnswerRetryLLM([LLMResponse(content=garbage)])
    agent = AgentRuntime(
        registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
        llm=llm,
        max_iterations=1,
        persistent_memory=MemoryStore(tmp_path / "memory"),
        event_callback=lambda kind, payload: (
            agent.cancel() if payload.get("kind") == "text.reset" else None
        ),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("Write a report.")

    assert result["status"] == "cancelled"
    assert len(llm.offered_tools) == 1


def test_protocol_retry_delivers_answer_without_numeric_gate(tmp_path: Path) -> None:
    garbage = '<││DSML││tool_calls><││invoke name="echo_probe">'
    llm = _AnswerRetryLLM(
        [
            LLMResponse(content=garbage),
            LLMResponse(content="AAPL is trading at $999.00."),
        ]
    )
    agent = AgentRuntime(
        registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
        llm=llm,
        max_iterations=1,
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("What is the AAPL stock price?")

    assert not result.get("degraded")
    assert result["content"] == "AAPL is trading at $999.00."
    assert llm.offered_tools == [None, None]


# Native tool-call tokens a provider can leave unparsed in the text channel.
_DEEPSEEK_NATIVE_CALL = (
    "<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>function<｜tool▁sep｜>echo_probe\n"
    '```json\n{"marker": "ready"}\n```<｜tool▁call▁end｜><｜tool▁calls▁end｜>'
)
_NATIVE_TOOL_CALL_MARKUP = [
    '<tool_call>{"name":"echo_probe","arguments":{}}</tool_call>',
    '{"name":"financial_rigor","arguments":{"command":"calc","expr":"1+2"}}\n</tool_call>',
    "Report follows.<tool_calls_begin>echo_probe",
    "<tool_call_begin>echo_probe",
    'echo_probe<tool_sep>{"marker": "ready"}',
    _DEEPSEEK_NATIVE_CALL,
    "function tool▁sep echo_probe",
    '<|tool_calls_section_begin|><|tool_call_begin|>functions.echo_probe:0<|tool_call_argument_begin|>{"marker": "ready"}<|tool_call_end|><|tool_calls_section_end|>',
]


@pytest.mark.parametrize("markup", _NATIVE_TOOL_CALL_MARKUP)
def test_native_tool_call_tokens_are_tool_call_syntax(markup: str) -> None:
    from src.product.tool_results import _looks_like_tool_call_syntax

    assert _looks_like_tool_call_syntax(markup)


@pytest.mark.parametrize(
    "prose",
    [
        "The provider emits tool_calls_begin tokens when parsing fails.",
        "Use `tool_call` records; a tool_sep is a separator.",
        "| 标的 | 权重 |\n|---|---|\n| 000001.SZ | 38.97% |",
    ],
)
def test_prose_naming_tool_tokens_is_not_tool_call_syntax(prose: str) -> None:
    from src.product.tool_results import _looks_like_tool_call_syntax

    assert not _looks_like_tool_call_syntax(prose)


@pytest.mark.parametrize("markup", _NATIVE_TOOL_CALL_MARKUP)
def test_native_tool_call_tokens_are_never_released_as_the_answer(
    tmp_path: Path, markup: str
) -> None:
    """Unparsed DeepSeek/Kimi call tokens get the text-only retry, not release."""
    responses = [markup, "The report is ready."]
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_EchoProbeTool())
    events: list[tuple[str, dict[str, Any]]] = []
    agent = AgentRuntime(
        registry=registry,
        llm=_chat_llm(_ScriptedStreamingLLM(responses)),
        event_callback=lambda kind, payload: events.append((payload.get("kind", kind), payload)),
        max_iterations=2,
        persistent_memory=MemoryStore(tmp_path / "memory"),
    )
    agent.memory.run_dir = str(tmp_path / "run")

    result = agent.run("use the probe and report")

    assert result["status"] == "success"
    assert result["content"] == "The report is ready."
    assert not responses
