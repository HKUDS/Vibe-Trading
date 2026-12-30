from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config

import json

from types import SimpleNamespace


from src.agent import runtime as loop_mod
from src.session.context_budget import estimate_tokens
from src.product.context import ContextBuilder
from src.product.resources.memory import WorkspaceMemory
from src.agent.runtime import AgentRuntime
from src.session.compaction_ops import KEEP_RECENT
from src.product.tool_replay import MAX_READONLY_REPLAY_RECOVERIES
from src.product.tool_progress import NO_PROGRESS_LIMIT, ToolProgress
from src.kernel.contracts import LLMResponse, ToolCallRequest
from tests.recording_helpers import recorder_at, records_at
from src.tools.background_tools import BackgroundManager, BackgroundScope
from src.tools.web_reader_tool import WebReaderTool


class _Registry:
    def __init__(
        self,
        *,
        readonly=True,
        repeatable=False,
        deterministic=False,
        replay_after_compaction=False,
    ):
        self.tool = SimpleNamespace(
            is_readonly=readonly,
            repeatable=repeatable,
            deterministic=deterministic,
            replay_after_compaction=replay_after_compaction,
        )
        self.execute_calls = 0
        self.policy = ToolPolicy.from_config(get_env_config())

    def get(self, name):
        return self.tool

    def execute(self, name, args):
        self.execute_calls += 1
        return '{"status":"ok","value":"fresh"}'

    def check_policy(self, name, arguments):
        return self.policy(name, arguments)


class _Context:
    @staticmethod
    def format_tool_result(call_id, name, result):
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": result,
        }


class _Trace:
    def __init__(self):
        self.events = []

    def write(self, event):
        self.events.append(event)

    def write_tool_result(
        self, *, call_id, result, tool_name, status, elapsed_ms, iteration
    ):
        self.events.append(
            {
                "type": "tool_result",
                "call_id": call_id,
                "result": result,
                "tool": tool_name,
                "status": status,
                "elapsed_ms": elapsed_ms,
                "iter": iteration,
            }
        )


def _loop(registry=None):
    loop = AgentRuntime(
        registry=registry or _Registry(), llm=SimpleNamespace(),
        background_manager=BackgroundManager(BackgroundScope(owner_id="replay-test")),
        memory=SimpleNamespace(run_dir="/tmp/test-run", increment=lambda *_args, **_kwargs: None),
    )
    return loop


def test_compaction_marks_lost_readonly_result_for_run_scoped_replay():
    loop = _loop()
    key = loop.replay._identical_call_key("read_url", {"url": "https://example.test/report"})
    assert key is not None
    loop.replay._called_ok.add(key)
    loop.replay._readonly_replay_cache[key] = '{"status":"ok","body":"report"}'
    reopened = loop.replay._unblock_lost_readonly_results([], {key})
    assert reopened == ["read_url"]
    assert key not in loop.replay._called_ok
    assert key in loop.replay._readonly_replay_ready
    assert key not in loop.replay._readonly_replay_protected


def test_replay_restores_result_without_external_execution():
    registry = _Registry()
    loop = _loop(registry)
    args = {"url": "https://example.test/report"}
    key = loop.replay._identical_call_key("read_url", args)
    assert key is not None
    cached = '{"status":"ok","body":"report"}'
    loop.replay._readonly_replay_cache[key] = cached
    loop.replay._readonly_replay_ready.add(key)
    loop.replay._readonly_replay_protected.add(key)
    tc = SimpleNamespace(name="read_url", arguments=args, id="replay-1")
    messages = []
    trace = _Trace()
    loop.tools.process([tc], _Context(), messages, trace, 22)
    assert registry.execute_calls == 0
    replayed_payload = __import__("json").loads(messages[-1]["content"])
    assert replayed_payload["status"] == "ok"
    assert replayed_payload["body"] == "report"
    assert replayed_payload["_vibe_replay"]["restored"] is True
    assert "continue the analysis" in replayed_payload["_vibe_replay"]["notice"]
    assert "freshness arguments" in replayed_payload["_vibe_replay"]["notice"]
    assert key in loop.replay._called_ok
    assert key not in loop.replay._readonly_replay_ready
    assert key in loop.replay._readonly_replay_protected
    assert trace.events[-1]["type"] == "tool_result_replayed"
    assert loop.delivery.progress.finish_iteration() is False
    assert loop.delivery.progress.stalled_iterations == 0


def test_repeatable_requires_explicit_compaction_replay_opt_in():
    loop = _loop(_Registry())
    ordinary_repeatable = _Registry(repeatable=True).get("poll")
    assert loop.replay._readonly_replay_allowed(ordinary_repeatable, {}) is False

    replayable_repeatable = _Registry(
        repeatable=True,
        replay_after_compaction=True,
    ).get("read_url")
    assert loop.replay._readonly_replay_allowed(replayable_repeatable, {"url": "x"}) is True


def test_no_cache_bypasses_repeatable_compaction_replay():
    loop = _loop(_Registry())
    replayable_repeatable = _Registry(
        repeatable=True,
        replay_after_compaction=True,
    ).get("read_url")
    assert (
        loop.replay._readonly_replay_allowed(
            replayable_repeatable,
            {"url": "x", "no_cache": True},
        )
        is False
    )


class _VisibilityRegistry:
    def __init__(self):
        self.probe_executions = 0
        self.other_executions = 0
        names = ["probe"] + [
            f"{prefix}-{i}"
            for prefix in ("warmup", "later")
            for i in range(KEEP_RECENT)
        ]
        self._tools = {
            name: SimpleNamespace(name=name, description="Offline visibility tool")
            for name in names
        }
        self.policy = ToolPolicy.from_config(get_env_config())

    @property
    def tool_names(self):
        return list(self._tools)

    def get_definitions(self):
        return []

    def get(self, name):
        return SimpleNamespace(
            is_readonly=True,
            repeatable=True,
            deterministic=False,
            replay_after_compaction=name == "probe",
        )

    def result(self, name):
        if name == "probe":
            value = "RESULT_PROBE metric_alpha metric_beta " + "x" * 160
        else:
            value = f"{name} " + "y" * 160
        return '{"status":"ok","value":"' + value + '"}'

    def execute(self, name, args):
        result = self.result(name)
        if name == "probe":
            self.probe_executions += 1
        else:
            self.other_executions += 1
        return result

    def check_policy(self, name, arguments):
        return self.policy(name, arguments)


def test_agent_loop_sends_replay_before_consuming_its_visibility_lease(
    monkeypatch, tmp_path
):
    assert KEEP_RECENT == 3
    assert MAX_READONLY_REPLAY_RECOVERIES == 6
    monkeypatch.setenv("PPI_TRADING_DISABLED", "True")
    monkeypatch.setattr(loop_mod, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(loop_mod, "SESSIONS_DIR", tmp_path / "sessions")
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    registry = _VisibilityRegistry()
    llm = _VisibilityLLM(registry, monkeypatch)
    loop = AgentRuntime(
        registry=registry,
        llm=llm,
        memory=WorkspaceMemory(run_dir=str(run_dir)),
        max_iterations=5,
    )
    result = loop.run("Inspect the offline probe markers.")

    assert result["status"] == "success"
    assert registry.probe_executions == 1
    assert len(llm.requests) == 4
    assert any("RESULT_PROBE" in m.get("content", "") for m in llm.requests[1] if m["role"] == "tool")
    assert any(m["content"].startswith("[CLEARED FROM CONTEXT:") for m in llm.requests[2]
               if m.get("tool_call_id") == "probe-original")
    delivered = next(
        message
        for message in llm.requests[3]
        if message.get("tool_call_id") == "probe-replay"
    )
    assert "RESULT_PROBE" in delivered["content"]
    assert "metric_alpha" in delivered["content"]
    assert "metric_beta" in delivered["content"]
    assert loop.replay._readonly_replay_visibility_pending == set()

    events = records_at(run_dir)
    assert sum(event["type"] == "tool_result_replayed" for event in events) == 1
    assert sum(event["type"] == "replay_visibility_consumed" for event in events) == 1

    # The successful fourth request consumed the one-decision lease. A later
    # ordinary Layer 1 pass can now clear the replay behind KEEP_RECENT tools.
    post_request_trace = recorder_at(run_dir)
    loop._context_compactor._microcompact_and_unblock(llm._last_messages, post_request_trace, 4)
    post_request_trace.close()
    delivered_after = next(
        message
        for message in llm._last_messages
        if message.get("tool_call_id") == "probe-replay"
    )
    assert delivered_after["content"].startswith("[CLEARED FROM CONTEXT:")


class _VisibilityLLM:
    model_name = "offline-visibility-stub"

    def __init__(self, registry, monkeypatch):
        self.registry = registry
        self.monkeypatch = monkeypatch
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.requests.append([dict(message) for message in messages])
        self._last_messages = messages
        decision = len(self.requests)
        if decision == 1:
            calls = [ToolCallRequest("probe-original", "probe", {"query": "offline"})]
            calls.extend(
                ToolCallRequest(f"warmup-{i}", f"warmup-{i}", {"i": i})
                for i in range(KEEP_RECENT)
            )
        elif decision == 2:
            # Consume the original batch first. Only a later request may lose it.
            calls = [ToolCallRequest("spacer", "warmup-0", {"i": 99})]
        elif decision == 3:
            calls = [ToolCallRequest("probe-replay", "probe", {"query": "offline"})]
            calls.extend(
                ToolCallRequest(f"later-{i}", f"later-{i}", {"i": i})
                for i in range(KEEP_RECENT)
            )
        else:
            return LLMResponse(content="Offline probe inspected.")

        future = list(messages)
        future.append(ContextBuilder.format_assistant_tool_calls(calls))
        for call in calls:
            future.append(
                ContextBuilder.format_tool_result(
                    call.id, call.name, self.registry.result(call.name)
                )
            )
        self.monkeypatch.setattr(
            "src.session.context_budget.CompactionBudget.micro_at",
            max(1, int(estimate_tokens(future) * 0.8)),
        )
        return LLMResponse(tool_calls=calls)


def test_repeatable_opt_in_runs_normally_before_compaction_then_stays_replay_protected():
    registry = _Registry(repeatable=True, replay_after_compaction=True)
    loop = _loop(registry)
    args = {"url": "https://example.test/report"}
    messages = []
    trace = _Trace()

    tc1 = SimpleNamespace(name="read_url", arguments=args, id="call-1")
    loop.tools.process([tc1], _Context(), messages, trace, 1)
    assert registry.execute_calls == 1

    # Before compaction loss, repeatable keeps its ordinary refresh semantics.
    tc2 = SimpleNamespace(name="read_url", arguments=args, id="call-2")
    loop.tools.process([tc2], _Context(), messages, trace, 2)
    assert registry.execute_calls == 2

    key = loop.replay._identical_call_key("read_url", args)
    assert key is not None
    reopened = loop.replay._unblock_lost_readonly_results([], {key})
    assert reopened == ["read_url"]
    assert key in loop.replay._readonly_replay_ready
    assert key not in loop.replay._readonly_replay_protected

    # First exact call after loss is restored from the run-scoped cache, and
    # only a restored key is protected against an immediate re-fetch.
    tc3 = SimpleNamespace(name="read_url", arguments=args, id="call-3")
    loop.tools.process([tc3], _Context(), messages, trace, 3)
    assert registry.execute_calls == 2
    assert key not in loop.replay._readonly_replay_ready
    assert key in loop.replay._readonly_replay_protected

    # An immediate identical repeat must not escape to the external source or
    # replay the same payload again just because the tool is repeatable. The
    # restored result is already visible, so the exact-call protection gate
    # returns a synthetic skip and tells the planner to continue with it.
    tc4 = SimpleNamespace(name="read_url", arguments=args, id="call-4")
    loop.tools.process([tc4], _Context(), messages, trace, 4)
    assert registry.execute_calls == 2
    assert sum(e["type"] == "tool_result_replayed" for e in trace.events) == 1
    assert messages[-1]["content"]
    assert '"skipped": true' in messages[-1]["content"]
    assert "restored from the run-scoped replay cache" in messages[-1]["content"]

    # If compaction removes the replay again, the same key can be restored once
    # more without a network fetch.
    loop.replay._unblock_lost_readonly_results([], {key})
    tc5 = SimpleNamespace(name="read_url", arguments=args, id="call-5")
    loop.tools.process([tc5], _Context(), messages, trace, 5)
    assert registry.execute_calls == 2
    assert sum(e["type"] == "tool_result_replayed" for e in trace.events) == 2


def test_no_cache_executes_externally_even_after_normal_read_is_protected():
    registry = _Registry(repeatable=True, replay_after_compaction=True)
    loop = _loop(registry)
    normal_args = {"url": "https://example.test/report"}
    normal_key = loop.replay._identical_call_key("read_url", normal_args)
    assert normal_key is not None
    loop.replay._readonly_replay_cache[normal_key] = '{"status":"ok","body":"cached"}'
    loop.replay._readonly_replay_protected.add(normal_key)

    fresh_args = {"url": "https://example.test/report", "no_cache": True}
    tc = SimpleNamespace(name="read_url", arguments=fresh_args, id="fresh-1")
    loop.tools.process([tc], _Context(), [], _Trace(), 6)
    assert registry.execute_calls == 1
    assert loop.replay._readonly_replay_visibility_pending == set()


def test_different_repeatable_arguments_still_execute_externally_after_protection():
    registry = _Registry(repeatable=True, replay_after_compaction=True)
    loop = _loop(registry)
    protected_args = {"url": "https://example.test/a"}
    protected_key = loop.replay._identical_call_key("read_url", protected_args)
    assert protected_key is not None
    loop.replay._readonly_replay_cache[protected_key] = '{"status":"ok","body":"a"}'
    loop.replay._readonly_replay_protected.add(protected_key)

    tc = SimpleNamespace(
        name="read_url",
        arguments={"url": "https://example.test/b"},
        id="different-1",
    )
    loop.tools.process([tc], _Context(), [], _Trace(), 7)
    assert registry.execute_calls == 1


def test_web_reader_declares_repeatable_compaction_replay_contract():
    tool = WebReaderTool()
    assert tool.is_readonly is True
    assert tool.repeatable is True
    assert tool.replay_after_compaction is True
    assert tool.deterministic is False


def test_mutating_tools_and_existing_deterministic_cache_stay_separate():
    loop = _loop(_Registry(readonly=False))
    assert loop.replay._readonly_replay_allowed(loop.registry.get("write_file"), {}) is False
    deterministic = _Registry(deterministic=True).get("financial_rigor")
    assert loop.replay._readonly_replay_allowed(deterministic, {}) is False


def test_replay_only_iterations_remain_bounded_by_no_progress_limit():
    progress = ToolProgress()
    for iteration in range(NO_PROGRESS_LIMIT + 1):
        progress.mark_context_restored()
        stopped = progress.finish_iteration()
        if stopped:
            break
    assert stopped is True
    assert progress.stalled_iterations == NO_PROGRESS_LIMIT
    assert iteration <= NO_PROGRESS_LIMIT


def test_past_the_replay_budget_a_lost_call_runs_again() -> None:
    """The budget bounds replay, not access to evidence: once it is spent, a
    lost call runs again as it does without replay, instead of being refused
    with "use the previous result" for a payload the model cannot see."""
    registry = _Registry(repeatable=True, replay_after_compaction=True)
    loop = _loop(registry)
    args = {"url": "https://example.test/report"}
    key = loop.replay._identical_call_key("read_url", args)
    assert key is not None
    loop.replay._called_ok.add(key)
    loop.replay._readonly_replay_cache[key] = '{"status":"ok","body":"report"}'
    loop.replay._readonly_replay_protected.add(key)
    loop.replay._readonly_replay_recoveries = MAX_READONLY_REPLAY_RECOVERIES

    reopened = loop.replay._unblock_lost_readonly_results([], {key})

    assert reopened == ["read_url"]
    assert key not in loop.replay._called_ok
    assert key not in loop.replay._readonly_replay_protected

    messages = []
    trace = _Trace()
    tc = SimpleNamespace(name="read_url", arguments=args, id="budget-exhausted")
    loop.tools.process([tc], _Context(), messages, trace, 9)

    assert registry.execute_calls == 1
    assert "skipped" not in messages[-1]["content"]
    assert not any(e["type"] == "tool_result_replayed" for e in trace.events)
    assert key not in loop.replay._readonly_replay_ready


def test_a_first_loss_after_the_budget_is_spent_elsewhere_runs_again() -> None:
    """A non-repeatable call lost for the first time, after other calls used
    the budget, used to stay in the success set and come back as "already
    completed successfully. Use the previous result." (#1488 review)."""
    registry = _Registry()
    loop = _loop(registry)
    args = {"symbol": "600519.SH"}
    loop.tools.process([SimpleNamespace(name="get_stock_news", arguments=args, id="n1")], _Context(), [], _Trace(), 1)
    key = loop.replay._identical_call_key("get_stock_news", args)
    loop.replay._readonly_replay_recoveries = MAX_READONLY_REPLAY_RECOVERIES

    assert loop.replay._unblock_lost_readonly_results([], {key}) == ["get_stock_news"]
    messages = []
    loop.tools.process([SimpleNamespace(name="get_stock_news", arguments=args, id="n2")], _Context(), messages, _Trace(), 2)

    assert registry.execute_calls == 2
    assert "skipped" not in messages[-1]["content"]


def test_one_compaction_cannot_replay_past_the_budget() -> None:
    """The cap is checked when a call is restored, not when keys are reopened:
    with one recovery left, four lost keys give one replay and three re-runs."""
    registry = _Registry()
    loop = _loop(registry)
    calls = [{"symbol": f"S{i}"} for i in range(4)]
    for i, args in enumerate(calls):
        loop.tools.process([SimpleNamespace(name="get_stock_news", arguments=args, id=f"s{i}")], _Context(), [], _Trace(), 1)
    loop.replay._readonly_replay_recoveries = MAX_READONLY_REPLAY_RECOVERIES - 1
    loop.replay._unblock_lost_readonly_results([], {loop.replay._identical_call_key("get_stock_news", a) for a in calls})

    trace = _Trace()
    for i, args in enumerate(calls):
        loop.tools.process([SimpleNamespace(name="get_stock_news", arguments=args, id=f"r{i}")], _Context(), [], trace, 2)

    assert sum(e["type"] == "tool_result_replayed" for e in trace.events) == 1
    assert registry.execute_calls == 4 + 3
    assert loop.replay._readonly_replay_recoveries == MAX_READONLY_REPLAY_RECOVERIES


class _ReadAndWriteRegistry:
    """factor_analysis reads a file that a bash call rewrites."""

    def __init__(self):
        self.version = "v1"
        self.execute_calls = 0
        self.policy = ToolPolicy.from_config(get_env_config())

    def get(self, name):
        return SimpleNamespace(
            is_readonly=name != "bash", repeatable=False, deterministic=False, replay_after_compaction=False
        )

    def execute(self, name, args):
        self.execute_calls += 1
        if name == "bash":
            self.version = "v2"
            return '{"status":"ok"}'
        return '{"status":"ok","version":"%s"}' % self.version

    def check_policy(self, name, arguments):
        return self.policy(name, arguments)


def test_a_write_makes_earlier_readonly_results_unreplayable() -> None:
    """A result cached before a write may describe a file the write changed:
    after the write, a lost call runs again and reads the new file."""
    registry = _ReadAndWriteRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)
    loop.tools.process([SimpleNamespace(name="bash", arguments={"command": "python make_factor.py"}, id="w1")], _Context(), [], _Trace(), 2)
    assert loop.replay._readonly_replay_visibility_pending == set()
    key = loop.replay._identical_call_key("factor_analysis", read)
    loop.replay._unblock_lost_readonly_results([], {key})

    messages = []
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f2")], _Context(), messages, _Trace(), 3)

    assert json.loads(messages[-1]["content"])["version"] == "v2"
    assert "_vibe_replay" not in messages[-1]["content"]


def test_without_a_write_the_lost_result_is_restored() -> None:
    """The other side of the write rule: nothing written, so no re-run."""
    registry = _ReadAndWriteRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)
    loop.replay._unblock_lost_readonly_results([], {loop.replay._identical_call_key("factor_analysis", read)})

    messages = []
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f2")], _Context(), messages, _Trace(), 2)

    assert registry.execute_calls == 1
    assert "_vibe_replay" in messages[-1]["content"]


class _ReadAndRememberRegistry:
    """factor_analysis is readonly; remember mutates only cross-session
    memory, unrelated to anything factor_analysis reads."""

    def __init__(self):
        self.execute_calls = 0
        self.policy = ToolPolicy.from_config(get_env_config())

    def get(self, name):
        return SimpleNamespace(
            is_readonly=(name == "factor_analysis"), repeatable=False,
            deterministic=False, replay_after_compaction=False,
            invalidates_readonly_cache=(name != "remember"),
        )

    def check_policy(self, name, arguments):
        return self.policy(name, arguments)

    def execute(self, name, args):
        self.execute_calls += 1
        return '{"status":"ok"}'


def test_an_unrelated_remember_call_does_not_force_a_readonly_result_to_rerun() -> None:
    """remember() mutates ~/.vibe-trading/memory/, not the workspace a
    readonly tool reads -- it must not blow away the whole replay cache.
    """
    registry = _ReadAndRememberRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)
    loop.tools.process(
        [SimpleNamespace(name="remember", arguments={"action": "save", "content": "note"}, id="m1")],
        _Context(), [], _Trace(), 2,
    )
    loop.replay._unblock_lost_readonly_results([], {loop.replay._identical_call_key("factor_analysis", read)})

    messages = []
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f2")], _Context(), messages, _Trace(), 3)

    assert registry.execute_calls == 2  # factor_analysis once, remember once -- no second factor_analysis run
    assert "_vibe_replay" in messages[-1]["content"]


def test_a_write_lets_a_nonrepeatable_readonly_call_run_again_without_compaction() -> None:
    """Without compaction, a read after a write must not be skipped as a duplicate."""
    registry = _ReadAndWriteRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)
    loop.tools.process([SimpleNamespace(name="bash", arguments={"command": "python make_factor.py"}, id="w1")], _Context(), [], _Trace(), 2)

    messages = []
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f2")], _Context(), messages, _Trace(), 3)

    assert registry.execute_calls == 3
    assert json.loads(messages[-1]["content"])["version"] == "v2"


def _write_then_read_in_one_batch(loop, read: dict, call_id: str) -> list:
    """Send one provider batch: the bash rewrite, then the identical read."""
    messages = []
    loop.tools.process(
        [SimpleNamespace(name="bash", arguments={"command": "python make_factor.py"}, id="w1"),
         SimpleNamespace(name="factor_analysis", arguments=read, id=call_id)],
        _Context(), messages, _Trace(), 9,
    )
    return messages


def test_a_read_after_a_write_in_the_same_batch_is_not_skipped_as_a_duplicate() -> None:
    """Planning the read before the write ran skipped it as already done (#2529)."""
    registry = _ReadAndWriteRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)

    messages = _write_then_read_in_one_batch(loop, read, "f2")

    assert [m["tool_call_id"] for m in messages] == ["w1", "f2"]
    assert json.loads(messages[-1]["content"]) == {"status": "ok", "version": "v2"}
    assert registry.execute_calls == 3


def test_a_read_after_a_write_in_the_same_batch_is_not_replayed_from_before_it() -> None:
    """A replay-ready read in the batch must not restore the pre-write result (#2529)."""
    registry = _ReadAndWriteRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), [], _Trace(), 1)
    loop.replay._unblock_lost_readonly_results([], {loop.replay._identical_call_key("factor_analysis", read)})

    messages = _write_then_read_in_one_batch(loop, read, "f2")

    assert [m["tool_call_id"] for m in messages] == ["w1", "f2"]
    assert json.loads(messages[-1]["content"]) == {"status": "ok", "version": "v2"}


class _MissingUntilWrittenRegistry(_ReadAndWriteRegistry):
    """factor_analysis fails until bash creates its input."""

    def __init__(self, *, write_succeeds=True):
        super().__init__()
        self.write_succeeds = write_succeeds

    def execute(self, name, args):
        self.execute_calls += 1
        if name == "bash":
            if not self.write_succeeds:
                return '{"status":"error","error":"exit 1"}'
            self.version = "v2"
            return '{"status":"ok"}'
        if self.version == "v1":
            return '{"status":"error","error":"factor.csv not found"}'
        return '{"status":"ok","version":"v2"}'


def test_a_blocked_read_runs_after_a_write_in_the_same_batch_creates_its_input() -> None:
    """The failure block lifted by a successful write applies to the rest of its batch (#2529)."""
    registry = _MissingUntilWrittenRegistry()
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    for index in range(2):
        loop.tools.process(
            [SimpleNamespace(name="factor_analysis", arguments=read, id=f"e{index}")], _Context(), [], _Trace(), 1 + index,
        )

    messages = _write_then_read_in_one_batch(loop, read, "f3")

    assert [m["tool_call_id"] for m in messages] == ["w1", "f3"]
    assert json.loads(messages[-1]["content"]) == {"status": "ok", "version": "v2"}


def test_a_failed_write_in_the_batch_keeps_the_failure_block_and_call_order() -> None:
    """Control: a write that failed changed nothing, so the block stays (#2529)."""
    registry = _MissingUntilWrittenRegistry(write_succeeds=False)
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    for index in range(2):
        loop.tools.process(
            [SimpleNamespace(name="factor_analysis", arguments=read, id=f"e{index}")], _Context(), [], _Trace(), 1 + index,
        )

    messages = _write_then_read_in_one_batch(loop, read, "f3")

    assert [m["tool_call_id"] for m in messages] == ["w1", "f3"]
    assert json.loads(messages[-1]["content"])["skipped"] is True
    assert registry.execute_calls == 3


def test_compaction_restores_the_latest_read_when_an_older_result_survives() -> None:
    """A small pre-write result must not hide loss of the larger post-write read."""
    registry = _ReadAndWriteRegistry()
    original_execute = registry.execute

    def execute(name, args):
        result = original_execute(name, args)
        if name == "factor_analysis" and registry.version == "v2":
            payload = json.loads(result)
            payload["detail"] = "x" * 240
            return json.dumps(payload)
        return result

    registry.execute = execute
    loop = _loop(registry)
    read = {"factor_csv": "factor.csv"}
    messages = []
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f1")], _Context(), messages, _Trace(), 1)
    loop.tools.process([SimpleNamespace(name="bash", arguments={"command": "python make_factor.py"}, id="w1")], _Context(), messages, _Trace(), 2)
    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f2")], _Context(), messages, _Trace(), 3)
    for index in range(3):
        loop.tools.process(
            [SimpleNamespace(
                name="factor_analysis",
                arguments={"factor_csv": f"later-{index}.csv"},
                id=f"later-{index}",
            )],
            _Context(), messages, _Trace(), 4 + index,
        )

    loop._context_compactor._microcompact_and_unblock(messages, _Trace(), 7)
    by_id = {message.get("tool_call_id"): message for message in messages}
    assert json.loads(by_id["f1"]["content"])["version"] == "v1"
    assert by_id["f2"]["content"].startswith("[CLEARED FROM CONTEXT:")

    loop.tools.process([SimpleNamespace(name="factor_analysis", arguments=read, id="f3")], _Context(), messages, _Trace(), 8)

    restored = json.loads(messages[-1]["content"])
    assert restored["version"] == "v2"
    assert restored["_vibe_replay"]["restored"] is True
    assert registry.execute_calls == 6
