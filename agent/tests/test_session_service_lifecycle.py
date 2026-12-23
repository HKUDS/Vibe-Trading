"""Session lifecycle invariants: one run per session, honest terminal states."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import asyncio
import time
from pathlib import Path

import pytest

from src.session.events import EventBus
from src.session.models import Attempt, AttemptStatus
from src.session.migration import migrate_session
from src.session.replay import replay
from src.session.thread import ThreadLog
import tempfile
import json
from src.session.attempts import STOPPED_MARKER, format_result_message
from src.session.models import SessionBusyError
from src.session.service import SessionService
from src.session.store import SessionStore


class _DummyIndex:
    def index_session(self, session_id: str, title: str) -> None:
        del session_id, title

    def index_message(self, session_id: str, role: str, content: str) -> None:
        del session_id, role, content


def _service(tmp_path: Path, monkeypatch) -> SessionService:
    monkeypatch.setattr("src.session.service.get_shared_index", lambda: _DummyIndex())
    return SessionService(
        policy=ToolPolicy.from_config(get_env_config()),
        store=SessionStore(tmp_path / "sessions"),
        event_bus=EventBus(),
        runs_dir=tmp_path / "runs",
    )


def _stub_agent(service: SessionService, monkeypatch, result: dict, *, gate=None):
    """Replace the session agent factory run method with a stub returning ``result``.

    Args:
        service: Service under test.
        monkeypatch: pytest monkeypatch fixture.
        result: Result dict the fake agent returns.
        gate: Optional asyncio.Event the fake agent waits on before returning,
            used to hold a run in flight while a second send is attempted.
    """

    async def _fake(attempt, messages=None, **kwargs):
        del attempt, messages, kwargs
        if gate is not None:
            await gate.wait()
        return dict(result)

    monkeypatch.setattr(service._factory, "run", _fake)


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_second_send_is_refused_while_the_first_run_is_in_flight(tmp_path, monkeypatch):
    """The claim is taken synchronously, so no second attempt is ever created."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="busy")
        gate = asyncio.Event()
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"}, gate=gate)

        first = await service.send_message(session.session_id, "one")
        assert first["attempt_id"]

        with pytest.raises(SessionBusyError):
            await service.send_message(session.session_id, "two")

        # The refused send must not have persisted a message or an attempt.
        assert [m.content for m in service.store.get_messages(session.session_id)] == ["one"]
        stored = service.store.get_session(session.session_id)
        assert stored.last_attempt_id == first["attempt_id"]

        gate.set()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        assert session.session_id not in service._inflight

    asyncio.run(scenario())


def test_claim_is_released_after_the_run_finishes(tmp_path, monkeypatch):
    """A sequential second send succeeds once the first run reaches a terminal state."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="sequential")
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"})

        await service.send_message(session.session_id, "one")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        assert session.session_id not in service._inflight

        second = await service.send_message(session.session_id, "two")
        assert second["attempt_id"]

    asyncio.run(scenario())


def test_claim_is_released_when_the_agent_raises(tmp_path, monkeypatch):
    """An exception inside the run must not strand the session as busy."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="boom")

        async def _explode(attempt, messages=None, **kwargs):
            del attempt, messages, kwargs
            raise RuntimeError("agent exploded")

        monkeypatch.setattr(service._factory, "run", _explode)

        await service.send_message(session.session_id, "one")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        assert session.session_id not in service._inflight
        stored = service.store.get_session(session.session_id)
        attempt = service.store.get_attempt(session.session_id, stored.last_attempt_id)
        assert attempt.status == AttemptStatus.FAILED

    asyncio.run(scenario())


def test_non_user_roles_never_claim_the_session(tmp_path, monkeypatch):
    """System/assistant messages create no attempt, so they must not block sends."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="notes")
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"})

        await service.send_message(session.session_id, "note", role="system")
        assert session.session_id not in service._inflight
        assert await service.send_message(session.session_id, "real")

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Terminal states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("streamed", ["", "Two of the three markets are loaded:"])
def test_cancelled_run_is_cancelled_not_failed(tmp_path, monkeypatch, streamed):
    """A cooperative cancel gets its own status, event and reply text.

    The reply keeps what the turn streamed before the stop, followed by a
    short stopped marker, instead of replacing it with a bare notice.
    """

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="cancel")
        seen: list[tuple[str, dict]] = []
        service.event_bus.add_listener(lambda event: seen.append((event.event_type, event.data)))
        _stub_agent(
            service,
            monkeypatch,
            {"status": "cancelled", "reason": "cancelled by user", "streamed_text": streamed},
        )

        await service.send_message(session.session_id, "go")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break

        stored = service.store.get_session(session.session_id)
        attempt = service.store.get_attempt(session.session_id, stored.last_attempt_id)
        assert attempt.status == AttemptStatus.CANCELLED
        assert any(event == "run.cancelled" for event, _ in seen)
        assert not any(event == "run.failed" for event, _ in seen)
        reply = service.store.get_messages(session.session_id)[-1]
        expected = f"{streamed}\n\n{STOPPED_MARKER}" if streamed else STOPPED_MARKER
        assert reply.content == expected
        assert reply.metadata["status"] == "cancelled"

    asyncio.run(scenario())


def test_metrics_reach_the_attempt_and_the_reply(tmp_path, monkeypatch):
    """Loaded metrics were dropped on the floor before reaching the reply."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="metrics")
        _stub_agent(
            service,
            monkeypatch,
            {"status": "success", "content": "done", "metrics": {"sharpe": 1.25}},
        )

        await service.send_message(session.session_id, "backtest")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break

        stored = service.store.get_session(session.session_id)
        attempt = service.store.get_attempt(session.session_id, stored.last_attempt_id)
        assert attempt.metrics == {"sharpe": 1.25}
        reply = service.store.get_messages(session.session_id)[-1]
        assert reply.metadata["metrics"] == {"sharpe": 1.25}

    asyncio.run(scenario())


def test_generated_report_links_persist_and_stream_identically(tmp_path, monkeypatch):
    """A model omission must not hide a successfully generated report."""
    async def scenario():
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="report")
        report = {"report_id": "a" * 32, "filename": "研究报告.pdf", "download_url": "/api/reports/" + "a" * 32}

        async def _fake(attempt, messages=None, **kwargs):
            # The trail is projected from the turn's thread items, which the
            # loop writes as it runs.
            thread = service.store.thread_log(attempt.session_id)
            thread.append("turn_start", attempt.attempt_id, prompt=attempt.prompt)
            thread.append("user", attempt.attempt_id, content=attempt.prompt, llm_content=attempt.prompt)
            thread.append("assistant", attempt.attempt_id, content=None, phase="commentary", tool_calls=[
                {"id": "call-w", "type": "function", "function": {"name": "write_file", "arguments": "{}"}},
            ])
            thread.append("tool_result", attempt.attempt_id, tool_call_id="call-w", name="write_file",
                          content='{"status":"ok"}', status="ok", artifact=report)
            return {"status": "success", "content": "Report saved."}

        monkeypatch.setattr(service._factory, "run", _fake)
        events = []
        service.event_bus.add_listener(lambda event: events.append((event.event_type, event.data)))
        await service.send_message(session.session_id, "create report")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        reply = service.store.get_messages(session.session_id)[-1]
        assert reply.metadata["generated_reports"] == [report]
        assert "[研究报告.pdf](/api/reports/" in reply.content
        completed = next(data for kind, data in events if kind == "run.completed")
        assert completed["summary"] == reply.content
    asyncio.run(scenario())


def test_empty_successful_answer_says_so():
    """An empty answer must not be dressed up as a finished strategy run."""
    attempt = Attempt(session_id="s" * 12, prompt="p")
    attempt.mark_completed(summary="")
    message = format_result_message(attempt)
    assert "without producing any text output" in message
    assert "Strategy execution completed" not in message


# ---------------------------------------------------------------------------
# Legacy history (sessions recorded before thread.jsonl)
# ---------------------------------------------------------------------------


def migrated_history(messages):
    """Replay archived rows through the real one-time migration."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        rows = [{"role": m.role, "content": m.content, "metadata": getattr(m, "metadata", {})}
                for m in messages[:-1]]
        (path / "messages.jsonl").write_text("\n".join(json.dumps(row) for row in rows))
        migrate_session(path)
        return replay(ThreadLog(path / "thread.jsonl").read())


def test_one_oversized_message_is_kept_whole_for_the_context_budget():
    """No character cap: replayed history is sized by the loop's context budget.

    The 12,000-character window this replaced truncated the newest reply; the
    loop's compaction layers now decide what has to shrink.
    """
    messages = [
        type("M", (), {"role": "user", "content": "older turn"})(),
        type("M", (), {"role": "assistant", "content": "x" * 20000})(),
        type("M", (), {"role": "user", "content": "current turn is dropped"})(),
    ]
    history = migrated_history(messages)
    assert [m["content"] for m in history] == ["older turn", "x" * 20000]


def test_normal_history_is_untouched():
    """Messages are passed through unchanged; the current turn is left out."""
    messages = [
        type("M", (), {"role": "user", "content": "first"})(),
        type("M", (), {"role": "assistant", "content": "second"})(),
        type("M", (), {"role": "user", "content": "current turn is dropped"})(),
    ]
    history = migrated_history(messages)
    assert [m["content"] for m in history] == ["first", "second"]


def _turn(role, content, run_id=None):
    return type("M", (), {"role": role, "content": content, "metadata": {"run_id": run_id} if run_id else {}})()


def test_assistant_reply_carries_its_run_id_into_the_next_turn():
    """The run id lives only in message metadata; the marker survives a long reply and is not duplicated.

    This is the legacy path. A thread-backed session replays the user message
    as sent, whose ``<agent-state>`` names the run directory
    (``test_session_conversation_kernel.py`` checks that).
    """
    run_id = "20261026_230021_46_a7d6f2"
    history = migrated_history(
        [_turn("user", "backtest"), _turn("assistant", "done", run_id), _turn("user", "deeper")]
    )
    assert [m["content"] for m in history] == ["backtest", f"[prev_run: {run_id}]\ndone"]

    long_reply = migrated_history([_turn("assistant", "x" * 20000, run_id), _turn("user", "now")])
    assert long_reply[-1]["content"].startswith(f"[prev_run: {run_id}]")
    marked = _turn("assistant", f"see [prev_run: {run_id}]", run_id)
    assert migrated_history([marked, _turn("user", "now")])[0]["content"].count("[prev_run:") == 1


@pytest.mark.parametrize("run_id", ["../../etc/passwd", "a b", "x\ny", "", 42])
def test_hostile_run_ids_in_metadata_never_reach_the_prompt(run_id):
    message = type("M", (), {"role": "assistant", "content": "reply", "metadata": {"run_id": run_id}})()
    assert migrated_history([message, _turn("user", "now")])[0]["content"] == "reply"


def test_claim_is_released_when_pre_run_bookkeeping_fails(tmp_path, monkeypatch):
    """A failure before the agent even starts must not brick the session.

    mark_running/update_attempt/emit used to run outside the try, so a disk
    error there stranded the claim and every later send returned 409.
    """

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="bookkeeping")
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"})

        original = service.store.update_attempt
        calls = {"n": 0}

        def _fail_first(attempt):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("no space left on device")
            return original(attempt)

        monkeypatch.setattr(service.store, "update_attempt", _fail_first)

        await service.send_message(session.session_id, "one")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        assert session.session_id not in service._inflight
        # And the session is usable again.
        monkeypatch.setattr(service.store, "update_attempt", original)
        assert await service.send_message(session.session_id, "two")

    asyncio.run(scenario())


def test_cancel_before_the_agent_loop_exists_releases_the_claim(tmp_path, monkeypatch):
    """cancel_current must work while the registry is still being built.

    _active_loops is only populated once construction finishes, so a run that
    hangs earlier (e.g. MCP discovery) previously held the claim forever.
    """

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="hung")
        never = asyncio.Event()
        _stub_agent(service, monkeypatch, {"status": "success"}, gate=never)

        await service.send_message(session.session_id, "one")
        await asyncio.sleep(0.02)
        assert session.session_id in service._inflight
        assert service.cancel_current(session.session_id) is True

        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        assert session.session_id not in service._inflight

        stored = service.store.get_session(session.session_id)
        attempt = service.store.get_attempt(session.session_id, stored.last_attempt_id)
        assert attempt.status == AttemptStatus.CANCELLED

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Start-time provenance
# ---------------------------------------------------------------------------


def test_attempt_started_event_carries_wall_clock_start(tmp_path, monkeypatch):
    """A client that (re)connects mid-attempt resumes its elapsed clock from
    the real start, so the event must carry it rather than leave the client to
    guess from its own reconnect time."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="started-at")
        seen: list[tuple[str, dict]] = []
        service.event_bus.add_listener(lambda event: seen.append((event.event_type, event.data)))
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"})

        before = time.time()
        await service.send_message(session.session_id, "go")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        after = time.time()

        started = [data for event, data in seen if event == "run.started"]
        assert len(started) == 1
        stored = service.store.get_session(session.session_id)
        assert started[0]["turn_id"] == stored.last_attempt_id
        assert isinstance(started[0]["started_at"], float)
        assert before <= started[0]["started_at"] <= after

    asyncio.run(scenario())


def test_completed_reply_and_terminal_event_carry_attempt_timing(tmp_path, monkeypatch):
    """History hydration needs the attempt's real start: the first tool call is
    only a lower bound (the model thinks before it reaches for a tool, and a
    pure-text turn has no tools), so the reply persists ``started_at`` next to
    ``elapsed_ms`` and the terminal event carries both ends."""

    async def scenario() -> None:
        service = _service(tmp_path, monkeypatch)
        session = service.create_session(title="timing")
        seen: list[tuple[str, dict]] = []
        service.event_bus.add_listener(lambda event: seen.append((event.event_type, event.data)))
        _stub_agent(service, monkeypatch, {"status": "success", "content": "ok"})

        before = time.time()
        await service.send_message(session.session_id, "go")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session.session_id not in service._inflight:
                break
        after = time.time()

        started = next(data for event, data in seen if event == "run.started")
        completed = next(data for event, data in seen if event == "run.completed")
        reply = service.store.get_messages(session.session_id)[-1]

        assert reply.role == "assistant"
        # Two clocks: Attempt.mark_running() and the turn_start item ts; a loaded
        # runner puts tens of ms between them (0.0226s on CI run 46364974388).
        assert abs(reply.metadata["started_at"] - started["started_at"]) < 0.5
        assert before <= reply.metadata["started_at"] <= after
        assert reply.metadata["elapsed_ms"] >= 0
        assert abs(completed["started_at"] - started["started_at"]) < 0.5
        assert completed["started_at"] <= completed["ended_at"] <= after
        assert completed["elapsed_ms"] == reply.metadata["elapsed_ms"]

    asyncio.run(scenario())


def test_attempt_records_and_round_trips_its_wall_clock_start():
    """``started_at`` outlives the event ring buffer only if it is persisted
    with the attempt; legacy attempt files without it must still load."""
    attempt = Attempt(session_id="s1", prompt="go")
    assert attempt.started_at is None

    before = time.time()
    attempt.mark_running()
    assert isinstance(attempt.started_at, float)
    assert before <= attempt.started_at <= time.time()

    restored = Attempt.from_dict(attempt.to_dict())
    assert restored.started_at == attempt.started_at
    assert restored.status == AttemptStatus.RUNNING

    legacy = attempt.to_dict()
    del legacy["started_at"]
    assert Attempt.from_dict(legacy).started_at is None


def _finish(service: SessionService, session_id: str) -> tuple:
    """Run one stubbed turn and return its stored reply and terminal event data."""

    async def scenario():
        events: list = []
        service.event_bus.add_listener(events.append)
        await service.send_message(session_id, "Analyze")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if session_id not in service._inflight:
                break
        terminal = [e for e in events if e.event_type in {"run.completed", "run.failed", "run.cancelled"}][-1]
        return service.store.get_messages(session_id)[-1], terminal.data

    return asyncio.run(scenario())


@pytest.mark.parametrize("result,kept", [
    # A truncated answer is retained by the loop with a failed status.
    ({"status": "failed", "content": "Observed findings",
      "reason": "provider output truncated (length); partial answer retained api_key=sk-private"},
     "Observed findings"),
    # An answer released past a goal budget or a pending write is degraded.
    ({"status": "success", "content": "Observed findings", "degraded": True,
      "reason": "run ended without writing the task target file(s): report.md"},
     "Observed findings"),
])
def test_partial_delivery_and_reason_survive_store_and_sse(tmp_path, monkeypatch, result, kept):
    """The retained answer and the run's degraded/reason reach the stored reply and the stream."""
    service = _service(tmp_path, monkeypatch)
    session = service.create_session(title="partial")
    _stub_agent(service, monkeypatch, result)

    reply, terminal = _finish(service, session.session_id)

    assert kept in reply.content
    assert terminal["summary"] == reply.content
    reason = reply.metadata["reason"]
    assert "sk-private" not in reason and reason.startswith(result["reason"].split(" api_key")[0])
    assert terminal["display"]["reason"] == reason
    if result["status"] == "failed":
        assert reply.content.endswith(f"Execution failed: {reason}")
        assert "degraded" not in reply.metadata
    else:
        assert reply.content == kept
        assert reply.metadata["degraded"] is True
        assert terminal["display"]["degraded"] is True


def test_failure_reason_that_quotes_the_answer_is_not_repeated(tmp_path, monkeypatch):
    """A no-progress stop carries its recovery answer inside the reason already."""
    service = _service(tmp_path, monkeypatch)
    session = service.create_session(title="no-progress")
    answer = "I stopped because 8 tool rounds in a row produced no new information."
    result = {"status": "failed", "content": answer, "reason": "no_progress: " + answer}
    _stub_agent(service, monkeypatch, result)

    reply, terminal = _finish(service, session.session_id)

    assert reply.content == f"Execution failed: no_progress: {answer}"
    assert terminal["summary"] == reply.content


def test_session_task_cancellation_keeps_provider_until_executor_finishes(tmp_path, monkeypatch):
    """Cancelling the session task must not close the client the agent thread still uses."""
    import threading
    from src.agent.tools import ToolRegistry

    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    closing, finish_close = asyncio.Event(), asyncio.Event()
    used_after_close: list[bool] = []

    class _Client:
        runtime_snapshot = None

        async def aclose(self) -> None:
            closing.set()
            await finish_close.wait()
            closed.set()

    class _Agent:
        def __init__(self, **kwargs) -> None:
            del kwargs
            self.cancelled = threading.Event()

        def cancel(self) -> None:
            self.cancelled.set()

        def run(self, **kwargs) -> dict:
            del kwargs
            entered.set()
            release.wait(5)
            used_after_close.append(closed.is_set())
            return {"status": "cancelled", "content": "", "reason": "cancelled by user"}


    monkeypatch.setattr("src.session.model_selection.chat_llm_for_session", lambda config, **kwargs: _Client())
    monkeypatch.setattr("src.tools.build_registry", lambda **kwargs: ToolRegistry(policy=ToolPolicy.from_config(get_env_config())))
    monkeypatch.setattr("src.agent.runtime.AgentRuntime", _Agent)
    monkeypatch.setattr("src.memory.store.MemoryStore", lambda *a, **k: None)
    monkeypatch.setattr("src.config.loader.load_runtime_agent_config", lambda overrides=None: object())
    monkeypatch.setattr("src.config.loader.sanitize_session_overrides", lambda overrides: dict(overrides))
    service = _service(tmp_path, monkeypatch)

    async def scenario() -> None:
        session = service.create_session(title="cancel")
        await service.send_message(session.session_id, "Analyze")
        task = service._active_tasks[session.session_id]
        try:
            for _ in range(300):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            agent = service._active_loops[session.session_id]
            task.cancel()
            await asyncio.sleep(0.05)
            assert agent.cancelled.is_set()
            assert not task.done()
            assert not closed.is_set()
            assert session.session_id in service._active_loops
        finally:
            release.set()
            await asyncio.wait_for(closing.wait(), 3)
            task.cancel()
            await asyncio.sleep(0)
            finish_close.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert closed.is_set()
        assert used_after_close == [False]
        assert session.session_id not in service._active_tasks

    asyncio.run(scenario())


def test_cancel_during_cold_start_releases_session_before_client_returns(tmp_path, monkeypatch):
    import threading

    async def scenario():
        service = _service(tmp_path, monkeypatch)
        sid = service.create_session(title="cold").session_id
        loop = asyncio.get_running_loop()
        started, closed = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        calls = []

        class Client:
            async def aclose(self):
                calls.append(asyncio.get_running_loop())
                closed.set()

        def create(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            return Client()

        monkeypatch.setattr("src.session.model_selection.chat_llm_for_session", create)
        await service.send_message(sid, "test")
        task = service._active_tasks[sid]
        try:
            await asyncio.wait_for(started.wait(), 3)
            assert service.cancel_current(sid)
            done, _ = await asyncio.wait([task], timeout=2)
            assert task in done and task.cancelled()
            assert sid not in service._inflight and not closed.is_set()
            assert service.shutdown(timeout=0) == ["client:opening"]
            attempt = service.store.get_attempt(sid, service.store.get_session(sid).last_attempt_id)
            assert attempt.status == AttemptStatus.CANCELLED
        finally:
            release.set()
        await asyncio.wait_for(closed.wait(), 3)
        await asyncio.gather(*service._factory.closing_clients, return_exceptions=True)
        assert calls == [loop]
        assert service.shutdown(timeout=0) == []

    asyncio.run(scenario())
