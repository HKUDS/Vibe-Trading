"""Continue saved research without replaying tools or hiding partial delivery."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
import os
import threading
import time
from pathlib import Path

import pytest

from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.swarm.models import SwarmAgentSpec, SwarmTask
from src.session.thread import ThreadLog
from src.swarm.artifacts import agent_artifact_dir, node_thread
from src.swarm.node import UNKNOWN_TOOL_OUTCOME, run_node


class Registry:
    def __init__(self):
        self.calls = 0
        self.policy = ToolPolicy.from_config(get_env_config())

    def get_definitions(self):
        return []

    def get(self, name):
        return None

    def execute(self, name, arguments):
        self.calls += 1
        return json.dumps({"status": "ok", "revenue_usd": 26000000000})

    def check_policy(self, name, arguments):
        return self.policy(name, arguments)


class Provider:
    def __init__(self, steps):
        self.steps = iter(steps)
        self.seen = []

    def close(self):
        pass

    def stream_chat(self, messages, **kwargs):
        self.seen.append(json.loads(json.dumps(messages)))
        step = next(self.steps)
        if callable(step):
            return step(kwargs)
        return step


def run(tmp_path, registry, monkeypatch, provider, prompt="Analyze NVDA", **kwargs):
    monkeypatch.setattr("src.swarm.node.build_swarm_registry", lambda *a, **k: registry)
    monkeypatch.setattr("src.swarm.node.ChatLLM", lambda **kwargs: provider)
    return run_node(
        SwarmAgentSpec(id="analyst", role="Analyst", system_prompt="Research", max_iterations=4),
        SwarmTask(id="task", agent_id="analyst", prompt_template=prompt),
        {},
        {},
        tmp_path,
        **kwargs,
        policy=ToolPolicy.from_config(get_env_config()),
    )


def fail_stream(kwargs):
    kwargs["on_text_chunk"]("Revenue $26B; remaining risk work")
    raise RuntimeError("provider disconnected")


def test_retry_preserves_real_tool_result_and_partial_stream(tmp_path, monkeypatch):
    registry = Registry()
    first = Provider(
        [
            LLMResponse(
                content="Reading filing",
                tool_calls=[ToolCallRequest(id="filing", name="probe", arguments={})],
                finish_reason="tool_calls",
            ),
            fail_stream,
        ]
    )
    interrupted = run(tmp_path, registry, monkeypatch, first)
    assert interrupted.status == "failed"
    assert interrupted.summary == "Revenue $26B; remaining risk work"
    assert registry.calls == 1
    artifact = agent_artifact_dir(tmp_path, "analyst", "task")
    assert node_thread(tmp_path, "analyst", "task").is_file()
    # Old tool-written deliverables must not replace the resumed conclusion.
    (artifact / "report.md").write_text("Old preliminary view")
    second = Provider([LLMResponse(content="Hold. Revenue $26B; risk still uncertain.", finish_reason="stop")])
    completed = run(tmp_path, registry, monkeypatch, second, resume=True)
    assert completed.status == "completed"
    assert completed.summary == "Hold. Revenue $26B; risk still uncertain."
    assert registry.calls == 1
    messages = second.seen[0]
    assert any(m.get("role") == "tool" and "26000000000" in m["content"] for m in messages)
    assert any(m.get("content") == interrupted.summary for m in messages)
    assert messages[-1]["role"] == "user"


def test_resume_at_clean_tool_boundary_keeps_tool_result_last(tmp_path, monkeypatch):
    """Resume a recorded tool exchange without inserting another user turn.

    Args:
        tmp_path: Isolated workspace for the node thread.
        monkeypatch: Fixture for the scripted provider and registry.
    """
    registry = Registry()

    def disconnect(_):
        raise RuntimeError("provider disconnected before emitting any text")

    first = Provider([
        LLMResponse(tool_calls=[ToolCallRequest(id="filing", name="probe", arguments={})]),
        disconnect,
    ])
    assert run(tmp_path, registry, monkeypatch, first).status == "failed"
    second = Provider([LLMResponse(content="Filing reviewed.", finish_reason="stop")])
    assert run(tmp_path, registry, monkeypatch, second, resume=True).status == "completed"
    assert registry.calls == 1
    messages = second.seen[0]
    assert [message["content"] for message in messages if message["role"] == "user"] == ["Analyze NVDA"]
    assert messages[-1]["role"] == "tool"
    assert messages[-1]["tool_call_id"] == "filing"


def test_cancelled_stream_is_saved_without_dispatching_tools(tmp_path, monkeypatch):
    registry = Registry()
    cancel = threading.Event()

    def cancelled(kwargs):
        kwargs["on_text_chunk"]("Available evidence: $26B")
        cancel.set()
        return LLMResponse(
            content="Available evidence: $26B", tool_calls=[ToolCallRequest(id="never", name="probe", arguments={})]
        )

    result = run(tmp_path, registry, monkeypatch, Provider([cancelled]), cancel_event=cancel)
    assert result.status == "cancelled"
    assert result.summary == "Available evidence: $26B"
    assert registry.calls == 0
    items = ThreadLog(node_thread(tmp_path, "analyst", "task")).read()
    assert any(item.type == "assistant" and item.get("content") == result.summary for item in items)


def test_unknown_tool_outcome_is_disclosed_not_replayed(tmp_path, monkeypatch):
    path = node_thread(tmp_path, "analyst", "task")
    ThreadLog(path).append(
        "assistant", "interrupted", phase="commentary", content="Saving report",
        tool_calls=[{"id": "pending", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
    )
    registry = Registry()
    model = Provider([])
    result = run(tmp_path, registry, monkeypatch, model, resume=True)
    assert result.error == UNKNOWN_TOOL_OUTCOME
    assert not model.seen
    assert registry.calls == 0


def test_empty_resumed_response_does_not_pass_using_old_report(tmp_path, monkeypatch):
    registry = Registry()
    run(tmp_path, registry, monkeypatch, Provider([fail_stream]))
    artifact = agent_artifact_dir(tmp_path, "analyst", "task")
    (artifact / "report.md").write_text("Prior partial analysis")
    result = run(
        tmp_path, registry, monkeypatch, Provider([LLMResponse(content="", finish_reason="stop")]), resume=True
    )
    assert result.status == "incomplete"
    assert result.error == "empty response"
    assert result.summary == "Prior partial analysis"


def test_explicit_continuation_copies_checkpoint_and_keeps_completed_input(tmp_path):
    from src.swarm.models import RunStatus, SwarmRun, TaskStatus
    from src.swarm.runtime import SwarmRuntime
    from src.swarm.store import SwarmStore
    from src.swarm.task_store import TaskStore

    store = SwarmStore(base_dir=tmp_path)
    agents = [SwarmAgentSpec(id=x, role=x, system_prompt="research") for x in ("a", "b")]
    tasks = [
        SwarmTask(id="a", agent_id="a", prompt_template="research"),
        SwarmTask(id="b", agent_id="b", prompt_template="synthesize", depends_on=["a"], input_from={"input": "a"}),
    ]
    prior = SwarmRun(
        id="old",
        preset_name="demo",
        agents=agents,
        tasks=tasks,
        user_vars={"target": "NVDA"},
        created_at="2026-11-13T00:00:00Z",
        status=RunStatus.failed,
    )
    store.create_run(prior)
    previous = TaskStore(store.run_dir(prior.id))
    for task in tasks:
        previous.save_task(task)
    previous.update_status("a", TaskStatus.completed, summary="Revenue $26B")
    previous.update_status("b", TaskStatus.failed, summary="Risk work in progress",
                           artifacts=["artifacts/b/b/report.md"])
    artifact = agent_artifact_dir(store.run_dir(prior.id), "b", "b")
    artifact.mkdir(parents=True)
    prior_thread = node_thread(store.run_dir(prior.id), "b", "b")
    ThreadLog(prior_thread).append("user", "prior-turn", content="synthesize", llm_content="synthesize")
    (artifact / "report.md").write_text("Prior partial work")
    resumed = prior.model_copy(update={"id": "next", "status": RunStatus.pending})
    store.create_run(resumed)
    current = TaskStore(store.run_dir(resumed.id))
    for task in tasks:
        current.save_task(task)
    SwarmRuntime(store, policy=ToolPolicy.from_config(get_env_config()))._apply_resume_overlay(resumed, store.run_dir(resumed.id), current, prior)
    retained = current.load_task("a")
    assert retained.status == TaskStatus.completed
    assert retained.summary == "Revenue $26B"
    assert current.load_task("b").status == TaskStatus.pending
    copied = agent_artifact_dir(store.run_dir(resumed.id), "b", "b")
    assert node_thread(store.run_dir(resumed.id), "b", "b").read_bytes() == prior_thread.read_bytes()
    assert (copied / "report.md").read_text() == "Prior partial work"
    # Different questions must not inherit prior securities' completed research.
    changed = resumed.model_copy(update={"id": "different", "user_vars": {"target": "JPM"}})
    store.create_run(changed)
    current = TaskStore(store.run_dir(changed.id))
    for task in tasks:
        current.save_task(task)
    SwarmRuntime(store, policy=ToolPolicy.from_config(get_env_config()))._apply_resume_overlay(changed, store.run_dir(changed.id), current, prior)
    assert current.load_task("a").status == TaskStatus.pending
    assert not node_thread(store.run_dir(changed.id), "b", "b").exists()


def test_agent_tool_resumes_original_run_without_rerouting(tmp_path, monkeypatch):
    from src.swarm.models import RunStatus, SwarmRun, TaskStatus
    from src.swarm.store import SwarmStore
    from src.swarm.task_store import TaskStore
    from src.tools.swarm_tool import SwarmTool

    monkeypatch.setattr("src.swarm.store.swarm_runs_root", lambda: tmp_path)
    monkeypatch.setattr("src.config.load_swarm_agent_config", lambda: None)
    store = SwarmStore(base_dir=tmp_path)
    task = SwarmTask(
        id="done",
        agent_id="analyst",
        prompt_template="Analyze NVDA",
        status=TaskStatus.completed,
        summary="Retained research",
    )
    prior = SwarmRun(
        id="original",
        preset_name="investment_committee",
        status=RunStatus.failed,
        user_vars={"target": "NVDA", "market": "US"},
        tasks=[task],
        created_at="2026-11-13T00:00:00Z",
    )
    store.create_run(prior)
    TaskStore(store.run_dir(prior.id)).save_task(task)
    calls = []

    def start(runtime, preset, variables, **kwargs):
        calls.append((preset, variables, kwargs["resume_from"].id))
        next_run = prior.model_copy(update={"id": "resumed", "status": RunStatus.completed, "final_report": "Hold."})
        store.create_run(next_run)
        TaskStore(store.run_dir(next_run.id)).save_task(task)
        return next_run

    monkeypatch.setattr("src.swarm.runtime.SwarmRuntime.start_run", start)
    result = json.loads(SwarmTool(policy=ToolPolicy.from_config(get_env_config())).execute(prompt="Continue the unfinished work", resume_run_id=prior.id))
    assert calls == [("investment_committee", {"target": "NVDA", "market": "US"}, "original")]
    assert result["run_id"] == "resumed"
    assert result["final_report"] == "Hold."
    assert result["report_is_partial"] is False


def test_fresh_final_response_supersedes_earlier_report_file(tmp_path, monkeypatch):
    class ReportRegistry(Registry):
        def execute(self, name, arguments):
            artifact = agent_artifact_dir(tmp_path, "analyst", "task")
            (artifact / "report.md").write_text("Preliminary: risk sample is short.")
            return '{"status":"ok"}'
    final = "Final: 508 returns, 26 tail observations. Financials are inherited, not newly fetched."
    provider = Provider([
        LLMResponse(content="", tool_calls=[ToolCallRequest(id="draft", name="write_file", arguments={})], finish_reason="tool_calls"),
        LLMResponse(content=final, finish_reason="stop"),
    ])
    result = run(tmp_path, ReportRegistry(), monkeypatch, provider)
    assert result.status == "completed"
    assert result.summary == final
    artifact = agent_artifact_dir(tmp_path, "analyst", "task")
    assert (artifact / "report.md").read_text() == "Preliminary: risk sample is short."
    items = ThreadLog(node_thread(tmp_path, "analyst", "task")).read()
    assert [item.get("content") for item in items if item.type == "assistant"][-1] == final


def test_pre_cutover_run_is_refused_before_preset_dispatch(tmp_path, monkeypatch):
    import pytest

    from src.swarm.models import RunStatus, SwarmRun
    from src.swarm.runtime import SwarmRuntime
    from src.swarm.store import SwarmStore

    store = SwarmStore(base_dir=tmp_path)
    old = SwarmRun(
        id="pre-cutover", preset_name="demo", status=RunStatus.failed,
        created_at="2026-11-13T00:00:00Z",
    )
    store.create_run(old)
    runtime = SwarmRuntime(store, policy=ToolPolicy.from_config(get_env_config()))
    with pytest.raises(ValueError, match="before the AgentRuntime cutover"):
        runtime.start_run("demo", {}, resume_from=old)


def test_detached_mutation_stops_batch_and_refuses_retry(tmp_path, monkeypatch):
    from src.agent.tools import BaseTool, ToolRegistry
    from src.swarm.runtime import SwarmRuntime
    from src.swarm.store import SwarmStore

    calls = []
    done = threading.Event()

    class MutatingTool(BaseTool):
        name = "write_probe"
        is_readonly = False


        def execute(self, **kwargs):
            calls.append(kwargs["operation"])
            done.wait(10)
            return '{"status":"ok"}'

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(MutatingTool())
    model = Provider([
        LLMResponse(tool_calls=[
            ToolCallRequest("first", "write_probe", {"operation": "first"}),
            ToolCallRequest("second", "write_probe", {"operation": "second"}),
        ]),
    ])
    monkeypatch.setattr("src.swarm.node.ChatLLM", lambda **_: model)
    monkeypatch.setattr("src.swarm.node.build_swarm_registry", lambda *a, **k: registry)
    monkeypatch.setattr("src.product.tool_invocation._tool_timeout_seconds", lambda: 0.2)
    runtime = SwarmRuntime(SwarmStore(tmp_path), policy=registry.policy)
    events = []
    try:
        result = runtime._run_node_with_retries(
            SwarmAgentSpec(id="analyst", role="Analyst", system_prompt="Research", max_retries=2),
            SwarmTask(id="task", agent_id="analyst", prompt_template="Analyze"),
            {}, {}, tmp_path, events.append, "run",
        )
    finally:
        done.set()
    assert result.error == UNKNOWN_TOOL_OUTCOME
    assert calls == ["first"]
    assert not any(event.type == "task_retry" for event in events)
    items = ThreadLog(node_thread(tmp_path, "analyst", "task")).read()
    outcomes = {item.get("tool_call_id"): json.loads(item.get("content"))
                for item in items if item.type == "tool_result"}
    assert outcomes["first"]["outcome"] == "unknown"
    assert outcomes["second"]["error_code"] == "tool_cancelled"


def test_resumed_node_replays_evidence_without_restoring_identity_authority(tmp_path, monkeypatch):
    from src.agent.tools import BaseTool, ToolRegistry
    from src.product.identity.ledger import IdentityLedger

    calls = []

    class Probe(BaseTool):
        name = "market_probe"

        def execute(self, **kwargs):
            calls.append(kwargs)
            return '{"status":"ok"}'

    workspace = agent_artifact_dir(tmp_path, "analyst", "task")
    workspace.mkdir(parents=True)
    identity = IdentityLedger(run_dir=workspace, user_message="Use AAPL.US.")
    assert "AAPL.US" in identity.authorized_symbols
    path = node_thread(tmp_path, "analyst", "task")
    log = ThreadLog(path)
    log.append("state", "older-attempt", workspace=str(workspace), identity=identity.export_state())
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(Probe())
    model = Provider([
        LLMResponse(tool_calls=[ToolCallRequest("read", "market_probe", {"symbol": "AAPL.US"})]),
        LLMResponse(content="Fresh authorization is required."),
    ])
    result = run(tmp_path, registry, monkeypatch, model, resume=True)
    assert result.status == "completed"
    assert not calls
    receipts = [item for item in log.read() if item.type == "tool_result"]
    assert len(receipts) == 1 and receipts[0].get("status") == "error"


def test_checkpoint_retry_requires_a_fresh_identity_resolution(tmp_path, monkeypatch):
    from src.agent.tools import BaseTool, ToolRegistry

    lookups = []
    market_reads = []

    class Resolver(BaseTool):
        name = "search_symbol"
        is_readonly = True

        def execute(self, **kwargs):
            lookups.append(kwargs["query"])
            if len(lookups) == 1:
                return '{"ok":true,"data":{"query":"AAPL","candidates":[{"symbol":"AAPL.US","market":"us"}]}}'
            return '{"ok":false,"error":"Resolver unavailable"}'

    class MarketRead(BaseTool):
        name = "market_probe"
        is_readonly = True

        def execute(self, **kwargs):
            market_reads.append(kwargs)
            return '{"status":"ok"}'

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(Resolver())
    registry.register(MarketRead())
    cached_reads = {}
    first = Provider([
        LLMResponse(tool_calls=[ToolCallRequest("lookup-1", "search_symbol", {"query": "AAPL"})]),
        fail_stream,
    ])
    assert run(tmp_path, registry, monkeypatch, first, successful_reads=cached_reads).status == "failed"

    second = Provider([
        LLMResponse(tool_calls=[
            ToolCallRequest("lookup-2", "search_symbol", {"query": "AAPL"}),
            ToolCallRequest("market-read", "market_probe", {"symbol": "AAPL.US"}),
        ]),
        LLMResponse(content="A fresh identity lookup was unavailable."),
    ])
    result = run(tmp_path, registry, monkeypatch, second, resume=True, successful_reads=cached_reads)

    assert result.status == "completed"
    assert not market_reads
    assert lookups == ["AAPL", "AAPL"]


class TargetRegistry(Registry):
    """Write the requested report into the directory the tools run in."""

    def execute(self, name, arguments):
        self.calls += 1
        (Path(arguments["run_dir"]) / "research.md").write_text("Computed research")
        return '{"status":"ok"}'


def test_shell_written_relative_target_counts_in_the_node_workspace(tmp_path, monkeypatch):
    server = tmp_path / "server"
    server.mkdir()
    monkeypatch.chdir(server)
    provider = Provider([
        LLMResponse(tool_calls=[ToolCallRequest("shell", "bash", {"command": "echo > research.md"})]),
        LLMResponse(content="Report ready in research.md", finish_reason="stop"),
    ])
    result = run(tmp_path / "swarm", TargetRegistry(), monkeypatch, provider, prompt="Write research.md")
    assert (agent_artifact_dir(tmp_path / "swarm", "analyst", "task") / "research.md").is_file()
    assert result.status == "completed", result.error


def test_server_directory_file_does_not_satisfy_a_relative_target(tmp_path, monkeypatch):
    server = tmp_path / "server"
    server.mkdir()
    unrelated = server / "research.md"
    unrelated.write_text("unrelated")
    # Another process keeps rewriting a same-named file in the server directory.
    os.utime(unrelated, (time.time() + 3600, time.time() + 3600))
    monkeypatch.chdir(server)
    provider = Provider([LLMResponse(content="Report ready in research.md", finish_reason="stop")])
    result = run(tmp_path / "swarm", Registry(), monkeypatch, provider, prompt="Write research.md")
    assert result.status == "incomplete"
    assert "research.md" in result.error


def test_resume_keeps_a_target_written_before_cancellation(tmp_path, monkeypatch):
    cancel = threading.Event()

    def cancelled(kwargs):
        cancel.set()
        return LLMResponse(content="Report drafted")

    registry = TargetRegistry()
    first = Provider([
        LLMResponse(tool_calls=[ToolCallRequest("write", "write_file", {"path": "research.md", "content": "x"})]),
        cancelled,
    ])
    prompt = "Write research.md"
    interrupted = run(tmp_path, registry, monkeypatch, first, prompt=prompt, cancel_event=cancel)
    assert interrupted.status == "cancelled", interrupted.error
    second = Provider([LLMResponse(content="Report ready in research.md", finish_reason="stop")])
    result = run(tmp_path, registry, monkeypatch, second, prompt=prompt, resume=True)
    assert result.status == "completed", result.error
    assert registry.calls == 1


def test_resume_still_requires_a_target_older_than_the_first_attempt(tmp_path, monkeypatch):
    workspace = agent_artifact_dir(tmp_path, "analyst", "task")
    workspace.mkdir(parents=True)
    stale = workspace / "research.md"
    stale.write_text("old report")
    os.utime(stale, (1, 1))
    prompt = "Write research.md"
    assert run(tmp_path, Registry(), monkeypatch, Provider([fail_stream]), prompt=prompt).status == "failed"
    second = Provider([LLMResponse(content="Report ready in research.md", finish_reason="stop")])
    result = run(tmp_path, Registry(), monkeypatch, second, prompt=prompt, resume=True)
    assert result.status == "incomplete"
    assert "research.md" in result.error


def _note_registry(tmp_path, *, write_succeeds=True):
    """A node registry whose read sees what its write and poll tools changed."""
    from src.agent.tools import BaseTool, ToolRegistry

    note = tmp_path / "note.md"
    note.write_text("draft")
    state = {"reads": 0, "polls": 0, "status": "running"}

    class ReadNote(BaseTool):
        name = "read_note"
        is_readonly = True

        def execute(self, **kwargs):
            state["reads"] += 1
            return json.dumps({"status": "ok", "content": note.read_text()})

    class WriteNote(BaseTool):
        name = "write_note"
        is_readonly = False

        def execute(self, **kwargs):
            if not write_succeeds:
                return json.dumps({"status": "error", "error": "disk full"})
            note.write_text(kwargs["content"])
            return json.dumps({"status": "ok"})

    class SaveMemory(BaseTool):
        name = "save_memory"
        is_readonly = False
        invalidates_readonly_cache = False

        def execute(self, **kwargs):
            return json.dumps({"status": "ok"})

    class Poll(BaseTool):
        name = "poll"
        is_readonly = True
        repeatable = True

        def execute(self, **kwargs):
            state["polls"] += 1
            return json.dumps({"status": state["status"]})

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    for tool in (ReadNote(), WriteNote(), SaveMemory(), Poll()):
        registry.register(tool)
    return registry, state


def _results(tmp_path):
    log = ThreadLog(node_thread(tmp_path, "analyst", "task"))
    return {item.get("tool_call_id"): json.loads(item.get("content")) for item in log.read() if item.type == "tool_result"}


def _call(call_id, name, **arguments):
    return LLMResponse(tool_calls=[ToolCallRequest(call_id, name, arguments)], finish_reason="tool_calls")


def test_a_node_read_after_its_own_rewrite_is_not_served_from_cache(tmp_path, monkeypatch):
    """A successful write invalidates the node's read cache (#2550)."""
    registry, state = _note_registry(tmp_path)
    model = Provider([
        _call("r1", "read_note"), _call("w1", "write_note", content="final"), _call("r2", "read_note"),
        LLMResponse(content="Done.", finish_reason="stop"),
    ])
    assert run(tmp_path, registry, monkeypatch, model, successful_reads={}).status == "completed"
    assert _results(tmp_path)["r2"] == {"status": "ok", "content": "final"}
    assert state["reads"] == 2


def test_a_rewrite_before_a_checkpoint_retry_invalidates_the_retried_read(tmp_path, monkeypatch):
    """The cache survives a checkpoint retry, so the write must already have cleared it (#2550)."""
    registry, state = _note_registry(tmp_path)
    cached_reads = {}
    first = Provider([_call("r1", "read_note"), _call("w1", "write_note", content="final"), fail_stream])
    assert run(tmp_path, registry, monkeypatch, first, successful_reads=cached_reads).status == "failed"
    second = Provider([_call("r2", "read_note"), LLMResponse(content="Done.", finish_reason="stop")])
    result = run(tmp_path, registry, monkeypatch, second, resume=True, successful_reads=cached_reads)
    assert result.status == "completed"
    assert _results(tmp_path)["r2"] == {"status": "ok", "content": "final"}


@pytest.mark.parametrize("mutation,write_succeeds", [("write_note", False), ("save_memory", True)])
def test_a_failed_or_unrelated_mutation_keeps_node_read_reuse(tmp_path, monkeypatch, mutation, write_succeeds):
    """Control: only a successful mutation that may touch the workspace invalidates reads."""
    registry, state = _note_registry(tmp_path, write_succeeds=write_succeeds)
    model = Provider([
        _call("r1", "read_note"), _call("m1", mutation, content="final"), _call("r2", "read_note"),
        LLMResponse(content="Done.", finish_reason="stop"),
    ])
    assert run(tmp_path, registry, monkeypatch, model, successful_reads={}).status == "completed"
    assert _results(tmp_path)["r2"] == {"status": "ok", "content": "draft", "_vibe_repeat": True}
    assert state["reads"] == 1


def test_a_repeatable_poll_is_answered_fresh_in_a_node(tmp_path, monkeypatch):
    """A background poll must reach its manager every time (#2553)."""
    registry, state = _note_registry(tmp_path)

    def finish_then_poll(_kwargs):
        state["status"] = "completed"
        return _call("p2", "poll", task_id="t1")

    model = Provider([_call("p1", "poll", task_id="t1"), finish_then_poll, LLMResponse(content="Done.", finish_reason="stop")])
    assert run(tmp_path, registry, monkeypatch, model, successful_reads={}).status == "completed"
    results = _results(tmp_path)
    assert results["p1"] == {"status": "running"}
    assert results["p2"] == {"status": "completed"}
    assert state["polls"] == 2


def test_the_workspace_wrapper_forwards_the_cache_invalidation_policy(tmp_path):
    """A wrapped remember must not report itself as invalidating reads (#2550)."""
    from src.tools.remember_tool import RememberTool
    from src.tools.spawn_agent_tool import _WorkspaceTool

    assert RememberTool.invalidates_readonly_cache is False
    wrapped = _WorkspaceTool(RememberTool(), tmp_path)
    assert wrapped.invalidates_readonly_cache is False
