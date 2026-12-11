"""Use real session HTTP entry points with scripted main and background models."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from threading import Event

import httpx

from src.desk import lead
from src.desk.lead_budget import DeskModel
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.providers.settings import ModelOptions, ProviderConfig
from src.swarm.store import SwarmStore, swarm_runs_root
from src.tools.desk_runs_tool import desk_runs
from src.tools.spawn_agent_tool import child_exclusion
from src.tools.swarm_tool import RunDeskTool, SwarmTool

_USAGE = {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20}
_NOTICE = "后台运行已完成"


def _tool_call(name, **arguments):
    return LLMResponse(tool_calls=[ToolCallRequest(name, name, arguments)], usage_metadata=_USAGE)


def test_main_chat_replies_while_desk_runs_then_sees_completion_once(tmp_path, monkeypatch):
    import api_server
    from src.api import state, swarm_routes
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.session.events import EventBus
    from src.session.service import SessionService
    from src.session.store import SessionStore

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

    class SlowDesk:
        def __init__(self, **kwargs):
            pass

        def chat(self, messages, **kwargs):
            if messages[0]["content"].startswith("You are the lead"):
                tool_result = next((item["content"] for item in messages if item["role"] == "tool"), None)
                if tool_result is None:
                    return _tool_call("delegate", steps=["bull_bear_debate_bull", "bull_bear_debate_bear"], blind=True)
                citation = tool_result.splitlines()[0]
                return LLMResponse(
                    content=f"The research team completed its review. {citation}",
                    usage_metadata=_USAGE,
                )
            started.set()
            assert release.wait(10), "Desk was held past the concurrency assertion"
            return LLMResponse(content="The research team completed its review.", usage_metadata=_USAGE)

        def close(self):
            pass

    monkeypatch.setattr(lead, "DeskModel", partial(DeskModel, provider=SlowDesk))
    latest_inputs = {}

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

                await send("What is a notebook?", "Here is your normal chat reply.")
                assert _NOTICE not in latest_inputs["What is a notebook?"]
                assert lead.read_desk_run(run.id).status == "running"

                release.set()
                await wait_for(lambda: any(event.type == "desk.finished" for event in store.read_events(run.id)))
                assert desk_events == ["desk.started", "desk.finished"]
                read = json.loads(desk_runs("read", run.id, origin_session=sid))
                assert read["status"] == "partial"
                assert read["report_markdown"]
                assert {task["tokens_used"] for task in read["subtasks"]} == {20}
                assert all(task["elapsed_seconds"] > 0 for task in read["subtasks"])
                assert read["evidence"]
                assert read["usage"]["tokens_used"] == 80
                assert json.loads(desk_runs("status", run.id, origin_session="other"))["status"] == "error"
                report = await client.get(f"/api/desk/runs/{run.id}/report")
                assert report.text == read["report_markdown"]
                evidence = await client.get(f"/api/desk/runs/{run.id}/evidence")
                assert evidence.status_code == 200, evidence.text
                assert evidence.json()["projection"]["records"] == read["evidence"]

                await send("Any updates?", "Here is your normal chat reply.")
                assert latest_inputs["Any updates?"].count(_NOTICE) == 1
                assert run.id in latest_inputs["Any updates?"]
                assert read["summary"] in latest_inputs["Any updates?"]
                await send("Thanks.", "Here is your normal chat reply.")
                assert _NOTICE not in latest_inputs["Thanks."]
            finally:
                release.set()

    asyncio.run(scenario())


class _NoIndex:
    def index_session(self, *args):
        pass

    def index_message(self, *args):
        pass
