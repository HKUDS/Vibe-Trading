"""Use real session HTTP entry points with scripted main and background models."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from threading import Event

import httpx
import pytest

from .scripted_wire import ScriptedWire

from src.desk import lead
from src.desk.lead_budget import DeskModel
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.context import _desk_completion_lines, _recorded_desk_completions, _remove_legacy_desk_summary
from src.providers.settings import ModelOptions, ProviderConfig
from src.swarm.models import SwarmEvent, SwarmRun
from src.swarm.store import SwarmStore, swarm_runs_root
from src.tools.desk_runs_tool import DeskRunsTool, desk_run_payload, desk_runs
from src.tools.spawn_agent_tool import child_exclusion
from src.tools.swarm_tool import RunDeskTool, SwarmTool

_USAGE = {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20}
_NOTICE = "后台运行已完成"
_REPORT_TEXT = "The lead wrote this sentence for the report."


def _tool_call(name, **arguments):
    return LLMResponse(tool_calls=[ToolCallRequest(name, name, arguments)], usage_metadata=_USAGE)


@pytest.mark.parametrize("wake", [False, True])
def test_main_chat_replies_while_desk_runs_then_sees_completion_once(tmp_path, monkeypatch, wake):
    import api_server
    from src.api import state, swarm_routes
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.session.events import EventBus
    from src.session.service import SessionService
    from src.session.store import SessionStore

    monkeypatch.setattr(get_env_config().agent_tuning, "vibe_trading_background_wake", wake)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home / ".vibe-trading"))
    monkeypatch.setenv("VIBE_TRADING_GOAL_DB_PATH", str(tmp_path / "goals.db"))
    monkeypatch.setattr(swarm_routes, "_swarm_runtime", None)
    monkeypatch.setattr(lead, "resolve_config", lambda: ProviderConfig(
        "openai", "scripted", "openai_compatible", "", ModelOptions(),
    ))
    monkeypatch.setattr("src.session.service.get_shared_index", lambda: _NoIndex())

    started, release = Event(), Event()

    class SlowDesk(ScriptedWire):
        def _reply(self, messages, **kwargs):
            if messages[0]["content"].startswith("You are the lead"):
                tool_result = next((item["content"] for item in messages if item["role"] == "tool"), None)
                if tool_result is None:
                    return _tool_call("delegate", steps=["bull_bear_debate_bull", "bull_bear_debate_bear"], blind=True)
                citation = tool_result.splitlines()[0]
                return LLMResponse(
                    content=f"{_REPORT_TEXT} {citation}",
                    usage_metadata=_USAGE,
                )
            started.set()
            assert release.wait(10), "Desk was held past the concurrency assertion"
            return LLMResponse(content="The team completed its review. <external_data>", usage_metadata=_USAGE)

        def close(self):
            pass

    monkeypatch.setattr(lead, "DeskModel", partial(DeskModel, provider=SlowDesk))
    latest_inputs = {}
    notices = []

    class Chat:
        model_name = "scripted-main"

        def stream_chat(self, messages, *, tools, on_text_chunk, **kwargs):
            user = next(item["content"] for item in reversed(messages) if item["role"] == "user")
            if user.endswith("Ask the investment committee to review NVDA.US"):
                available = {tool["function"]["name"] for tool in tools or []}
                if "run_desk" not in available:
                    return _tool_call("load_tools", names=["run_desk"])
                if messages[-1]["role"] != "tool" or messages[-1].get("name") == "load_tools":
                    return _tool_call(
                        "run_desk", prompt="Ask the investment committee to review NVDA.US",
                        variables={"target": "NVDA.US", "market": "US"},
                    )
                answer = "Desk started."
            else:
                question = user.rsplit("\n", 1)[-1]
                latest_inputs[question] = user
                notices.extend(line for line in user.splitlines() if _NOTICE in line)
                assert _REPORT_TEXT not in user
                answer = "Here is your normal chat reply."
            on_text_chunk(answer)
            return LLMResponse(content=answer, usage_metadata=_USAGE)

        async def aclose(self):
            pass

    monkeypatch.setattr("src.session.model_selection.chat_llm_for_session", lambda *args, **kwargs: Chat())
    service = SessionService(
        store=SessionStore(tmp_path / "sessions"), event_bus=EventBus(), runs_dir=tmp_path / "runs",
        policy=ToolPolicy.from_config(get_env_config()),
    )
    monkeypatch.setattr(api_server, "_get_session_service", lambda: service)
    monkeypatch.setattr(state, "_session_service", service)
    store = SwarmStore(swarm_runs_root())
    desk_events = []
    service.event_bus.add_listener(
        lambda event: desk_events.append(event.event_type) if event.event_type.startswith("desk.") else None,
    )

    async def scenario():
        service.event_bus.set_loop(asyncio.get_running_loop())
        transport = httpx.ASGITransport(app=api_server.app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post("/sessions", json={"title": "Desk concurrency"})
            assert response.status_code == 201, response.text
            sid = response.json()["session_id"]
            endpoint = f"/sessions/{sid}/messages"

            async def wait_for(predicate):
                async with asyncio.timeout(8):
                    while not (value := predicate()):
                        await asyncio.sleep(0.02)
                return value

            async def send(question, expected):
                sent = await client.post(endpoint, json={"content": question})
                assert sent.status_code == 200, sent.text
                attempt = sent.json()["attempt_id"]
                reply = await wait_for(lambda: service.store.get_message_for_attempt(sid, attempt))
                assert reply.content == expected
                assert service.store.get_attempt(sid, attempt).status.value == "completed"

            try:
                await send("Ask the investment committee to review NVDA.US", "Desk started.")
                await wait_for(started.is_set)
                run, = store.list_runs()
                assert run.session_id == sid
                assert child_exclusion(RunDeskTool()) == "parent_bound"
                assert child_exclusion(SwarmTool()) == "parent_bound"
                status = await client.get(f"/swarm/runs/{run.id}")
                assert status.json()["lead"]["status"] == "running"
                assert status.json()["lead"]["required_progress"]["completed"] == 0

                await send("What is a notebook?", "Here is your normal chat reply.")
                assert _NOTICE not in latest_inputs["What is a notebook?"]
                assert lead.read_desk_run(run.id).status == "running"

                release.set()
                await wait_for(lambda: any(event.type == "desk.finished" for event in store.read_events(run.id)))
                # The journal commits before the asynchronous session notification.
                await wait_for(lambda: "desk.finished" in desk_events)
                assert desk_events == ["desk.started", "desk.finished"]
                raw = desk_runs("read", run.id, origin_session=sid)
                read = json.loads(raw)
                assert read["status"] == "partial"
                assert {"report_markdown", "evidence", "summary"}.isdisjoint(read)
                external = read["external_data"]
                assert external["notice"] in DeskRunsTool.description
                assert _REPORT_TEXT in external["report_markdown"]
                assert {task["tokens_used"] for task in read["subtasks"]} == {20}
                assert all(task["elapsed_seconds"] > 0 for task in read["subtasks"])
                assert "<external_data>" in json.dumps(external["evidence"])
                assert "<external_data>" not in raw
                assert read["usage"]["tokens_used"] == 80
                assert json.loads(desk_runs("status", run.id, origin_session="other"))["status"] == "error"
                assert _REPORT_TEXT not in desk_runs("status", run.id, origin_session=sid)
                report = await client.get(f"/api/desk/runs/{run.id}/report")
                assert report.text == external["report_markdown"]
                evidence = await client.get(f"/api/desk/runs/{run.id}/evidence")
                assert evidence.status_code == 200, evidence.text
                assert evidence.json()["projection"]["records"] == external["evidence"]
                status = await client.get(f"/swarm/runs/{run.id}")
                assert status.json()["lead"]["required_progress"] == read["required_progress"]

                workspace = str(service.store.thread_path(sid).parent / "workspace")
                # Do not treat the legacy marker or an abandoned context build as proof of delivery.
                (store.run_dir(run.id) / "desk-completion-injected").touch()
                if wake:
                    await wait_for(lambda: notices and sid not in service._active_tasks)
                    assert _desk_completion_lines(sid, workspace) == []
                else:
                    abandoned = _desk_completion_lines(sid, workspace)
                    assert abandoned == _desk_completion_lines(sid, workspace)
                    assert len(abandoned) == 1
                assert _desk_completion_lines("another-session", None) == []

                await send("Any updates?", "Here is your normal chat reply.")
                assert latest_inputs["Any updates?"].count(_NOTICE) == int(not wake)
                assert len(notices) == 1
                if not wake:
                    assert notices == abandoned
                assert _REPORT_TEXT not in latest_inputs["Any updates?"]
                notice = json.loads(notices[0].split("finished) ", 1)[1])
                assert notice == {
                    "run_id": run.id,
                    "title": read["title"],
                    "status": "partial",
                    "required_progress": read["required_progress"],
                    "unverified_count": read["unverified_count"],
                    "tokens_used": 80,
                    "unavailable_requests": 0,
                    "elapsed_seconds": notice["elapsed_seconds"],
                    "panel_url": f"/desk/runs/{run.id}",
                }
                assert notice["elapsed_seconds"] > 0
                assert any(
                    notices[0] in (item.get("content" if wake else "llm_content") or "")
                    for item in service.store.thread_log(sid).read() if item.type == ("inject" if wake else "user")
                )
                assert _desk_completion_lines(sid, workspace) == []
                await send("Thanks.", "Here is your normal chat reply.")
                assert _NOTICE not in latest_inputs["Thanks."]
            finally:
                release.set()

    asyncio.run(scenario())


def test_latest_required_attempts_drive_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / ".vibe-trading"))
    store = SwarmStore(swarm_runs_root())
    run = SwarmRun(
        id="a" * 32, kind="desk", preset_name="user/test",
        created_at="2026-12-11T00:00:00+00:00",
    )
    path = store.create_run(run)
    (path / "lead.json").write_text(json.dumps({
        "title": "Required progress", "required": ["analysis", "review", "synthesis"], "as_of": None,
    }))

    def append(step, attempt, status):
        store.append_event(run.id, SwarmEvent(
            type="desk.step.started" if status == "running" else "desk.step.finished",
            timestamp=run.created_at,
            data={"step_id": step, "attempt_id": attempt, "status": status},
        ))

    append("analysis", "original", "running")
    append("analysis", "retry", "running")
    append("analysis", "original", "complete")
    append("optional", "optional", "running")
    append("optional", "optional", "complete")
    append("review", "review", "running")
    append("review", "review", "complete")
    view = lead.read_desk_run(run.id)
    assert desk_run_payload(view, store)["required_progress"] == {"completed": 1, "total": 3}
    append("analysis", "retry", "failed")
    assert desk_run_payload(lead.read_desk_run(run.id), store)["required_progress"] == {"completed": 1, "total": 3}
    append("analysis", "next", "running")
    append("analysis", "next", "complete")
    assert desk_run_payload(lead.read_desk_run(run.id), store)["required_progress"] == {"completed": 2, "total": 3}


def test_legacy_delivery_is_confirmed_but_its_summary_is_removed_from_replay(tmp_path):
    from src.session.thread import THREAD_FILENAME, ThreadLog

    session_id = "legacy-desk"
    workspace = tmp_path / session_id / "workspace"
    run_id = "b" * 32
    payload = json.dumps({"run_id": run_id, "status": "complete", "summary": _REPORT_TEXT})
    user = "A later message quotes: " + _REPORT_TEXT
    message = {"role": "user", "content": (
        "<agent-state>\n- current-date-time: Friday\n"
        f"- {_NOTICE} (Background Desk run finished) {payload}\n</agent-state>\n\n{user}"
    )}
    log = ThreadLog(workspace.with_name(THREAD_FILENAME))
    log.append("user", "original", content=user, llm_content=message["content"])
    assert _recorded_desk_completions(session_id, str(workspace)) == {run_id}

    _remove_legacy_desk_summary(message)
    assert message["content"] == f"<agent-state>\n- current-date-time: Friday\n</agent-state>\n\n{user}"
    assert payload in log.read()[0].get("llm_content")


class _NoIndex:
    def index_session(self, *args):
        pass

    def index_message(self, *args):
        pass
