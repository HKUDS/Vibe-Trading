"""Exercise Desk accounting and tool dispatch over the real provider's HTTP adapter."""

from __future__ import annotations

import json
from dataclasses import replace
from threading import Event
from time import monotonic, sleep

import httpx
import pytest

import src.desk.model_client as model_client_module
import src.desk.runner as runner_module
from src.desk.contracts import Allocation
from src.desk.definitions import compile_definition
from src.desk.model_client import ProviderModelClient
from src.desk.runner import run_desk
from src.providers.session_context import bind_llm_session_id, current_llm_session_id, reset_llm_session_id
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus, TaskStatus
from src.tools.market_data_tool import MarketDataTool

from .test_e2e import AS_OF, FIXTURE, _records, isolated, registry


def _definition(role_limit):
    definition = compile_definition({
        "definition_id": "builtin/provider_probe",
        "revision": 1,
        "nodes": [
            {"node_id": "collect", "kind": "collect", "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]},
            {
                "node_id": "macro", "kind": "role", "role_ref": {"role_id": "builtin/macro_analysis"},
                "mode": "market",
            },
            {"node_id": "report", "kind": "report", "outputs": [{"name": "report_md", "schema": "report_md/v1"}]},
        ],
        "edges": [
            {"source": "collect", "target": "macro"},
            {"source": "macro", "target": "report"},
            {"source": "collect", "target": "macro", "binding": {"output_port": "snapshot", "input_port": "snapshot"}},
        ],
    })

    nodes = tuple(
        replace(node, budget_override=role_limit) if node.node_id == "macro" else node
        for node in definition.nodes
    )
    return replace(definition, as_of=AS_OF, nodes=nodes)


def _initial(need, variables, as_of, tools):
    row = FIXTURE["initial"].get(need.data_surface)
    return _records(row, frozenset({"macro", "report"})) if row else ()


def _tool(id_, name):
    return {
        "id": id_, "type": "function", "function": {"name": name, "arguments": '{"codes":["DEMO"]}'},
    }


def _completion(*, output=None, tools=(), used=(31, 19)):
    body = {"role": "assistant", "content": None}
    if tools:
        body["tool_calls"] = list(tools)
    else:
        body["content"] = json.dumps({"outputs": {output: {"text": "Evidence reviewed.", "evidence_ids": []}}})
    return httpx.Response(200, json={
        "id": "desk-mock", "object": "chat.completion", "created": 1, "model": "desk-mock",
        "choices": [{"index": 0, "message": body, "finish_reason": "tool_calls" if tools else "stop"}],
        "usage": {"prompt_tokens": used[0], "completion_tokens": used[1], "total_tokens": sum(used)},
    })


def _settlements(store, run_id):
    data = json.loads((store.run_dir(run_id) / "desk" / "budget.summary.json").read_text())
    return [item for item in data["settlements"] if item["token_source"] == "provider"]


@pytest.fixture
def mocked_transport(monkeypatch, registry):
    """Expose a recording market tool and a transport that can never reach the network."""
    calls = []

    def execute(_tool, **kwargs):
        calls.append((kwargs, current_llm_session_id()))
        return '{"status":"ok","data":"tool fixture"}'

    monkeypatch.setattr(MarketDataTool, "execute", execute)

    def install(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, req: transport.handle_request(req))
        config = resolve_config(environment={
            "LANGCHAIN_PROVIDER": "openai", "OPENAI_API_KEY": "sk-desk-test", "OPENAI_BASE_URL": "https://desk.invalid/v1",
            "LANGCHAIN_MODEL_NAME": "desk-mock", "LANGCHAIN_MAX_TOKENS": "128",
        })
        return ProviderModelClient(registry, snapshot=config)

    return install, calls


@pytest.mark.parametrize("scenario", ["authorized", "unauthorized_batch", "request_limit"])
def test_provider_submissions_settle_real_usage(scenario, isolated, registry, mocked_transport):
    """Tool dispatch, refusal, and follow-up admission are visible on the provider wire."""
    install, tool_calls = mocked_transport
    seen = []

    def handler(req):
        payload = json.loads(req.content)
        assert req.url.host == "desk.invalid" and req.url.path == "/v1/chat/completions"
        assert payload.get("max_completion_tokens", payload.get("max_tokens")) == 128
        assert current_llm_session_id() == "desk-model"
        seen.append(payload)
        if len(seen) == 1:
            assert [tool["function"]["name"] for tool in payload["tools"]] == ["get_market_data"]
            tools = [_tool("call-price", "get_market_data")]
            if scenario == "unauthorized_batch":
                tools.append(_tool("call-shell", "bash"))
            return _completion(tools=tools, used=(41, 17))
        if payload["messages"][-1]["role"] == "tool":
            assert payload["messages"][-1]["tool_call_id"] == "call-price"
            assert json.loads(payload["messages"][-1]["content"])["data"] == "tool fixture"
            return _completion(output="market_transmission", used=(47, 11))
        assert "tools" not in payload
        return _completion(output="report_md", used=(62, 14))

    client = install(handler)
    role_limit = Allocation(requests=1) if scenario == "request_limit" else None
    received = []
    token = bind_llm_session_id("desk-model")
    try:
        run = run_desk(
            _definition(role_limit), variables={}, store=isolated, registry=registry, initial_fetch=_initial,
            refetch_fetch=lambda *_: (), model_client=client, record_usage=received.append,
        )
    finally:
        reset_llm_session_id(token)

    expected = [58, 58, 76] if scenario == "authorized" else [58, 76]
    settlements = _settlements(isolated, run.id)
    assert [item["used"]["tokens"] for item in settlements] == expected
    assert [item["used"]["requests"] for item in settlements] == [1] * len(expected)
    assert len(seen) == len(received) == len(expected)
    assert run.total_input_tokens + run.total_output_tokens == sum(expected)
    assert run.token_source == "provider"
    if scenario == "authorized":
        assert run.status is RunStatus.completed and run.tasks[1].worker_iterations == 2
    else:
        assert run.status is RunStatus.failed and run.tasks[1].status is TaskStatus.failed
    assert tool_calls == ([] if scenario == "unauthorized_batch" else [({"codes": ["DEMO"]}, "desk-model")])


def test_late_usage_settles_after_node_deadline(isolated, registry, mocked_transport, monkeypatch):
    """An in-flight provider can settle after deadline without executing its late tool calls."""
    install, tool_calls = mocked_transport
    model_in_flight, release, expire = Event(), Event(), Event()
    timeout = 30

    def clock():
        return monotonic() + (timeout + 1 if expire.is_set() else 0)

    monkeypatch.setattr(runner_module, "monotonic", clock)
    monkeypatch.setattr(model_client_module, "monotonic", clock)

    def handler(req):
        body = json.loads(req.content)
        if body.get("tools"):
            model_in_flight.set()
            if not release.wait(15):
                pytest.fail("Test did not release the model response")
            return _completion(tools=[_tool("late-price", "get_market_data")], used=(43, 7))
        return _completion(output="report_md")

    pending = run_desk(
        _definition(Allocation(seconds=timeout)), variables={}, store=isolated, registry=registry, initial_fetch=_initial,
        refetch_fetch=lambda *_: (), model_client=install(handler), background=True,
    )
    try:
        assert pending.status is RunStatus.pending and model_in_flight.wait(10)
        expire.set()
        deadline = monotonic() + 10
        while monotonic() < deadline:
            terminal = isolated.load_run(pending.id)
            if terminal.status is RunStatus.failed:
                break
            sleep(0.01)
        else:
            pytest.fail("Coordinator did not honor the node deadline")
        assert terminal.report_is_partial
        assert terminal.total_input_tokens + terminal.total_output_tokens == 50
    finally:
        release.set()
    deadline = monotonic() + 10
    while monotonic() < deadline:
        final = isolated.load_run(pending.id)
        if final.total_input_tokens + final.total_output_tokens == 100:
            break
        sleep(0.01)
    else:
        pytest.fail("Provider's late usage did not settle")
    assert final.status is RunStatus.failed and final.final_report == terminal.final_report
    assert sum(item["used"]["tokens"] for item in _settlements(isolated, pending.id)) == 100
    assert tool_calls == []
