"""Exercise Desk accounting and tool dispatch over the real provider's HTTP adapter."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from hashlib import sha256
from threading import Event
from time import monotonic, sleep

import httpx
import pytest

import src.desk.entry as entry
import src.desk.model_client as model_client_module
import src.desk.runner as runner_module
from src.config.limits import TOOL_RESULT_LIMIT
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation, EvidenceKind
from src.desk.definitions import compile_definition
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.model_client import ProviderModelClient
from src.desk.runner import run_desk
from src.providers.session_context import bind_llm_session_id, current_llm_session_id, reset_llm_session_id
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus, TaskStatus
from src.swarm.runtime import SwarmRuntime
from src.tools.market_data_tool import MarketDataTool
from src.tools.stock_news_tool import StockNewsTool

from .test_e2e import COMMITTEE, FIXTURE, VARIABLES, _records
from .test_e2e import isolated as isolated
from .test_e2e import registry as registry
from .test_entry import _wait_for_terminal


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
    return replace(definition, nodes=nodes)


def _initial(need, variables, as_of, tools):
    row = FIXTURE["initial"].get(need.data_surface)
    return _records(row, frozenset({"macro", "report"})) if row else ()


def _tool(id_, name, arguments=None):
    return {
        "id": id_, "type": "function",
        "function": {"name": name, "arguments": json.dumps({"codes": ["DEMO"]} if arguments is None else arguments)},
    }


def _completion(*, output=None, content=None, tools=(), used=(31, 19)):
    body = {"role": "assistant", "content": None}
    if tools:
        body["tool_calls"] = list(tools)
    else:
        if content is None:
            content = {"outputs": {output: {"text": "Evidence reviewed.", "evidence_ids": []}}}
        body["content"] = json.dumps(content)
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

    def install(handler, *, max_tokens="128"):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, req: transport.handle_request(req))
        environment = {
            "LANGCHAIN_PROVIDER": "openai", "OPENAI_API_KEY": "sk-desk-test", "OPENAI_BASE_URL": "https://desk.invalid/v1",
            "LANGCHAIN_MODEL_NAME": "desk-mock",
        }
        if max_tokens is not None:
            environment["LANGCHAIN_MAX_TOKENS"] = max_tokens
        config = resolve_config(environment=environment)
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


def test_production_committee_plans_and_refetches_over_provider(
    isolated, registry, mocked_transport, monkeypatch, tmp_path,
):
    """Use the enabled compatibility entry and fetch live-stamped evidence over fake tools."""
    install, tool_calls = mocked_transport
    registry.policy = replace(registry.policy, prefixes=("get_fundamentals",))
    families = tmp_path / "families.yaml"
    families.write_text(f"{COMMITTEE}: 机构委员会\n", encoding="utf-8")
    config = tmp_path / "desk.yaml"
    config.write_text("families: {机构委员会: desk}\npreview: true\nrollback_to_classic: false\n", encoding="utf-8")
    monkeypatch.setattr(entry, "_CONFIG_PATH", config)
    monkeypatch.setattr(entry, "_FAMILIES_PATH", families)
    monkeypatch.delenv("VIBE_TRADING_DESK_FAMILIES", raising=False)
    initial = {"codes": ["DEMO-A"], "start_date": "2026-10-01", "end_date": "2026-10-02"}
    benchmark = {"codes": ["DEMO-B"], "start_date": "2026-09-01", "end_date": "2026-09-30"}
    late = {"end_date": "2026-10-05", "start_date": "2026-10-03", "codes": ["DEMO-A"]}
    responses = {
        initial["end_date"]: json.dumps({"observed_at": "2026-10-02T10:00:00+00:00", "data": {"close": 40}}),
        benchmark["end_date"]: json.dumps({"data": "x" * 10_000}),
        late["end_date"]: json.dumps({"trade_date": "2026-10-05", "data": {"close": 42}}),
    }

    def market(_tool, **kwargs):
        tool_calls.append(kwargs)
        return responses[kwargs["end_date"]]

    monkeypatch.setattr(MarketDataTool, "execute", market)
    monkeypatch.setattr(StockNewsTool, "execute", lambda *_args, **_kwargs: '{"ok":false,"error":"Fixture unavailable"}')
    planner_calls = []
    seen_nodes = set()

    def handler(req):
        assert req.url.host == "desk.invalid"
        body = json.loads(req.content)
        system, user, *followups = body["messages"]
        prompt = user["content"]
        if system["content"].startswith("Plan and execute"):
            planner_calls.append(body)
            assert body.get("max_completion_tokens", body.get("max_tokens")) == DEFAULT_BUDGET_PROFILE.role.tokens // 4
            plan = json.loads(prompt)
            needs = {need["need_id"]: need for need in plan["needs"]}
            assert plan["variables"] == VARIABLES
            assert needs["security.price_history"]["tool_name"] == "get_market_data"
            assert "bull_bear_debate" in needs["security.price_history"]["nodes"]
            assert needs["market.execution_costs"]["tool_name"] is None
            tools = {item["function"]["name"]: item["function"]["parameters"] for item in body["tools"]}
            assert "get_fundamentals" not in tools
            assert "need_id" in tools["get_market_data"]["required"]
            assert "run_dir" not in tools["get_market_data"]["properties"]
            if not followups:
                return _completion(tools=[
                    _tool("match", "get_market_data", {"need_id": "security.price_history", **initial}),
                    _tool("benchmark", "get_market_data", {"need_id": "market.benchmark_history", **benchmark}),
                    _tool("mismatch", "get_market_data", {"need_id": "issuer.statements", **late}),
                    _tool("denied", "get_fundamentals", {"need_id": "security.valuation"}),
                    _tool("failure", "get_stock_news", {"need_id": "issuer.events"}),
                ])
            replies = {item["tool_call_id"]: item["content"] for item in followups if item["role"] == "tool"}
            assert "TRUNCATED" in replies["benchmark"]
            assert all("error" in json.loads(replies[key]) for key in ("mismatch", "denied", "failure"))
            return _completion(content={})

        evidence = json.loads(prompt.split("## Evidence\n", 1)[1].split("\n\n## Output ports", 1)[0])
        observations = [row for row in evidence["records"] if row["kind"] == "observation"]
        ports = prompt.split("## Output ports\n", 1)[1].split("\n\n", 1)[0]
        assert "tools" not in body
        if "## Debate\n" in prompt:
            turn = prompt.split("## Debate\n", 1)[1].split("\n", 1)[0]
            seen_nodes.add(turn)
            side, round_label = turn.split(", ")
            claim = {
                "claim_id": side, "text": "Price evidence assessed.",
                "evidence_ids": [observations[0]["evidence_id"]], "reversal_condition": "Review new evidence.",
            }
            if round_label == "round 1":
                content = {"claims": [claim]}
                if side == "bull":
                    assert "Refetch routes" in prompt
                    content["refetch"] = {
                        "need_id": "security.price_history", "port": "snapshot", "reason": "Confirm later prices",
                        "selector": {"subjects": ["DEMO-A"], "fields": ["close"], "limit": 1},
                        "arguments": late,
                    }
                return _completion(content=content)
            assert len(observations) == 2
            return _completion(content={"claims": [], "rebuttals": [{
                "target_claim_id": "bear" if side == "bull" else "bull", "stance": "support",
                "text": "Later prices reviewed.", "evidence_ids": [
                    next(row["evidence_id"] for row in observations if row["value"].get("trade_date"))
                ],
            }]})
        outputs = {port.split(" ", 1)[0]: {"text": "Evidence reviewed.", "evidence_ids": []}
                   for port in ports.split(", ")}
        seen_nodes.update(outputs)
        return _completion(content={"outputs": outputs})

    client = install(handler, max_tokens=None)
    monkeypatch.setattr(entry, "start_desk_run", partial(entry.start_desk_run, registry=registry, model_client=client))
    runtime = SwarmRuntime(store=isolated, policy=registry.policy)
    pending = entry.start_swarm_run(runtime, COMMITTEE, VARIABLES)
    run = _wait_for_terminal(isolated, pending.id)

    assert tool_calls == [initial, benchmark, late]
    assert len(planner_calls) == 2
    assert {"bull, round 1", "bear, round 1", "bull, round 2", "bear, round 2",
            "audit_findings", "decision", "report_md"} <= seen_nodes
    assert "## Data gaps" in run.final_report
    assert "security.valuation" in run.final_report and "issuer.statements" in run.final_report
    directory = isolated.run_dir(run.id) / "desk"
    cutoff = datetime.fromisoformat(json.loads((directory / "run_card.json").read_text())["as_of"])
    expected = datetime.fromisoformat(run.created_at) + timedelta(seconds=DEFAULT_BUDGET_PROFILE.run.seconds)
    assert cutoff == expected
    ledger = FileEvidenceLedger(directory, as_of=cutoff, node_grants={"report": True})
    projection = ledger.project(ledger.get_snapshot().snapshot_id, node_id="report")
    observations = sorted((row for row in projection.records if row.kind is EvidenceKind.OBSERVATION),
                          key=lambda row: row.available_at)
    assert len(observations) == 3
    for record, args in zip(observations, (initial, benchmark, late), strict=True):
        encoded = json.dumps(args, sort_keys=True, separators=(",", ":")).encode()
        expected_hash = sha256(responses[args["end_date"]].encode()).hexdigest()
        assert record.locator == f"tool:get_market_data?args_sha256={sha256(encoded).hexdigest()}&result_sha256={expected_hash}"
        assert record.content_hash == evidence_content_hash(record)
        assert datetime.fromisoformat(run.created_at) < record.available_at == record.retrieved_at < cutoff
    assert observations[0].observed_at == datetime.fromisoformat("2026-10-02T10:00:00+00:00")
    assert observations[1].observed_at is None
    assert observations[1].value["truncated"] is True
    assert len(observations[1].value["result"]) <= TOOL_RESULT_LIMIT
    assert observations[2].observed_at == datetime.fromisoformat("2026-10-05T00:00:00+00:00")
    assert {record.source for record in projection.records if record.kind is EvidenceKind.FAILURE} == {
        "get_market_data", "get_fundamentals", "get_stock_news",
    }


@pytest.mark.parametrize("provider", ["openai_codex", "copilot", "claude_cli"])
def test_unsupported_provider_has_desk_specific_error(provider, registry):
    """Keep unsupported adapters out of the Desk provider path."""
    config = resolve_config(environment={"LANGCHAIN_PROVIDER": "openai", "OPENAI_API_KEY": "sk-desk-test"})
    with pytest.raises(ValueError, match=rf"Desk does not support the {provider} provider"):
        ProviderModelClient(registry, snapshot=replace(config, provider=provider))
