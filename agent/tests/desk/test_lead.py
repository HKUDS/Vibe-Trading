"""Exercise Desk through the real agent and store with scripted provider replies."""

from __future__ import annotations

import json
import sys
from dataclasses import replace

from datetime import date, timedelta
from functools import partial
from threading import Barrier, Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from .scripted_wire import ScriptedWire

from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from src.api import state
from src.config.accessor import get_env_config, reset_env_config
from src.desk import lead, playbook
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation
from src.desk.definitions import load_definition_document
from src.desk.frozen import _at
from src.desk.lead_budget import DeskModel, RunAccounting
from src.desk.model_client import _InputCalibration
from src.desk.playbook import Playbook, PlaybookStep, compile_playbook
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.identity.ledger import IdentityLedger
from src.product.tool_policy import ToolPolicy
from src.providers.settings import ModelOptions, ProviderConfig
from src.session.thread import ThreadLog
from src.run_store.models import RunStatus
from src.run_store.store import SwarmStore
from src.tools import desk_tool
from src.tools.market_data_tool import MarketDataTool
from src.tools.read_file_tool import ReadFileTool

_BUILD_DESK_REGISTRY = lead._build_desk_registry

_USAGE = {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20}
_AS_OF = "2026-10-06T20:00:00+00:00"


def _call(name, **arguments):
    return LLMResponse(tool_calls=[ToolCallRequest(f"call_{name}", name, arguments)], usage_metadata=_USAGE)


def _answer(text):
    return LLMResponse(content=text, usage_metadata=_USAGE)


def _playbook(*steps):
    return Playbook("builtin/test_desk", 1, "Test Desk", "Research an observation.", steps, ("Findings",), "en")


def _step(key, *, required=True, blind=None, after=()):
    return PlaybookStep(key, "builtin/bull_bear_debate", f"Assignment: {key}", blind, blind, required, after)


class _Observation(BaseTool):
    name = "get_stock_news"
    is_readonly = True

    def execute(self, **kwargs):
        return '{"status":"ok","close":42,"currency":"USD"}'


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home / ".vibe-trading"))
    store = SwarmStore(home / ".vibe-trading/swarm/runs")
    monkeypatch.setattr(lead, "swarm_runs_root", lambda: store.base_dir)
    provider = ProviderConfig("openai", "scripted", "openai_compatible", "", ModelOptions())
    monkeypatch.setattr(lead, "resolve_config", lambda: provider)

    def registry(names, *, policy, **kwargs):
        registry = ToolRegistry(policy=policy)
        registry.register(_Observation())
        registry.register(ReadFileTool(roots=policy.file_roots))
        return registry

    monkeypatch.setattr(lead, "_build_desk_registry", registry)
    return store


def _provider(monkeypatch, script, *, models=None, options=None, wire_context=""):
    class Client(ScriptedWire):
        def __init__(self, *, snapshot, **kwargs):
            super().__init__(snapshot=snapshot)
            assert snapshot.options.max_retries == 0
            assert snapshot.options.langchain_max_tokens > 0
            if models is not None:
                models.append(snapshot.model)
            if options is not None:
                options.append(snapshot.options)

        def _reply(self, messages, *, tools, timeout):
            return script(messages, tools or [])

    Client.wire_context = wire_context
    monkeypatch.setattr(lead, "DeskModel", partial(DeskModel, provider=Client))


def _limit_scripted_output(monkeypatch, limit):
    snapshot = lead.resolve_config()
    options = snapshot.options.model_copy(update={"langchain_max_tokens": limit})
    monkeypatch.setattr(lead, "resolve_config", lambda: replace(snapshot, options=options))


def _await_finish(store, run_id):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        events = store.read_events(run_id)
        if (events and events[-1].type == "desk.finished"
                and store.load_run(run_id).status not in {RunStatus.pending, RunStatus.running}):
            return lead.read_desk_run(run_id)
        sleep(0.02)
    pytest.fail(f"Desk run {run_id} did not finish")


def _tool_message(messages):
    return next((message["content"] for message in reversed(messages) if message["role"] == "tool"), None)


def test_required_coordination_preserves_opening_answers_for_nonblind_followup(sandbox, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_DESK_REPORT_RESERVE_TOKENS", "6500")

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            if '"shared_evidence": []' in messages[-1]["content"]:
                return _answer("Opening answer.")
            assert "earlier_steps" in messages[-1]["content"]
            return _answer("Follow-up answer.")
        if not _tool_message(messages):
            return replace(_call("delegate", steps=["opening"], blind=True), usage_metadata={
                "input_tokens": 1_000, "output_tokens": 15_000, "total_tokens": 16_000,
            })
        batch = json.loads(_tool_message(messages).splitlines()[-1])
        if tools:
            assert [tool["function"]["name"] for tool in tools] == ["delegate"]
            assert batch["results"][0]["step_id"] == "opening"
            return _call("delegate", steps=["followup"], blind=True,
                         shared_evidence=[batch["results"][0]["answer_id"]])
        assert batch["results"][0]["step_id"] == "followup"
        assert "Use the common final-report protocol." in messages[0]["content"]
        assert "Compare opposing views against the original evidence" in messages[0]["content"]
        return _answer("The follow-up used the opening answer.")

    _provider(monkeypatch, script)
    playbook = replace(
        _playbook(_step("opening", blind="opening"), _step("followup", after=("opening",))),
        final_report_instruction="Use the common final-report protocol.",
    )
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget(actual_token_limit=100_000))
    view = _await_finish(sandbox, run_id)
    assert view.missing_steps == ()
    assert [step["blind"] for step in view.subtasks] == [True, False]
    assert "follow-up" in view.report_markdown


@pytest.mark.parametrize("receipt_output, stopped", [(15_616, False), (15_843, True)])
def test_provider_input_buffer_covers_observed_review_drift_without_raising_output_cap(
    sandbox, monkeypatch, receipt_output, stopped,
):
    from src.desk import lead_budget

    monkeypatch.setattr(lead_budget, "estimate_tokens", lambda _: 18_967)
    account = RunAccounting(lead.RunBudget(), ceiling=600_000)
    account.reserve_steps(("review",), remaining=1, factor=1, minimum=1)
    provider = lead.resolve_config()

    class Client(ScriptedWire):
        def __init__(self, *, snapshot, **_):
            super().__init__(snapshot=snapshot)
            assert snapshot.options.langchain_max_tokens == 15_842

        def _reply(self, messages, **kwargs):
            return LLMResponse(content="Review findings.", usage_metadata={
                "input_tokens": 20_005, "output_tokens": receipt_output, "total_tokens": 20_005 + receipt_output,
            })

    policy = ToolPolicy.from_config(lead.get_env_config())
    model = DeskModel(
        policy, provider, account, "review", Allocation(), 15_842, lead.NodeStop(Event(), 30),
        lambda _: None, evidence_label=lambda _: None, input_reservation_margin=0.10, provider=Client,
        input_calibration=_InputCalibration(0),
    )
    model.stream_chat([{"role": "user", "content": "Complete the review. " * 2_000}])
    receipt, = account.usage()["request_ledger"].values()
    assert receipt["estimated_input"] == 20_864
    assert receipt["charged_tokens"] == 20_005 + receipt_output
    assert (account.phase() == "stopped") is stopped


@pytest.mark.parametrize("compacted", [False, True])
def test_lead_preserves_original_user_goal_once_after_compaction(sandbox, compacted):
    goal = "Compare two companies using the original research window."
    messages = [
        {"role": "system", "content": "Follow the playbook."},
        {"role": "user", "content": "Earlier research summary" if compacted else goal},
    ]
    original = list(messages)
    seen = []

    class Client(ScriptedWire):
        def _reply(self, messages, **kwargs):
            seen.extend(messages)
            return _answer("Research complete.")

    model = DeskModel(
        ToolPolicy.from_config(lead.get_env_config()), lead.resolve_config(),
        RunAccounting(lead.RunBudget(), ceiling=100_000), "lead", Allocation(), 500,
        lead.NodeStop(Event(), 30), lambda _: None, evidence_label=lambda _: None,
        input_calibration=_InputCalibration(0), objective=goal, provider=Client,
    )
    model.stream_chat(messages)
    assert seen == [original[0], {"role": "user", "content": goal}, *original[1 if compacted else 2:]]
    assert messages == original


def test_parallel_blind_batch_capture_ledger_verification_and_session_isolation(sandbox, monkeypatch):
    children_ready = Barrier(2)
    child_prompts = []
    session_events = []
    bus = type("Bus", (), {"emit": lambda self, *args: session_events.append(args)})()
    monkeypatch.setattr(state, "_session_service", type("Service", (), {"event_bus": bus})())

    def script(messages, tools):
        system = messages[0]["content"]
        names = {tool["function"]["name"] for tool in tools}
        result = _tool_message(messages)
        if system.startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["up", "down"], blind=True)
            if not result.startswith("[E"):
                values = json.loads(result)["evidence"]
                key = next(key for key, value in values.items() if value == {"close": 42})
                return _answer(f"## Findings\n\nThe source close was USD 42 [{key}].")
            tag, payload = result.split("\n", 1)
            assert tag.startswith("[E")
            results = json.loads(payload)["results"]
            assert {entry["status"] for entry in results} == {"complete"}
            assert results[0]["evidence_ids"] != results[1]["evidence_ids"]
            assert "independent child finding" in payload
            assert "close\":42" not in payload
            return _call("read_evidence", ids=results[0]["evidence_ids"], fields=["close"])
        assert "delegate" not in names
        assert not names & {"spawn_agent", "run_desk", "bash", "remember"}
        assert result is None or result.startswith("[E")
        if result is None:
            child_prompts.append(messages[-1]["content"])
            children_ready.wait(timeout=4)
            return _call("get_stock_news")
        return _answer(f"independent child finding {result.splitlines()[0]}")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(_step("up", blind="open"), _step("down", blind="open")),
        as_of=None, budget=lead.RunBudget(), origin_session="isolated-session",
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.unverified_count == 0
    assert "USD 42 = E" in view.report_markdown
    assert len(view.subtasks) == 2
    assert sum(entry.source == "delegate_reply" for entry in view.evidence) == 2
    assert len(view.evidence) == 5
    assert view.usage["total_tokens"] == 140
    assert view.usage["requests"] == 7
    calibration, = [
        event.data for event in sandbox.read_events(run_id) if event.type == "desk.budget.input_calibration"
    ]
    assert calibration["calibrated"] is False and calibration["calibration_id"] is None
    assert calibration["input_overhead"] == 1_024
    assert view.missing_steps == ()
    assert all("independent child finding" not in prompt for prompt in child_prompts)
    assert all(sum(f"Assignment: {name}" in prompt for name in ("up", "down")) == 1 for prompt in child_prompts)
    assert [(session_id, event) for session_id, event, _ in session_events] == [
        ("isolated-session", "desk.started"), ("isolated-session", "desk.finished"),
    ]


@pytest.mark.parametrize("via_session", [False, True])
def test_start_returns_before_model_and_cross_store_cancel_wins(sandbox, monkeypatch, via_session):
    started = Event()
    release = Event()

    def script(messages, tools):
        started.set()
        assert release.wait(4)
        return _answer("Late report must be hidden.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget(), origin_session="owner")
    try:
        assert started.wait(4)
        assert lead.read_desk_run(run_id).status == "running"
        if via_session:
            from src.run_store.runtime import cancel_runs_for_session

            assert cancel_runs_for_session("owner") == 1
            assert cancel_runs_for_session("owner") == 0
        else:
            assert SwarmStore(sandbox.base_dir).request_cancel(run_id)
    finally:
        release.set()
    view = _await_finish(sandbox, run_id)
    assert view.status == "failed"
    assert view.report_markdown is None
    assert view.error == "Desk run cancelled"
    assert view.usage["total_tokens"] == 20
    assert not lead.cancel_desk_run(run_id)


@pytest.mark.parametrize("future", [False, True])
def test_frozen_replay_uses_cutoff_and_never_calls_the_live_binding(sandbox, monkeypatch, future):
    live_calls = []
    monkeypatch.setattr(_Observation, "execute", lambda *args, **kwargs: live_calls.append(kwargs))

    def replay(arguments):
        when = "2026-10-07T20:00:00+00:00" if future else _AS_OF
        return json.dumps({"status": "ok", "available_at": when, "close": 42, "currency": "USD"})

    def script(messages, tools):
        if result := _tool_message(messages):
            if future:
                assert json.loads(result)["status"] == "error"
                return _answer("A point-in-time observation is unavailable.")
            assert result.startswith("[E1]\n")
            return _answer("Source close was USD 42 {E1:close}.")
        assert {tool["function"]["name"] for tool in tools} <= {
            "delegate", "get_stock_news", "read_file", "read_evidence",
            # Reads only captured evidence, so it never reaches the live binding.
            "backtest_declarative",
        }
        return _call("get_stock_news")

    _provider(monkeypatch, script)
    frozen = lead.FrozenReplay(_at(_AS_OF), {"get_stock_news": replay})
    playbook = _playbook(_step("fixture", required=False))
    with pytest.raises(ValueError, match="match the frozen"):
        lead.start_desk_run(playbook, as_of="2026-10-05T20:00:00+00:00", budget=lead.RunBudget(), frozen=frozen)
    run_id = lead.start_desk_run(playbook, as_of=_AS_OF, budget=lead.RunBudget(), frozen=frozen)
    view = _await_finish(sandbox, run_id)
    # Only the lead queried the replay. A verified observation does not imply delegation.
    assert view.status == "partial" and not view.subtasks
    assert view.unverified_count == 0
    assert len(view.evidence) == (0 if future else 1)
    assert live_calls == []


def test_desk_seats_inherit_user_identity_but_cannot_seed_symbols_from_assignments(sandbox, monkeypatch):
    build = lead._build_desk_registry

    def registry(names, *, policy):
        tools = build(names, policy=policy)
        tools.register(MarketDataTool(roots=policy.file_roots))
        return tools

    monkeypatch.setattr(lead, "_build_desk_registry", registry)
    replayed = []

    def replay(arguments):
        symbol, = arguments["codes"]
        replayed.append(symbol)
        return json.dumps({
            symbol: [{"trade_date": "2026-10-06", "available_at": _AS_OF, "close": 42}],
            "_provenance": {symbol: {"source": "sina"}},
        })

    document = load_definition_document("builtin/investment_committee")
    inputs = {"target": "AAPL.US", "market": "US equities"}
    assert compile_playbook(document, inputs, "en").identity_request == ""
    book = compile_playbook(document, inputs, "en", user_request="")
    bull, bear = book.steps[:2]
    book = replace(book, goal=f"{book.goal}\n\nCompare with MSFT.US.", steps=(bull, bear))

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=[bull.step_id, bear.step_id], blind=True)
            return _answer("Both researchers answered.")
        request = json.loads(next(message["content"] for message in messages if message["role"] == "user"))
        symbol = "AAPL.US" if request["assignment"] == bull.instruction else "MSFT.US"
        assert "MSFT.US" in request["objective"]
        if result is None:
            return _call("get_market_data", codes=[symbol], start_date="2026-10-06", end_date="2026-10-06")
        if symbol == "AAPL.US":
            assert json.loads(result.split("\n", 1)[-1])[symbol][0]["close"] == 42
        else:
            refusal = json.loads(result)
            assert refusal["error_code"] == "identity_mismatch"
        return _answer("Market request checked.")

    _provider(monkeypatch, script)
    frozen = lead.FrozenReplay(_at(_AS_OF), {"get_market_data": replay}, frozenset({("sina", "1D")}))
    run_id = lead.start_desk_run(book, as_of=_AS_OF, budget=lead.RunBudget(), frozen=frozen)
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.missing_steps == ()
    assert replayed == ["AAPL.US"]


@pytest.mark.parametrize("tool_type", [desk_tool.RunDeskTool])
def test_chat_desk_inherits_same_batch_identity(sandbox, monkeypatch, tmp_path, tool_type):
    class Resolver(BaseTool):
        name = "search_symbol"
        is_readonly = True

        def execute(self, **kwargs):
            return json.dumps({"ok": True, "data": {"query": kwargs["query"], "candidates": [
                {"symbol": "AAPL.US", "source": "fixture"},
            ]}})

    fetched = []

    class Bars(MarketDataTool):
        def execute(self, **kwargs):
            symbol, = kwargs["codes"]
            fetched.append(symbol)
            return json.dumps({symbol: [{"trade_date": "2026-10-06", "close": 42}]})

    build = lead._build_desk_registry

    def build_registry(names, *, policy):
        registry = build(names, policy=policy)
        registry.register(Bars(roots=policy.file_roots))
        return registry

    monkeypatch.setattr(lead, "_build_desk_registry", build_registry)
    monkeypatch.setattr("src.agent.runtime.SESSIONS_DIR", tmp_path / "sessions")

    openings = []

    def compile_opening(*args, **kwargs):
        book = compile_playbook(*args, **kwargs)
        openings.extend(book.steps[:2])
        return replace(book, steps=tuple(openings))

    monkeypatch.setattr(playbook, "compile_playbook", compile_opening)
    checked = {}

    def child_script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=[step.step_id for step in openings], blind=True)
            return _answer("Both researchers answered.")
        request = json.loads(next(item["content"] for item in messages if item["role"] == "user"))
        assert "MSFT.US" in request["objective"]
        seat = request["assignment"]
        symbol = "AAPL.US" if seat == openings[0].instruction else "MSFT.US"
        if result is None:
            return _call("get_market_data", codes=[symbol], start_date="2026-10-06", end_date="2026-10-06")
        checked[symbol] = json.loads(result.split("\n", 1)[-1])
        return _answer("Market request checked.")

    _provider(monkeypatch, child_script)
    receipt = {}

    def host_chat(messages, **kwargs):
        result = _tool_message(messages)
        if result is not None:
            receipt.update(json.loads(result))
            return _answer("Desk started.")
        return LLMResponse(tool_calls=[
            ToolCallRequest("resolve-apple", "search_symbol", {"query": "Apple"}),
            ToolCallRequest("start-desk", tool_type.name, {
                "prompt": "Compare Apple with MSFT.US", "preset_name": "investment_committee",
                "variables": {"target": "MSFT.US", "market": "US equities"},
            }),
        ], usage_metadata=_USAGE)

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(Resolver())
    registry.register(tool_type())
    host = AgentRuntime(registry=registry, llm=SimpleNamespace(stream_chat=host_chat), system_prompt="Chat host")
    launch = desk_tool.start_desk_from_request
    received = []

    def capture_launch(*args, identity_snapshot, **kwargs):
        thread = ThreadLog(tmp_path / "sessions" / "chat-desk" / "thread.jsonl")
        persisted = [item.data["identity"] for item in thread.read() if item.type == "state" and "identity" in item.data]
        assert persisted and persisted[-1]["records"] == []
        state = host.tool_env.identity.export_state()
        assert identity_snapshot == state
        received.append(state)
        identity_snapshot["records"][0]["candidates"][0]["source"] = "changed by tool"
        assert host.tool_env.identity.export_state() == state
        identity_snapshot["records"][0]["candidates"][0]["source"] = "fixture"
        return launch(*args, identity_snapshot=identity_snapshot, **kwargs)

    monkeypatch.setattr(desk_tool, "start_desk_from_request", capture_launch)
    result = host.run("Research Apple", session_id="chat-desk")
    assert result["status"] == "success", result
    assert receipt["status"] == "pending", receipt
    run_id = receipt["run_id"]
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.origin_session == "chat-desk"
    assert fetched == ["AAPL.US"]
    assert checked["AAPL.US"]["AAPL.US"][0]["close"] == 42
    assert checked["MSFT.US"]["error_code"] == "identity_mismatch"
    frozen_input = json.loads((sandbox.run_dir(run_id) / "lead.json").read_text())
    assert [frozen_input["identity_snapshot"]] == received
    assert host.tool_env.identity.export_state() == received[0]


def test_identity_input_merge_keeps_host_records_and_emits_single_conflict(sandbox, monkeypatch, tmp_path):
    host = IdentityLedger(run_dir=tmp_path, user_message="Research AAPL.US")
    host.ingest_tool_result(
        tool_name="search_symbol", arguments={"query": "MSFT.US"}, call_id="resolve-msft", success=True,
        result=json.dumps({"ok": True, "data": {"candidates": [{"symbol": "MSFT.NE"}]}}),
    )
    host_snapshot = host.export_state()
    assert host_snapshot["records"][1]["status"] == "conflicting"
    _provider(monkeypatch, lambda *_: _answer("Research complete."))
    book = replace(_playbook(), identity_request="Compare AAPL.US and MSFT.US with NVDA.US")
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget(), identity_snapshot=host_snapshot)
    directory = sandbox.run_dir(run_id)
    assert _await_finish(sandbox, run_id).status == "complete"
    frozen_input = json.loads((directory / "lead.json").read_text())["identity_snapshot"]
    assert frozen_input["records"][:2] == host_snapshot["records"]
    assert [record["key"] for record in frozen_input["records"]] == ["explicit:AAPL.US", "msft.us", "explicit:NVDA.US"]
    conflicts = [event.data for event in sandbox.read_events(run_id) if event.type == "desk.identity.conflict"]
    assert conflicts == [{
        "run_id": run_id, "keys": ["explicit:AAPL.US", "explicit:MSFT.US"], "selected_source": "host_snapshot",
    }]


@pytest.mark.parametrize("report", ["No verified basis.", "The close was USD 42."])
def test_missing_required_step_is_partial_even_if_report_says_complete(sandbox, monkeypatch, report):
    _provider(monkeypatch, lambda *_: _answer(f"## Complete\n\n{report}"))
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial"
    assert view.missing_steps == ("review",)
    assert view.report_markdown.endswith("- review")
    assert view.unverified_count == int("42" in report)


def _reply_usage(reply, total):
    reply.usage_metadata = {"input_tokens": total - 1, "output_tokens": 1, "total_tokens": total}
    return reply


def test_delegation_budget_exhaustion_returns_partial_child_after_one_text_only_attempt(sandbox, monkeypatch):
    child_calls = []

    def script(messages, tools):
        value = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if value is None:
                return _call("delegate", steps=["review"], step_budgets={"review": {"tokens": 100}})
            _, payload = value.split("\n", 1)
            batch = json.loads(payload)
            result = batch["results"][0]
            assert result["status"] == "partial"
            assert next(item["summary"] for item in batch["evidence_catalog"]
                        if item["id"] == result["answer_id"]) == "Partial review."
            assert "soft budget exhausted" in result["reason"]
            return _answer("The review has gaps.")
        child_calls.append(tools)
        if len(child_calls) == 1:
            assert tools
            assert "Wrap up outstanding work" not in messages[-1]["content"]
            return _reply_usage(_call("get_stock_news"), 80)
        if len(child_calls) == 2:
            assert tools
            assert "Wrap up outstanding work" in messages[-1]["content"]
            return _call("read_file", path="thread.jsonl")
        assert len(child_calls) == 3 and not tools
        assert "Write your final answer" in messages[-1]["content"]
        return _answer("Partial review.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert view.subtasks[0]["status"] == "partial"
    assert len(child_calls) == 3
    assert view.usage["total_tokens"] == 160
    assert view.usage["stop_reason"] is None
    news = [entry for entry in view.evidence if entry.source == "get_stock_news"]
    assert len(news) == 1
    assert not any(entry.source == "read_file" for entry in view.evidence)


def _admit(account, owner="lead", *, input_tokens=1, output_tokens=100_000, report=False, request_bytes=None):
    offer = dict(owner=owner, input_tokens=input_tokens, report=report)
    maximum = account._quote_output(**offer, output_tokens=output_tokens)
    return account.begin_request(
        **offer, output_tokens=maximum, request_bytes=request_bytes or input_tokens, calibration=_InputCalibration(0),
    )


def test_run_guard_charges_each_receipt_once_and_stops_at_the_ceiling():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=5_000))
    account = RunAccounting(lead.RunBudget(profile, actual_token_limit=10_000), ceiling=20_000)
    regular = _admit(account)
    assert regular.output_tokens == 4_999
    assert not _admit(account)
    actual = {"input_tokens": 1, "output_tokens": 4_999, "total_tokens": 5_000}
    assert account.settle(regular, actual)["charged_tokens"] == 5_000
    assert account.settle(regular, actual) == {}
    assert account.phase() == "report"
    assert not _admit(account)
    report = _admit(account, report=True)
    assert report.output_tokens == 4_999
    assert account.settle(report, None) == {"token_source": "unavailable", "charged_tokens": 5_000}
    assert account.usage()["unavailable_requests"] == 1
    assert account.usage()["unknown_tokens"] == 5_000
    assert account.usage()["total_tokens"] == 5_000
    assert account.phase() == "stopped"
    assert not _admit(account, report=True)
    assert account.spent() == (10_000, 2)


def test_unknown_receipt_uses_only_its_reservation_and_research_continues():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=100))
    account = RunAccounting(lead.RunBudget(profile), ceiling=500)
    first = _admit(account, input_tokens=30, output_tokens=20)
    charge = account.settle(first, None)
    assert charge == {"token_source": "unavailable", "charged_tokens": 50}
    assert account.settle(first, None) == {}
    assert account.phase() == "research"
    assert account.spent() == (50, 1)
    assert account.usage()["total_tokens"] == 0
    assert account.usage()["request_ledger"][first.request_id]["status"] == "unknown"
    next_request = _admit(account, input_tokens=100, output_tokens=400)
    assert next_request.output_tokens == 250
    assert account.settle(next_request, None, no_response=True)["charged_tokens"] == 0
    assert account.reason is None



def test_missing_research_receipt_still_delivers_a_report(sandbox, monkeypatch):
    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            return _call("delegate", steps=["review"]) if result is None else _answer("The review finished.")
        if result is None:
            return replace(_call("get_stock_news"), usage_metadata=None)
        return _answer("Observation received.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete"
    assert view.report_markdown.startswith("The review finished.")
    assert view.usage["unavailable_requests"] == 1
    assert view.usage["charged_tokens"] == view.usage["total_tokens"] + view.usage["unknown_tokens"]
    assert view.usage["stop_reason"] is None

def test_child_reservations_admit_batch_atomically_and_hold_inflight_capacity():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=50))
    account = RunAccounting(lead.RunBudget(profile), ceiling=250, lead_tokens=25)

    def reserve(*owners, remaining=2, minimum=80):
        return account.reserve_steps(owners, remaining=remaining, factor=1, minimum=minimum)

    assert not reserve("a", "b", "c")
    assert reserve("a", "b") == {"a": 87, "b": 87}
    assert not reserve("c")
    first = _admit(account, "a")
    second = _admit(account, "b")
    assert first.output_tokens == second.output_tokens == 86
    assert not _admit(account, "b")
    assert not reserve("c", remaining=1, minimum=2)
    account.settle(first, {"input_tokens": 1, "output_tokens": 69, "total_tokens": 70})
    assert not reserve("c", remaining=1, minimum=2)
    third = _admit(account, "a")
    assert third.output_tokens == 16
    account.settle(second, {"input_tokens": 1, "output_tokens": 24, "total_tokens": 25})
    account.settle(third, {"input_tokens": 1, "output_tokens": 16, "total_tokens": 17})
    assert not _admit(account, "a")
    account.release_batch(("a", "b"))
    assert account.spent() == (112, 3)
    assert reserve("c", remaining=1, minimum=1) == {"c": 63}
    fourth = _admit(account, "c")
    account.release_batch(("c",))
    assert not reserve("d", remaining=1, minimum=1)
    account.settle(fourth, {"input_tokens": 1, "output_tokens": 9, "total_tokens": 10})
    assert not _admit(account, "c")
    assert reserve("d", remaining=1, minimum=1) == {"d": 53}
    report = _admit(account, report=True)
    account.settle(report, None, no_response=True)
    account.close()


def test_large_group_read_preserves_both_sides_and_whole_observations(tmp_path):
    from src.config.limits import TOOL_RESULT_LIMIT
    from src.desk.evidence_capture import EvidenceCapture, _ReadEvidenceTool
    from src.product.result_artifacts import deliver_tool_result

    grants = {"lead": True}
    capture = EvidenceCapture(lead._ledger(tmp_path, None, grants), grants)
    facts = {"close": 42, "currency": "USD"}
    data = capture.capture("lead", "get_market_data", {}, json.dumps(facts), observation=True, available_at=None)
    notes = {}
    for name, text in (("bull", 'up "报价"\n' * 1700), ("bear", "down\t\\ " * 1500), ("risk", "gap")):
        key = capture.capture(name, "delegate_reply", {"symbol": name}, text, observation=False, available_at=None)
        notes[key] = text
    read = _ReadEvidenceTool("lead", capture, lambda: False)
    ids = [*notes, data]
    raw = read.execute(ids=ids)
    page = json.loads(raw)
    assert json.loads(deliver_tool_result(raw, tmp_path, None, tool_name="read_evidence")) == page
    assert page["status"] == "ok"
    assert len(raw) <= TOOL_RESULT_LIMIT
    assert page["evidence"][data] == facts
    bull, bear, risk = notes
    assert set(page["next_offsets"]) == {bull, bear}
    assert page["next_offsets"][bull] == page["next_offsets"][bear] > 0
    fields = capture.request_presentation("lead", [{"role": "tool", "content": raw}])
    assert fields == {bull: {("value", 0)}, bear: {("value", 0)}, risk: {()}, data: {()}}
    for key, original in notes.items():
        text = page["evidence"][key]
        offset = page["next_offsets"].get(key)
        while offset is not None:
            assert offset == len(text)
            raw = read.execute(ids=[key], offset=offset)
            assert len(raw) <= TOOL_RESULT_LIMIT
            part = json.loads(raw)
            assert json.loads(deliver_tool_result(raw, tmp_path, None, tool_name="read_evidence")) == part
            text += part["evidence"][key]
            offset = part["next_offset"]
        assert text == original

    capture.share("bull", tmp_path / "bull", {})
    denied = _ReadEvidenceTool("bull", capture, lambda: False)
    assert json.loads(denied.execute(ids=ids))["status"] == "error"
    huge = capture.capture("lead", "get_market_data", {}, json.dumps({"rows": ["x" * TOOL_RESULT_LIMIT]}),
                           observation=True, available_at=None)
    assert json.loads(read.execute(ids=[bull, huge]))["status"] == "error"
    assert json.loads(read.execute(ids=ids, offset=1))["status"] == "error"


def _run_batches(monkeypatch, store, book, batches):
    feedback = []
    inputs = []
    requests = iter(batches)

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if result := _tool_message(messages):
                feedback.append(json.loads(result.splitlines()[-1]))
            batch = next(requests, None)
            if batch:
                return _call("delegate", steps=batch)
            return _answer("Decision with disclosed limitations.")
        body = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        inputs.append((body["assignment"], {row["subject"] for row in body.get("earlier_steps", [])}))
        return _answer(body["assignment"] + " findings")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget())
    return _await_finish(store, run_id), feedback, inputs


def test_reversed_decision_never_runs_without_its_review(sandbox, monkeypatch):
    book = _playbook(_step("analysis"), _step("review", after=("analysis",)), _step("chair", after=("review",)))
    view, feedback, inputs = _run_batches(monkeypatch, sandbox, book, [["chair"], ["review"], ["analysis"]])
    assert view.status == "partial" and set(view.missing_steps) == {"review", "chair"}
    assert "review" in feedback[0]["error"] and "analysis" in feedback[1]["error"]
    assert inputs == [("Assignment: analysis", set())]


@pytest.mark.parametrize("together", [True, False])
def test_optional_inputs_can_precede_synthesis_without_funding_unrelated_work(sandbox, monkeypatch, together):
    book = _playbook(_step("sector", required=False), _step("noise", required=False),
                     _step("stock", after=("sector",)))
    plan = [["noise"]] + ([["stock", "sector"]] if together else [["sector"], ["stock"]])
    view, feedback, inputs = _run_batches(monkeypatch, sandbox, book, plan)
    assert "Complete the required steps" in feedback[0]["error"]
    assert inputs == [("Assignment: sector", set()), ("Assignment: stock", {"sector"})]
    assert view.status == "complete" and not view.missing_steps


@pytest.mark.parametrize("refresh", [True, False])
def test_revision_invalidates_only_dependent_conclusions_across_batches(sandbox, monkeypatch, refresh):
    from src.tools.desk_runs_tool import desk_run_payload

    book = _playbook(_step("analyst"), _step("other"), _step("review", after=("analyst",)),
                     _step("chair", after=("review",)))
    # The second analysis and the refreshed reviews deliberately repeat the
    # same tool arguments. The prerequisite versions differ between calls.
    batches = [["other"], ["analyst"], ["review"], ["chair"], ["analyst"], ["chair"]]
    if refresh:
        batches.extend([["review"], ["chair"]])
    view, feedback, inputs = _run_batches(monkeypatch, sandbox, book, batches)
    assert set(feedback[4]["repeat_after_input_change"]) == {"review", "chair"}
    assert "review" in feedback[5]["error"]
    assert sum(name == "Assignment: chair" for name, _ in inputs) == 1 + refresh
    assert sum(name == "Assignment: other" for name, _ in inputs) == 1
    assert view.status == ("complete" if refresh else "partial")
    assert set(view.missing_steps) == (set() if refresh else {"review", "chair"})
    expected = 4 if refresh else 2
    assert desk_run_payload(view, sandbox)["required_progress"] == {"completed": expected, "total": 4}
    latest = {row["step_id"]: row for row in view.subtasks}
    assert (latest["review"]["input_attempts"]["analyst"] == latest["analyst"]["attempt_id"]) is refresh


def test_new_optional_observation_cannot_bypass_an_intermediate_review(sandbox, monkeypatch):
    book = _playbook(_step("extra", required=False), _step("review", after=("extra",)),
                     _step("chair", after=("review",)))
    view, feedback, _ = _run_batches(monkeypatch, sandbox, book,
                                     [["review"], ["extra", "chair"], ["extra", "chair", "review"]])
    assert "review" in feedback[1]["error"]
    assert view.status == "complete" and not view.missing_steps


@pytest.mark.parametrize("delegate", [True, False])
def test_all_optional_team_needs_one_completed_specialist(sandbox, monkeypatch, delegate):
    from src.tools.desk_runs_tool import desk_run_payload

    book = _playbook(_step("first", required=False), _step("second", required=False))
    view, _, _ = _run_batches(monkeypatch, sandbox, book, [["second"]] if delegate else [])
    assert view.status == ("complete" if delegate else "partial")
    assert desk_run_payload(view, sandbox)["required_progress"] == {"completed": int(delegate), "total": 1}


def test_same_batch_retries_finish_before_review_and_chair(sandbox, monkeypatch):
    # Reproduce a committee turn that reassigns both rebuttals with their reviewer.
    barrier = Barrier(2)
    counts = {"bull": 0, "bear": 0}
    received = {}
    batches = [["bull", "bear"], ["chair", "review", "bear", "bull"]]
    returned = []

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            prior = _tool_message(messages)
            if prior:
                batch = json.loads(prior.splitlines()[-1])
                returned.append([row["step_id"] for row in batch["results"]])
            if len(returned) < len(batches):
                return _call("delegate", steps=batches[len(returned)])
            return _answer("The decision accounts for the reviewed findings.")
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        step = payload["assignment"].split(": ")[-1]
        if step in counts:
            counts[step] += 1
            if counts[step] == 2:
                barrier.wait(timeout=3)
            return _answer(f"{step} version {counts[step]}")
        received[step] = {row["subject"]: row["summary"] for row in payload.get("earlier_steps", [])}
        return _answer(f"{step} conclusion")

    _provider(monkeypatch, script)
    book = _playbook(_step("bull"), _step("bear"), _step("review", after=("bull", "bear")),
                     _step("chair", after=("review",)))
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view.error
    assert returned == batches
    assert received == {"review": {"bear": "bear version 2", "bull": "bull version 2"},
                        "chair": {"review": "review conclusion"}}
    assert view.usage["requests"] == 9


@pytest.mark.parametrize("retry_note", ["unfinished view", ""])
def test_review_identifies_incomplete_retry_without_reusing_old_answer(sandbox, monkeypatch, retry_note):
    reviewers = []
    called = 0

    def script(messages, tools):
        nonlocal called
        if messages[0]["content"].startswith("You are the lead"):
            count = sum(m["role"] == "tool" for m in messages)
            if count < 2:
                return _call("delegate", steps=["opinion"] if not count else ["opinion", "review"])
            return _answer("Review recorded the incomplete research.")
        data = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        if data["assignment"] == "Assignment: review":
            reviewers.append(data)
            return _answer("Evidence insufficient.")
        called += 1
        if called == 1:
            return _answer("Superseded conclusion.")
        return LLMResponse(content=retry_note, finish_reason="length", usage_metadata=_USAGE)

    _provider(monkeypatch, script)
    book = _playbook(_step("opinion"), _step("review", after=("opinion",)))
    view = _await_finish(sandbox, lead.start_desk_run(book, as_of=None, budget=lead.RunBudget()))
    assert view.status == "partial" and view.missing_steps == ("opinion",)
    review, = reviewers
    assert "Superseded conclusion." not in str(review)
    if retry_note:
        note, = review["earlier_steps"]
        assert note["status"] == "partial" and note["summary"] == retry_note
    else:
        assert review["earlier_step_gaps"] == {"opinion": "failed"}
        assert "earlier_steps" not in review


def test_blind_openings_reach_reviewer_and_lead_even_without_an_extra_read(sandbox, monkeypatch):
    notes = {side: f"{side} finding " + "x" * 360 + f"dispute from {side}" + "z" * 7000 for side in ("up", "down")}
    seen = {}

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            result = _tool_message(messages)
            if not result:
                return _call("delegate", steps=["up", "down"], blind=True)
            batch = json.loads(result.splitlines()[-1])
            if len(batch["results"]) == 2:
                seen["lead"] = batch["evidence_catalog"]
                return _call("delegate", steps=["review"])
            return _answer("The review weighed the competing findings.")
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        step = payload["assignment"].split(": ")[-1]
        if step in notes:
            assert "earlier_steps" not in payload and not payload["shared_evidence"]
            return _answer(notes[step])
        seen["review"] = payload["earlier_steps"]
        return _answer("Both findings considered.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(_step("up", blind="open"), _step("down", blind="open"), _step("review", after=("up", "down"))),
        as_of=None, budget=lead.RunBudget(),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view.error
    assert set(seen) == {"lead", "review"}
    for catalog in seen.values():
        assert {row["subject"] for row in catalog} == set(notes)
        for row in catalog:
            name = row["subject"]
            assert f"dispute from {name}" in row["summary"]
            assert row["summary"] == notes[name][:row["next_offset"]]
    assert all(row["status"] == "complete" for row in seen["review"])


def test_read_evidence_shares_only_granted_references_and_records_delivered_fields(tmp_path):
    from src.desk.evidence_capture import EvidenceCapture, _ReadEvidenceTool, evidence_catalog

    grants = {"lead": True}
    capture = EvidenceCapture(lead._ledger(tmp_path, None, grants), grants)
    body = json.dumps({"close": 42, "series": [11, 22], "text": "never in catalog " * 800})
    public = capture.capture("lead", "get_market_data", {"codes": ["NVDA.US"]}, body,
                             observation=True, available_at=None)
    sealed = capture.capture("peer", "delegate_reply", {"symbol": "opener"}, "sealed " * 2_000,
                             observation=False, available_at=None)
    catalog = evidence_catalog({public: capture.records()[public]})
    assert set(catalog[0]) == {"id", "tool", "subject", "time", "summary"}
    assert catalog[0]["subject"] == "NVDA.US"
    assert len(catalog[0]["summary"]) <= 160
    assert "\n" not in catalog[0]["summary"] and "never in catalog" not in str(catalog)
    capture.share("child", tmp_path / "child", {public: catalog[0]})
    read = _ReadEvidenceTool("child", capture, lambda: False)
    assert json.loads(read.execute(ids=[public, sealed]))["status"] == "error"
    assert json.loads(read.execute(ids=[public]))["status"] == "error"
    result = read.execute(ids=[public], fields=["series[1]", "missing"])
    assert json.loads(result)["evidence"] == {public: {"series[1]": 22}}
    assert not capture.presentations
    assert capture.request_presentation("child", [{"role": "tool", "content": '{"_result_file":"ref"}'}]) == {}
    snapshot = capture.request_presentation("child", [{"role": "tool", "content": result}])
    assert not capture.presentations
    capture.record_presentation("child", snapshot)
    assert capture.presentations["child"] == {public: {("series", 1)}}

    pointer = read.execute(ids=[public], fields=["/series/1"])
    assert json.loads(pointer)["evidence"] == {public: {"/series/1": 22}}
    assert capture.request_presentation("child", [{"role": "tool", "content": pointer}]) == snapshot
    assert json.loads(read.execute(ids=[public], fields=["/series/01"]))["status"] == "error"

    lead_read = _ReadEvidenceTool("lead", capture, lambda: False)
    page = json.loads(lead_read.execute(ids=[sealed]))
    assert page["next_offset"] > 0
    tail = json.loads(lead_read.execute(ids=[sealed], offset=page["next_offset"]))
    assert tail["next_offset"] is None
    assert page["evidence"][sealed] + tail["evidence"][sealed] == "sealed " * 2_000


def _evidence_reader(tmp_path, body: dict):
    from src.desk.evidence_capture import EvidenceCapture, _ReadEvidenceTool

    grants = {"lead": True}
    capture = EvidenceCapture(lead._ledger(tmp_path, None, grants), grants)
    key = capture.capture("lead", "get_market_data", {"codes": ["0700.HK"]}, json.dumps(body),
                          observation=True, available_at=None)
    return key, capture, _ReadEvidenceTool("lead", capture, lambda: False)


def test_read_evidence_missing_field_lists_available_paths(tmp_path):
    key, capture, read = _evidence_reader(tmp_path, {"data": [{"close": 1.5, "volume": 10}]})

    result = json.loads(read.execute(ids=[key], fields=["close"]))

    assert result["status"] == "error"
    assert "data[0].close" in result["error"] and "data[0].volume" in result["error"]
    assert not capture.presentations


def test_read_evidence_partial_hit_names_the_missing_fields(tmp_path):
    key, _, read = _evidence_reader(tmp_path, {"close": 1.5, "volume": 10})

    result = json.loads(read.execute(ids=[key], fields=["close", "missing"]))

    assert result["status"] == "ok"
    assert result["evidence"] == {key: {"close": 1.5}}
    assert result["missing"] == {key: ["missing"]}
    assert "volume" in result["available_paths"][key]


def test_read_evidence_one_id_missing_keeps_the_others(tmp_path):
    first, capture, read = _evidence_reader(tmp_path, {"close": 1.5})
    second = capture.capture("lead", "get_market_data", {"codes": ["0005.HK"]}, json.dumps({"price": 60}),
                             observation=True, available_at=None)

    result = json.loads(read.execute(ids=[first, second], fields=["close"]))

    assert result["status"] == "ok"
    assert result["evidence"] == {first: {"close": 1.5}, second: {}}
    assert result["missing"] == {second: ["close"]}
    assert result["available_paths"] == {second: "price"}


def test_read_evidence_all_ids_missing_is_an_error_with_paths(tmp_path):
    first, capture, read = _evidence_reader(tmp_path, {"close": 1.5})
    second = capture.capture("lead", "get_market_data", {"codes": ["0005.HK"]}, json.dumps({"price": 60}),
                             observation=True, available_at=None)

    result = json.loads(read.execute(ids=[first, second], fields=["volume"]))

    assert result["status"] == "error"
    assert f"{first}: close" in result["error"] and f"{second}: price" in result["error"]


def test_read_evidence_too_large_single_record_lists_available_paths(tmp_path):
    key, _, read = _evidence_reader(tmp_path, {"close": 1.5, "notes": "long text " * 3_000})

    result = json.loads(read.execute(ids=[key]))

    assert result["status"] == "error"
    assert "too large" in result["error"]
    assert "close" in result["error"] and "notes" in result["error"]


@pytest.mark.parametrize("run_tokens", [1_000, 50_000])
def test_long_input_is_submitted_only_when_the_estimate_fits(sandbox, monkeypatch, run_tokens):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=run_tokens, seconds=160),
        report_reserve=Allocation(tokens=100, seconds=30),
    )
    requests = []

    def script(messages, tools):
        requests.append(tools)
        assert len(requests) == 1 and tools
        assert "long topic" in messages[-1]["content"]
        assert len(messages[-1]["content"]) > 10_000
        return _answer("## Findings\n\nFinished within budget.")

    _provider(monkeypatch, script)
    playbook = replace(_playbook(), goal="long topic " * 1_000)
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    if run_tokens == 1_000:
        assert view.status == "failed", view
        assert not requests and view.usage["requests"] == 0
        assert "input or slot does not fit" in view.error
    else:
        assert view.status == "complete", view
        assert view.usage["stop_reason"] is None
        assert view.usage["total_tokens"] == 20


@pytest.mark.parametrize("defined,cap", [(20_000, 50_000), (50_000, 20_000)])
def test_bad_provider_receipt_stops_new_model_and_tool_calls(sandbox, monkeypatch, defined, cap):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=defined, seconds=160),
        report_reserve=Allocation(tokens=3_000, seconds=30),
    )
    requests = []

    def script(messages, tools):
        requests.append(tools)
        assert len(requests) == 1 and tools
        return _reply_usage(_call("delegate", steps=["review"]), 20_001)

    _provider(monkeypatch, script)
    _limit_scripted_output(monkeypatch, 512)
    run_id = lead.start_desk_run(
        _playbook(_step("review")), as_of=None, budget=lead.RunBudget(profile, actual_token_limit=cap),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "failed", view
    assert len(requests) == 1
    assert not view.subtasks
    assert view.usage["total_tokens"] == 20_001
    assert view.usage["actual_token_limit"] == 20_000
    assert view.usage["stop_reason"] == "Desk run reached the actual token limit"


@pytest.mark.parametrize("requests", [1, 2])
def test_whole_run_request_limit_preserves_a_single_report_slot(sandbox, monkeypatch, requests):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=160_000, requests=requests, seconds=160),
        report_reserve=Allocation(tokens=20_000, requests=1, seconds=30),
    )
    schemas = []

    def script(messages, tools):
        schemas.append(tools)
        if tools:
            assert requests == 2 and len(schemas) == 1
            return _call("delegate", steps=["review"])
        assert "Write the final Markdown report" in messages[-1]["content"]
        assert "Use plain prose with no tool calls" in messages[0]["content"]
        assert "Start by assigning" not in messages[0]["content"]
        assert any(message["content"] == "Research an observation." for message in messages[1:])
        return _answer("## Evidence gaps\n\nThe required review could not run.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert "required review could not run" in view.report_markdown
    assert view.usage["total_tokens"] == requests * 20
    assert view.usage["requests"] == requests
    assert schemas[-1] == []
    assert view.missing_steps == ("review",)
    assert not view.subtasks


def test_lead_input_not_fitting_research_switches_to_report_without_submitting_research(sandbox, monkeypatch):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=11_000, seconds=160),
        report_reserve=Allocation(tokens=10_000, seconds=30),
    )

    def script(messages, tools):
        assert not tools
        assert "long topic" in messages[-2]["content"]
        assert "Write the final Markdown report" in messages[-1]["content"]
        return _answer("## Findings\n\nThe desk could prepare a report.")

    options = []
    _provider(monkeypatch, script, options=options)
    _limit_scripted_output(monkeypatch, 1_024)
    playbook = replace(_playbook(), goal="long topic " * 400)
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert view.usage["requests"] == 1
    assert next(iter(view.usage["request_ledger"].values()))["phase"] == "report"
    assert view.error == "Research budget reached; delivered with the protected report reserve"
    assert [request.langchain_reasoning_effort for request in options] == ["low"]


@pytest.mark.parametrize("ceiling", [1_000_000, 90_000], ids=["complete", "protected_report"])
def test_committee_budget_funds_required_steps_before_optional_work(sandbox, monkeypatch, ceiling):
    playbook = compile_playbook(
        load_definition_document("builtin/investment_committee"),
        {"target": "NVDA.US", "market": "US equities"}, "zh-CN",
    )
    required = tuple(step.step_id for step in playbook.steps if step.required)
    assert len(required) == 6
    playbook = replace(playbook, steps=(*playbook.steps, _step("optional", required=False)))
    batches = (required[:2], required[2:4], required[4:5], required[5:])
    lead_calls = 0

    def script(messages, tools):
        nonlocal lead_calls
        if not messages[0]["content"].startswith("You are the lead"):
            if _tool_message(messages) is None:
                assert tools
                return _reply_usage(_call("get_stock_news"), 5_000)
            return _reply_usage(_answer("The role considered the available evidence."), 6_000)
        lead_calls += 1
        if lead_calls == 1:
            return _reply_usage(_call("delegate", steps=["optional"]), 4_000)
        if lead_calls == 2:
            assert "Complete the required steps" in _tool_message(messages)
        if 2 <= lead_calls <= 5 and tools:
            return _reply_usage(_call("delegate", steps=list(batches[lead_calls - 2]), blind=lead_calls == 2), 4_000)
        if ceiling == 90_000:
            assert not tools
            assert "protected report reserve" in _tool_message(messages)
            return LLMResponse(content="## Findings\n\nThe committee could not convene.", usage_metadata={
                "input_tokens": 3_000, "output_tokens": 9_000, "total_tokens": 12_000,
            })
        assert lead_calls == 6
        return _reply_usage(_answer("## Findings\n\nThe committee considered the evidence."), 12_000)

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget(actual_token_limit=ceiling))
    view = _await_finish(sandbox, run_id)
    assert view.report_markdown
    assert view.usage["actual_token_limit"] == ceiling
    assert view.usage["unavailable_requests"] == 0
    if ceiling == 90_000:
        assert view.status == "partial"
        assert set(view.missing_steps) == set(required)
        assert view.error == "Research budget reached; delivered with the protected report reserve"
        assert not view.subtasks
        assert view.usage["total_tokens"] == 20_000
    else:
        assert view.status == "complete", view
        assert not view.missing_steps
        assert {child["step_id"] for child in view.subtasks} == set(required)
        assert [child["status"] for child in view.subtasks] == ["complete"] * 6
        shares = {child["step_id"]: child["token_budget"] for child in view.subtasks}
        assert shares[required[4]] > shares[required[0]]
        assert view.usage["total_tokens"] == 98_000


def test_last_admitted_lead_turn_can_delegate_without_reopening_lead_research(sandbox, monkeypatch):
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=10_000))

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("The chair made a decision.")
        if _tool_message(messages) is None:
            return LLMResponse(tool_calls=[
                ToolCallRequest("chair_at_boundary", "delegate", {"steps": ["chair"]}),
                ToolCallRequest("news_at_boundary", "get_stock_news", {}),
            ], usage_metadata={"input_tokens": 1_000, "output_tokens": 15_000, "total_tokens": 16_000})
        assert not tools
        return _answer("## Findings\n\nThe chair delivered a decision.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(replace(_step("chair"), role_id="builtin/chair_decision")),
        as_of=None, budget=lead.RunBudget(profile, actual_token_limit=100_000),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert "protected report reserve" in view.error
    assert not view.missing_steps
    assert view.subtasks[0]["status"] == "complete"
    assert not any(record.source == "get_stock_news" for record in view.evidence)
    assert view.usage["total_tokens"] == 16_040


def test_nvda_wire_receipts_replay_chair_handoff_across_lead_soft_line(sandbox, monkeypatch):
    # Lead HTTP receipts from L1-r4 run 54858b9c593746d9b016275646ffcd67.
    # The original ninth response requested the chair after the independent review.
    turns = [
        (6225, 91, _call("delegate", steps=["bull_bear_debate_bull", "bull_bear_debate_bear"], blind=True)),
        (8213, 89, _call("read_evidence", ids=["E19"])),
        (13990, 243, _call("delegate", steps=[
            "bull_bear_debate_bull_rebuttal", "bull_bear_debate_bear_rebuttal",
        ])),
        (14831, 46, _call("read_evidence", ids=["E25", "E26"])),
        (14913, 42, _call("read_evidence", ids=["E25"])),
        (18834, 42, _call("read_evidence", ids=["E26"])),
        (23142, 193, _call("delegate", steps=["independent_review"])),
        (23521, 42, _call("read_evidence", ids=["E28"])),
        (28927, 151, _call("delegate", steps=["chair_decision"])),
        (23993, 5805, _answer("## Findings\n\nThe chair delivered a decision.")),
    ]
    playbook = compile_playbook(
        load_definition_document("builtin/investment_committee"),
        {"target": "NVDA.US", "market": "US equities"}, "zh-CN",
    )
    replies = iter(turns)
    schemas = []

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("The role considered the available evidence.")
        schemas.append({tool["function"]["name"] for tool in tools})
        input_tokens, output_tokens, reply = next(replies)
        return replace(reply, usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        })

    # The replay has archived receipts but omits the original prompt and schemas.
    _provider(monkeypatch, script, wire_context="Synthetic archived context. " * 1_000)
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)

    assert view.status == "partial", view
    assert "protected report reserve" in view.error
    assert view.missing_steps == ()
    assert [(child["step_id"], child["status"]) for child in view.subtasks][-2:] == [
        ("independent_review", "complete"), ("chair_decision", "complete"),
    ]
    assert len(schemas) == 10
    assert all("delegate" in tools for tools in schemas[:-1])
    assert schemas[-1] == set()
    assert view.usage["total_tokens"] == 183_333 + 6 * _USAGE["total_tokens"]


def test_mode_limits_child_tools_skills_and_compute(sandbox, monkeypatch):
    monkeypatch.setattr(lead, "_build_desk_registry", _BUILD_DESK_REGISTRY)
    offered = {}
    skills = []
    load_skill = lead.LoadSkillTool

    def collect_skills(*, allowed_skills):
        skills.append(allowed_skills)
        return load_skill(allowed_skills=allowed_skills)

    monkeypatch.setattr(lead, "LoadSkillTool", collect_skills)
    steps = (
        replace(_step("bear"), mode="bear"),
        replace(_step("bull"), mode="bull"),
        replace(_step("etf"), role_id="builtin/fund_selection", mode="etf"),
        replace(_step("fund"), role_id="builtin/fund_selection", mode="active_fund"),
        replace(_step("risk"), role_id="builtin/portfolio_risk", mode="risk_consolidation"),
        replace(_step("tail"), role_id="builtin/portfolio_risk", mode="tail"),
    )

    def script(messages, tools):
        names = {schema["function"]["name"] for schema in tools}
        if messages[0]["content"].startswith("You are the lead"):
            assert {"delegate", "get_options_chain", "etf_holdings"} <= names
            if _tool_message(messages) is None:
                return _call("delegate", steps=[step.step_id for step in steps])
            return _answer("Completed the assignments.")
        user = next(message["content"] for message in messages if message["role"] == "user")
        assignment = json.loads(user)["assignment"].split()[-1]
        offered[assignment] = names
        return _answer("Assignment complete.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(*steps), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert "get_options_chain" in offered["bear"]
    assert "get_options_chain" not in offered["bull"]
    assert "etf_holdings" in offered["etf"]
    assert "etf_holdings" not in offered["fund"]
    assert "quantlib_call" in offered["tail"]
    assert "quantlib_call" not in offered["risk"]
    assert frozenset({"etf-analysis", "fund-analysis", "tushare"}) in skills
    assert frozenset({"fund-analysis", "fundamental-filter", "etf-analysis"}) in skills


def test_primary_conversation_can_answer_while_desk_is_blocked(sandbox, monkeypatch):
    from src.agent.runtime import AgentRuntime
    from src.config.accessor import get_env_config
    from src.product.resources.memory import WorkspaceMemory
    from src.product.tool_policy import ToolPolicy
    from src.run_store.runtime import cancel_runs_for_session

    started, release = Event(), Event()

    def script(messages, tools):
        started.set()
        assert release.wait(5)
        return _answer("Desk response.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget(), origin_session="primary")
    try:
        assert started.wait(4)
        assert cancel_runs_for_session("another-session") == 0
        main = sandbox.base_dir / "main-workspace"
        main.mkdir()
        policy = ToolPolicy.from_config(get_env_config())

        class MainModel:
            model_name = "scripted-main"

            def stream_chat(self, messages, **kwargs):
                assert "Research an observation." not in json.dumps(messages)
                return _answer("Main conversation replied.")

        runtime = AgentRuntime(
            ToolRegistry(policy=policy), MainModel(), memory=WorkspaceMemory(run_dir=str(main)),
            local_thread_path=main / "thread.jsonl", system_prompt="Primary system prompt.",
        )
        assert runtime.run("Are you still available?")["content"] == "Main conversation replied."
        assert lead.read_desk_run(run_id).status == "running"
    finally:
        release.set()
    assert _await_finish(sandbox, run_id).status == "complete"


def test_blind_child_cannot_read_peers_or_share_prior_summary(sandbox, monkeypatch):
    def script(messages, tools):
        value = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if value is None:
                return _call("delegate", steps=["up", "down"], blind=True)
            if value.startswith("[E"):
                marker = value.splitlines()[0].strip("[]")
                return LLMResponse(
                    tool_calls=[ToolCallRequest("second", "delegate", {
                        "steps": ["up", "down"], "blind": True, "shared_evidence": [marker],
                    })], usage_metadata=_USAGE,
                )
            assert "unavailable for this batch" in value
            return _answer("Independence preserved.")
        if value is None:
            return _call("read_file", path="../lead/thread.jsonl")
        assert json.loads(value)["status"] == "error"
        return _answer("This sealed result is not public evidence.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(_step("up", blind="open"), _step("down", blind="open")),
        as_of=None, budget=lead.RunBudget(),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert len(view.subtasks) == 2
    assert {row.source for row in view.evidence} == {"delegate", "delegate_reply"}
    assert len(view.evidence) == 3


@pytest.mark.parametrize("alias", [False, True])
def test_role_compute_runs_quantlib_and_binds_verified_receipt(sandbox, monkeypatch, tmp_path, alias):
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.quantlib_tool import QuantlibCallTool

    if alias:
        sandbox.base_dir.mkdir(parents=True, exist_ok=True)
        linked = tmp_path / "linked-runs"
        linked.symlink_to(sandbox.base_dir, target_is_directory=True)
        monkeypatch.setattr(lead, "swarm_runs_root", lambda: linked)

    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    registry.register(QuantlibCallTool(roots=policy.file_roots))
    monkeypatch.setattr(lead, "_build_desk_registry", lambda *_, **__: registry)

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["risk"])
            if not result.startswith("[E"):
                key, = json.loads(result)["evidence"]
                return _answer(f"Historical VaR is 0.02 {{{key}:quantlib_call}}.")
            nested = json.loads(result.split("\n", 1)[1])["results"][0]
            return _call("read_evidence", ids=nested["evidence_ids"], fields=["quantlib_call"])
        if result is None:
            return _call("quantlib_call", action="call", module="risk", function="historical_var",
                         kwargs={"returns": [-0.02, 0.01, 0.03]})
        assert result.startswith("[E1]\n") and json.loads(result.split("\n", 1)[1])["result"] == 0.02
        return _answer("Computed historical VaR [E1].")

    _provider(monkeypatch, script)
    step = PlaybookStep("risk", "builtin/technical_analysis", "Run a risk calculation.", None, None, True, ())
    run_id = lead.start_desk_run(_playbook(step), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    receipt = view.evidence[0].execution_receipt
    assert receipt is not None
    assert (sandbox.run_dir(run_id) / receipt.locator).is_file()
    assert "E1 field quantlib_call" in view.report_markdown


@pytest.mark.parametrize("receipt_ok", [True, False])
def test_provider_wire_receipt_is_authoritative_over_sdk_counters(receipt_ok):
    from types import SimpleNamespace

    from src.desk.lead_receipts import _chat_with_usage

    hooks = {"response": []}

    class Wire:
        headers = {"content-type": "application/json"}

        def read(self):
            return b"wire receipt"

        def json(self):
            if receipt_ok:
                return {"usage": {"prompt_tokens": 17, "completion_tokens": 23, "total_tokens": 40}}
            return {"usage": {"prompt_tokens": "17", "completion_tokens": 23, "total_tokens": 40}}

    class Client:
        _llm = SimpleNamespace(root_client=SimpleNamespace(_client=SimpleNamespace(event_hooks=hooks)))

        def chat(self, *args, **kwargs):
            for hook in hooks["response"]:
                hook(Wire())
            return _answer("Completed.")

    result = _chat_with_usage(Client(), [])
    assert (result.usage_metadata or {}).get("total_tokens") == (40 if receipt_ok else None)


def test_role_compute_refuses_authored_python_even_with_backtest_tool_instantiated(sandbox, monkeypatch):
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.backtest_tool import BacktestTool
    from src.tools.quantlib_tool import QuantlibCallTool
    from src.tools.write_file_tool import WriteFileTool

    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    tool_types = (BacktestTool, WriteFileTool, QuantlibCallTool)
    for cls in tool_types:
        registry.register(cls(roots=policy.file_roots))
    monkeypatch.setattr(lead, "_build_desk_registry", lambda *_, **__: registry)

    def forbidden(*args, **kwargs):
        pytest.fail("An authored-code tool executed in a Desk child")

    monkeypatch.setattr(BacktestTool, "execute", forbidden)
    monkeypatch.setattr(WriteFileTool, "execute", forbidden)

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["backtest"])
            return _answer("Backtest annual return was 25%.")
        names = {tool["function"]["name"] for tool in tools}
        assert "quantlib_call" in names
        assert not names & {"write_file", "backtest"}
        if result is None:
            return _call("backtest")
        assert "backtest" in result
        return _answer("Backtest unavailable.")

    _provider(monkeypatch, script)
    step = PlaybookStep("backtest", "builtin/strategy_backtest", "Backtest this fixture.", None, None, True, ())
    run_id = lead.start_desk_run(_playbook(step), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.unverified_count == 1
    assert "25%" not in view.report_markdown
    assert not any(row.source in {"write_file", "backtest"} for row in view.evidence)


@pytest.mark.parametrize("coordination", [False, True])
@pytest.mark.parametrize("case", ["F01-retry", "F04-retry"])
def test_frozen_committee_wire_receipts_replay_missing_chair(sandbox, monkeypatch, case, coordination):
    # Lead HTTP 200 receipts match the recorded thread's exact input/output sums.
    # Child turns in each delegate batch are replaced with short offline answers.
    turns_by_case = {
        "F01-retry": [
            (3727, 117, "opening"), (5055, 122, "read_evidence"), (5137, 42, "read_evidence"),
            (6903, 42, "read_evidence"), (8536, 571, "rebuttal"), (9483, 41, "search_symbol"),
            (9600, 165, "get_market_data"), (13436, 398, "get_market_data"),
            (15696, 252, "get_market_data"), (20112, 249, "read_file"),
            (24044, 540, "get_market_data"), (25792, 367, "review"), (23662, 6601, "report"),
        ],
        "F04-retry": [
            (3727, 106, "opening"), (5032, 221, "read_evidence"), (5114, 42, "read_evidence"),
            (7184, 47, "read_evidence"), (9400, 312, "rebuttal"), (9895, 42, "read_evidence"),
            (11968, 42, "read_evidence"), (12543, 58, "read_evidence"), (13159, 103, "read_file"),
            (13455, 336, "read_evidence"), (14046, 164, "read_evidence"), (14134, 315, "read_evidence"),
            (14242, 208, "review"), (14504, 81, "read_evidence"), (12081, 3988, "report"),
        ],
    }
    turns = turns_by_case[case]
    playbook = compile_playbook(
        load_definition_document("builtin/investment_committee"),
        {"target": "NVDA.US", "market": "US equities"}, "en",
    )
    steps = [step.step_id for step in playbook.steps]
    batches = {
        "opening": (steps[:2], True), "rebuttal": (steps[2:4], False), "review": (steps[4:5], False),
    }
    if not coordination:
        monkeypatch.setattr(lead._LeadRun, "_coordination_steps", lambda self: ())
    observed = []
    replies = iter(turns)
    coordination_input = 24_000 if case == "F01-retry" else 13_000

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("The role completed its assignment.")
        names = {tool["function"]["name"] for tool in tools}
        if names == {"delegate"} and observed:
            assert coordination
            eligible = tools[0]["function"]["parameters"]["properties"]["steps"]["items"]["enum"]
            assert eligible == ["chair_decision"]
            assert "remaining required assignments" in messages[-1]["content"]
            observed.append("chair_decision")
            return replace(_call("delegate", steps=eligible), usage_metadata={
                "input_tokens": coordination_input, "output_tokens": 100, "total_tokens": coordination_input + 100,
            })

        tokens_in, tokens_out, action = next(replies)
        if action == "opening":
            assert names == {"delegate"}
            assert tools[0]["function"]["parameters"]["properties"]["steps"]["items"]["enum"] == steps[:2]
            assert "blind=true" in messages[-1]["content"]
        elif action == "read_evidence":
            assert "read_evidence" in names
        observed.append(action)
        if action == "report":
            assert not tools
            reply = _answer("## Findings\n\nThe committee delivered its available work.")
        elif action in batches:
            batch, blind = batches[action]
            reply = _call("delegate", steps=batch, blind=blind)
            if case == "F01-retry" and action in {"rebuttal", "review"}:
                name = "get_market_data" if action == "rebuttal" else "read_evidence"
                extra = ToolCallRequest(f"archived_{action}", name, {"ids": ["E99"]})
                reply.tool_calls.insert(0 if action == "review" else 1, extra)
        else:
            reply = _call(action, ids=["E99"] if action == "read_evidence" else [], path="thread.jsonl")
        return replace(reply, usage_metadata={
            "input_tokens": tokens_in, "output_tokens": tokens_out, "total_tokens": tokens_in + tokens_out,
        })

    # Supply synthetic wire context for receipts replayed with shortened prompts.
    _provider(monkeypatch, script, wire_context="Synthetic archived context. " * 1_000)
    replay = lead.FrozenReplay(_at(_AS_OF), {"get_stock_news": lambda _: '{"status":"ok"}'})
    run_id = lead.start_desk_run(playbook, as_of=_AS_OF, budget=lead.RunBudget(), frozen=replay)
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert "protected report reserve" in view.error
    assert view.missing_steps == (() if coordination else ("chair_decision",))
    assert [step["step_id"] for step in view.subtasks if step["status"] == "complete"] == (
        steps if coordination else steps[:-1]
    )
    assert observed[-2:] == (["chair_decision", "report"] if coordination else [turns[-2][2], "report"])
    assert view.usage["total_tokens"] == sum(a + b for a, b, _ in turns) + (6 * 20 + coordination_input + 100 if coordination else 5 * 20)


@pytest.mark.parametrize("fits", [False, True])
def test_competing_30_token_children_never_oversubscribe_100_token_ceiling(fits):
    from concurrent.futures import ThreadPoolExecutor

    profile = replace(DEFAULT_BUDGET_PROFILE, run=Allocation(requests=4),
                      report_reserve=Allocation(tokens=40, requests=1))
    account = RunAccounting(lead.RunBudget(profile), ceiling=100)
    assert account.reserve_steps(("a", "b"), remaining=2, factor=1, minimum=1) == {"a": 30, "b": 30}
    gate = Barrier(2)

    def request(owner):
        gate.wait(timeout=2)
        return _admit(account, owner, input_tokens=20 if fits else 30, output_tokens=40)

    with ThreadPoolExecutor(2) as workers:
        tickets = list(workers.map(request, ("a", "b")))
    if fits:
        for ticket in tickets:
            assert (ticket.input_tokens, ticket.output_tokens) == (20, 10)
            account.settle(ticket, {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30})
        assert account.phase() == "report"
    else:
        assert tickets == [None, None]
        assert account.spent() == (0, 0)
    report = _admit(account, input_tokens=30, output_tokens=40, report=True)
    assert report.output_tokens == 10
    account.settle(report, {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40})
    assert account.spent() == ((100, 3) if fits else (40, 1))


def test_concurrent_child_requests_do_not_take_the_report_slot():
    from concurrent.futures import ThreadPoolExecutor

    profile = replace(DEFAULT_BUDGET_PROFILE, run=Allocation(requests=2),
                      report_reserve=Allocation(tokens=40, requests=1))
    account = RunAccounting(lead.RunBudget(profile), ceiling=100)
    assert account.reserve_steps(("a", "b"), remaining=2, factor=1, minimum=1) == {"a": 30, "b": 30}
    with ThreadPoolExecutor(2) as workers:
        requests = list(workers.map(lambda owner: _admit(account, owner, input_tokens=20), ("a", "b")))
    assert sum(ticket is not None for ticket in requests) == 1
    assert account.phase() == "report"
    assert _admit(account, report=True)
    assert not _admit(account, report=True)
    account.close()
    assert account.usage()["requests"] == 2


@pytest.mark.parametrize("change", ["revision", "tools", "skills", "compute"])
def test_compiled_role_binding_drift_fails_before_provider(sandbox, monkeypatch, change):
    playbook = compile_playbook(
        load_definition_document("builtin/equity_research_team"),
        {"market": "US equities", "goal": "AAPL.US research"}, "en",
    )
    step = playbook.steps[0]
    card = lead.load_role_card(step.role_id)
    changes = {
        "revision": {"revision": card.revision + 1},
        "tools": {"data_requirements": ()},
        "skills": {"skills": (*card.skills, "fixture-added-skill")},
        "compute": {"requires_compute": not card.requires_compute},
    }
    if change == "skills" and step.mode:
        bound = lead._find_mode(card, step.mode, step.step_id)
        changed = replace(card, modes=tuple(
            replace(mode, skills=(*step.role_binding.skills, "fixture-added-skill")) if mode == bound else mode
            for mode in card.modes
        ))
    else:
        changed = replace(card, **changes[change])
    load = lead.load_role_card
    monkeypatch.setattr(lead, "load_role_card",
                        lambda role_id: changed if role_id == card.role_id else load(role_id))
    _provider(monkeypatch, lambda *_: pytest.fail("Role drift was detected after model submission"))
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "failed"
    assert step.step_id in view.error and "role binding changed" in view.error
    assert view.usage["requests"] == 0


@pytest.mark.parametrize("present_in_final_request", [False, True])
def test_report_can_use_child_observation_that_survived_request_compaction(
    sandbox, monkeypatch, present_in_final_request,
):
    from src.desk import lead_budget

    format_evidence = lead_budget.evidence_messages
    child_replies = 0
    cited = {}

    def simulate_compaction(messages, label):
        ready = format_evidence(messages, label)
        # Preserve the earlier child request and remove the original observation
        # only from the request that produces the child's answer.
        if not present_in_final_request and child_replies == 2 and not (
            messages[0]["content"].startswith("You are the lead")
        ):
            return [
                {**message, "content": '{"_result_file":"offloaded"}'}
                if message["role"] == "tool" and message["content"].startswith("[E1]") else message
                for message in ready
            ]
        return ready

    monkeypatch.setattr(lead_budget, "evidence_messages", simulate_compaction)

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["stock"])
            return _answer(f"Source close was USD 42 {{{cited['id']}:close}}.")
        nonlocal child_replies
        child_replies += 1
        if child_replies == 1:
            return _call("get_stock_news")
        if child_replies == 2:
            cited["id"] = result.splitlines()[0].strip("[]")
            return _call("read_file", path="thread.jsonl")
        assert any(
            message["role"] == "tool" and message["content"].startswith("[E1]") for message in messages
        ) is present_in_final_request
        return _answer("The child finished.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("stock")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.unverified_count == (0 if present_in_final_request else 2)
    assert "USD 42 [E1]" in view.report_markdown if present_in_final_request else "Unverified — USD 42" in view.report_markdown


def test_failed_request_presentation_is_never_committed(sandbox):
    from src.product.tool_policy import ToolPolicy
    from src.config.accessor import get_env_config
    from src.run_store.node import NodeStop

    class Broken(ScriptedWire):
        def _reply(self, *args, **kwargs):
            raise RuntimeError("Failed after submission")

    accepted = []
    inspected = []
    model = DeskModel(
        ToolPolicy.from_config(get_env_config()), lead.resolve_config(),
        RunAccounting(lead.RunBudget(), ceiling=100_000), "lead", Allocation(), 16_000, NodeStop(None, 10),
        lambda receipt: None, evidence_label=lambda _: None,
        input_calibration=_InputCalibration(0),
        present=lambda messages: inspected.append(messages) or {"E1": frozenset({("close",)})},
        accept_presentation=accepted.append, provider=Broken,
    )
    messages = [{"role": "user", "content": "Read the latest close."}]
    with pytest.raises(RuntimeError, match="after submission"):
        model.stream_chat(messages)
    assert inspected == [messages]
    assert accepted == []


def test_desk_canonicalizes_a_symlinked_runtime_before_delegation(sandbox, monkeypatch, tmp_path):
    alias = tmp_path / "aliased-home"
    alias.symlink_to(sandbox.base_dir.parent.parent.parent, target_is_directory=True)
    monkeypatch.setattr(
        lead, "swarm_runs_root", lambda: alias / ".vibe-trading" / "swarm" / "runs",
    )

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead") and not _tool_message(messages):
            return _call("delegate", steps=["research"], run_dir=".")
        return _answer("Workspace was accessible.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("research")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.missing_steps == ()


def test_desk_builds_only_allowlisted_tools_and_never_opens_goal_store(sandbox, monkeypatch):
    from src.goal.store import GoalStore

    def unexpected(*args, **kwargs):
        raise AssertionError("Desk attempted to open the GoalStore")

    opened = []
    original = GoalStore.__init__

    def track(*args, **kwargs):
        opened.append(True)
        return unexpected(*args, **kwargs)

    monkeypatch.setattr(GoalStore, "__init__", track)
    monkeypatch.setattr(lead, "_build_desk_registry", _BUILD_DESK_REGISTRY)
    _provider(monkeypatch, lambda *_: _answer("Desk started normally."))
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget())
    assert _await_finish(sandbox, run_id).status == "complete"
    assert not opened
    assert GoalStore.__init__ != original


def test_blind_retries_exclude_same_group_observations_and_allow_lead_data(sandbox, monkeypatch):
    child_attempts = {}
    ids = {}

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("get_stock_news")
            if result.startswith("[E1]"):
                return _call("delegate", steps=["up", "down"], blind=True)
            if result.startswith("[E"):
                step = json.loads(result.split("\n", 1)[1])["results"][0]
                if "old" not in ids:
                    ids["old"] = step["evidence_ids"][0]
                    share = [ids["old"]]
                else:
                    return _answer("Independent findings are ready.")
            else:
                assert "unavailable for this batch" in result
                share = ["E1"]
            return replace(_call("delegate"), tool_calls=[ToolCallRequest(
                f"blind_{share[0]}", "delegate", {"steps": ["up", "down"], "blind": True, "shared_evidence": share},
            )])
        assignment = json.loads(messages[1]["content"])
        step_id = assignment["assignment"].split()[-1]
        if result is None:
            catalog = assignment["shared_evidence"]
            child_attempts.setdefault(step_id, []).append([item["id"] for item in catalog])
            if catalog:
                return _call("read_evidence", ids=[ids["old"]])
            return _call("get_stock_news")
        if child_attempts[step_id][-1]:
            assert "unavailable to this agent" in result
        return _answer("The source was checked.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(_step("up", blind="open"), _step("down", blind="open")),
        as_of=None, budget=lead.RunBudget(),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert child_attempts == {"up": [[], ["E1"]], "down": [[], ["E1"]]}
    assert sorted(attempt["generation"] for attempt in view.subtasks) == [1, 1, 2, 2]
    origins = json.loads((sandbox.run_dir(run_id) / "desk" / "lead-evidence-origins.json").read_text())
    assert origins[ids["old"]]["blind_group"] == "open"
    assert origins[ids["old"]]["generation"] == 1


@pytest.mark.parametrize("state", [
    "pending", "running", "running_legacy", "staged", "staged_partial", "finished", "staged_cancelled",
])
def test_desk_recovers_orphaned_process_leases_and_preserves_known_usage(sandbox, monkeypatch, state):
    import os
    import subprocess
    import sys

    script = """
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from src.desk import lead
from src.desk.lead_budget import RunAccounting, RunBudget
from src.desk.model_client import _InputCalibration
from src.run_store.models import RunStatus, SwarmRun
from src.run_store.store import SwarmStore

root, state = sys.argv[1:]
store = SwarmStore(Path(root))
run = SwarmRun(id="orphan", kind="desk", created_at=lead._now(), preset_name="builtin/fixture")
lease = ExitStack()
directory = store.create_run(run, desk_lease=lease)
(directory / "lead.json").write_text('{"title":"Fixture","as_of":null,"required":[]}')
account = RunAccounting(RunBudget(), ceiling=100_000)
account.persist_to(lambda usage: lead._atomic_write_json(directory / "lead-usage.json", usage))
if state != "pending":
    run.status = RunStatus.running
    store.update_run(run)
    ticket = account.begin_request(report=False, input_tokens=20, output_tokens=20,
                                   request_bytes=20, calibration=_InputCalibration(0))
    account.settle(ticket, {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20})
if state.startswith("running"):
    assert account.begin_request(report=False, input_tokens=20, output_tokens=20,
                                 request_bytes=20, calibration=_InputCalibration(15, "fixture"))
if state == "running_legacy":
    usage = account.usage()
    for entry in usage["request_ledger"].values():
        for key in ("request_bytes", "input_upper_bound", "calibration_id"):
            del entry[key]
    lead._atomic_write_json(directory / "lead-usage.json", usage)
if state.startswith("staged") or state == "finished":
    staged = {
        "report_markdown": "Verified report.", "completed_at": lead._now(),
        "status": "partial" if state == "staged_partial" else "complete",
        "summary": "Verified report.", "missing_steps": [], "unverified_count": 5,
        "proposed_count": 2, "derived_count": 3, "error": "truncated" if state == "staged_partial" else None,
        "citations": [{"start": 0, "end": 8, "evidence_id": "E1", "kind": "figure", "field": "close"}],
    }
    lead._atomic_write_json(directory / "lead-result.json", staged)
if state == "finished":
    # Simulate losing the process after journaling the result and before run.json.
    run.status = RunStatus.completed
    run.completed_at = staged["completed_at"]
    store._finalize_desk_lead(run, directory, "Fixture", staged)
if state == "staged_cancelled":
    assert store.request_cancel(run.id)
os._exit(0)
"""
    monkeypatch.setenv("PYTHONPATH", "agent")
    subprocess.run([sys.executable, "-c", script, os.fspath(sandbox.base_dir), state], check=True)
    original = sandbox.load_run("orphan")
    assert original.status in {RunStatus.pending, RunStatus.running}
    started = SwarmStore(sandbox.base_dir)
    started.recover_desk_runs()
    view = lead.read_desk_run("orphan")
    events = started.read_events("orphan")
    assert [event.type for event in events] == ["desk.finished"]
    assert started.load_run("orphan").completed_at == events[-1].timestamp
    assert view.status == {
        "pending": "failed", "running": "failed", "running_legacy": "failed", "staged": "complete",
        "staged_partial": "partial", "finished": "complete", "staged_cancelled": "failed",
    }[state]
    assert view.usage["total_tokens"] == (0 if state == "pending" else 20)
    assert view.usage["unavailable_requests"] == int(state.startswith("running"))
    assert not started.request_cancel("orphan")
    if state.startswith("running"):
        assert "charges may be unknown" in view.error
        assert view.report_markdown is None
        assert not (started.run_dir("orphan") / "lead-report.md").exists()
        expected_reserve = 55 if state == "running" else 40
        assert view.usage["charged_tokens"] == 20 + expected_reserve
        assert view.usage["unknown_tokens"] == expected_reserve
        assert sorted(row["status"] for row in view.usage["request_ledger"].values()) == ["settled", "unknown"]
        assert view.usage["requests"] == 2
    if state in {"staged", "staged_partial", "finished"}:
        assert view.report_markdown == "Verified report."
        assert (view.unverified_count, view.proposed_count, view.derived_count) == (5, 2, 3)
        assert view.citations == ({"start": 0, "end": 8, "evidence_id": "E1", "kind": "figure", "field": "close"},)
        assert view.error == ("truncated" if state == "staged_partial" else None)
        assert view.summary == "Verified report."
    if state == "staged_cancelled":
        assert started.load_run("orphan").status is RunStatus.cancelled
        assert events[-1].data["run_status"] == "cancelled"
        assert view.error == "Desk run cancelled"
        assert view.report_markdown is None and not view.summary and not view.citations
        assert (view.unverified_count, view.proposed_count, view.derived_count) == (0, 0, 0)
    started.recover_desk_runs()
    assert started.read_events("orphan") == events


def test_desk_sse_drains_finished_event_before_publishing_done(sandbox, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import api_server
    from fastapi.testclient import TestClient

    from src.api import desk_run_routes

    before_commit, release_commit = Event(), Event()
    atomic_write = SwarmStore._atomic_write

    def write(store, path, text):
        if path.name == "run.json" and json.loads(text)["status"] == "completed":
            before_commit.set()
            assert release_commit.wait(5)
        atomic_write(store, path, text)

    monkeypatch.setattr(SwarmStore, "_atomic_write", write)
    monkeypatch.setattr(desk_run_routes, "_get_run_store", lambda: sandbox)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    _provider(monkeypatch, lambda *_: _answer("Report body."))
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget())

    def get_events():
        return TestClient(api_server.app, client=("127.0.0.1", 50000)).get(f"/api/desk/runs/{run_id}/events")

    with ThreadPoolExecutor(1) as worker:
        reply = worker.submit(get_events)
        try:
            assert before_commit.wait(4)
            assert sandbox.load_run(run_id).status is RunStatus.running
            assert [event.type for event in sandbox.read_events(run_id)][-1] == "desk.finished"
            assert not reply.done()
        finally:
            release_commit.set()
        response = reply.result(timeout=6)
    assert response.status_code == 200
    assert response.text.count("event: desk.finished") == 1
    assert response.text.index("event: desk.finished") < response.text.index("event: done")
    assert '"status": "completed"' in response.text


@pytest.mark.parametrize("already_submitted", [False, True])
def test_desk_seals_late_delegate_workers_and_pending_charges(sandbox, monkeypatch, tmp_path, already_submitted):
    import yaml

    from src.product import tool_invocation

    monkeypatch.setattr(tool_invocation, "_tool_timeout_seconds", lambda: 0.15)
    configured = yaml.safe_load(lead._LEAD_CONFIG.read_text(encoding="utf-8"))
    configured["terminal_wait_seconds"] = 0.15
    config_path = tmp_path / "lead.yaml"
    config_path.write_text(yaml.safe_dump(configured), encoding="utf-8")
    monkeypatch.setattr(lead, "_LEAD_CONFIG", config_path)
    entered, release, exited = Event(), Event(), Event()
    original = lead._LeadRun._child

    def blocking_child(run, *args):
        try:
            if not already_submitted:
                entered.set()
                assert release.wait(5)
            return original(run, *args)
        finally:
            exited.set()

    monkeypatch.setattr(lead._LeadRun, "_child", blocking_child)

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if _tool_message(messages) is None:
                return _call("delegate", steps=["research"])
            return _answer("The delegated response did not arrive.")
        entered.set()
        assert release.wait(5)
        return _answer("A late worker attempted to deliver this result.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("research")), as_of=None, budget=lead.RunBudget())
    try:
        assert entered.wait(4)
        if already_submitted:
            directory = sandbox.run_dir(run_id)
            ledger = json.loads((directory / "lead-usage.json").read_text())["request_ledger"]
            assert [item["status"] for item in ledger.values()].count("pending") == 1
        view = _await_finish(sandbox, run_id)
        assert view.status == "partial"
        assert view.usage["unavailable_requests"] == int(already_submitted)
        journal = sandbox.read_events(run_id)
        assert journal[-1].type == "desk.finished"
        assert not any(event.type == "desk.step.finished" for event in journal)
        evidence = (sandbox.run_dir(run_id) / "desk" / "ledger.json").read_bytes()
    finally:
        release.set()
    assert exited.wait(5)
    assert sandbox.read_events(run_id) == journal
    assert (sandbox.run_dir(run_id) / "desk" / "ledger.json").read_bytes() == evidence
    updated = lead.read_desk_run(run_id)
    assert updated.report_markdown == view.report_markdown and updated.status == view.status
    if already_submitted:
        assert updated.usage["total_tokens"] == view.usage["total_tokens"] + _USAGE["total_tokens"]
        assert updated.usage["requests"] == view.usage["requests"]
        assert updated.usage["unknown_tokens"] == updated.usage["unavailable_requests"] == 0
        corrected = [row for row in updated.usage["request_ledger"].values() if "previous" in row]
        assert len(corrected) == 1 and corrected[0]["previous"]["status"] == "unknown"
    else:
        assert updated.usage == view.usage


def test_api_lifespan_recovers_orphaned_lead_before_the_first_request(sandbox, monkeypatch):
    import sys
    from contextlib import ExitStack

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.desk_run_routes import register_desk_run_routes
    from src.run_store.models import SwarmRun
    from src.run_store import store as swarm_store

    run = SwarmRun(id="startup-orphan", kind="desk", created_at=lead._now(), preset_name="fixture")
    with ExitStack() as lease:
        sandbox.create_run(run, desk_lease=lease)
    monkeypatch.setattr(swarm_store, "swarm_runs_root", lambda: sandbox.base_dir)
    monkeypatch.setitem(sys.modules, "api_server", sys.modules[__name__])
    app = FastAPI()
    register_desk_run_routes(app, require_auth=lambda: None, require_event_stream_auth=lambda: None)
    assert sandbox.load_run(run.id).status is RunStatus.pending
    with TestClient(app):
        assert sandbox.load_run(run.id).status is RunStatus.failed
        assert [event.type for event in sandbox.read_events(run.id)] == ["desk.finished"]


def test_tool_call_in_single_report_slot_surfaces_missing_final_text(sandbox, monkeypatch):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=160_000, requests=1),
        report_reserve=Allocation(tokens=20_000, requests=1),
    )
    requests = []

    def script(messages, tools):
        requests.append(tools)
        assert not tools
        assert "Use plain prose with no tool calls" in messages[0]["content"]
        return _call("read_evidence", ids=["E1"])

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    assert view.status == "failed"
    assert view.error == "Desk report request returned no final text"
    assert view.usage["requests"] == 1
    assert requests == [[]]
    assert not view.evidence


@pytest.mark.parametrize("used_snapshot", [True, False])
def test_preassigned_id_and_provider_snapshot_flow_to_lead_and_child(sandbox, monkeypatch, used_snapshot):
    snapshot = ProviderConfig("openai", "locked", "openai_compatible", "", ModelOptions())
    latest = replace(snapshot, model="latest")
    resolved = []
    clients = []
    run_id = "eval-run-001"
    _provider(monkeypatch, lambda messages, tools: (
        _call("delegate", steps=["stock"])
        if messages[0]["content"].startswith("You are the lead") and not _tool_message(messages)
        else _answer("Review complete.")
    ), models=clients)

    def resolve():
        resolved.append(latest.model)
        return latest

    monkeypatch.setattr(lead, "resolve_config", resolve)
    args = {"as_of": None, "budget": lead.RunBudget(), "run_id": run_id}
    assert lead.start_desk_run(_playbook(_step("stock")), **args, provider=snapshot if used_snapshot else None) == run_id
    with pytest.raises(ValueError, match="run ID already exists"):
        lead.start_desk_run(_playbook(), **args)
    assert _await_finish(sandbox, run_id).status == "complete"
    assert clients == (["locked"] if used_snapshot else ["latest"]) * 3
    assert resolved == ([] if used_snapshot else ["latest"])
    assert sandbox.load_run(run_id).model == ("locked" if used_snapshot else "latest")
    with pytest.raises(ValueError, match="run ID already exists"):
        lead.start_desk_run(_playbook(), **args)


def test_read_projection_exposes_verified_fields_and_quality_independently(sandbox, monkeypatch):
    from src.tools.desk_runs_tool import desk_run_payload, desk_runs

    text = ("Source close was 42 USD {E1:close}.\n\nUnsupported was 58 USD [E999]."
            "\n\n## Evidence gaps\n\nNo further data.\n\n## Vote\n\nPosition 3%.")
    _provider(monkeypatch, lambda messages, _tools: (
        _answer(text) if _tool_message(messages) else _call("get_stock_news")
    ))
    playbook = replace(_playbook(_step("stock", required=False)), report_sections=("Vote",), decision_sections=("Vote",))
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    durable = json.loads((sandbox.run_dir(run_id) / "lead-result.json").read_text())
    read = json.loads(desk_runs("read", run_id))
    detail = desk_run_payload(view, sandbox)

    assert read["status"] == detail["status"] == durable["status"] == "partial"
    assert detail["required_progress"] == {"completed": 0, "total": 1}
    assert "No specialist completed" in view.report_markdown
    for source in read, detail, durable:
        assert source["unverified_count"] == 2
        assert source["proposed_count"] == 1
        assert source["derived_count"] == 0
    expected = [
        {"start": 17, "end": 23, "evidence_id": "E1", "kind": "figure", "field": "close"},
        {"start": 24, "end": 28, "evidence_id": "E1", "kind": "citation", "field": "close"},
        {"start": 33, "end": 37, "evidence_id": "E1", "kind": "citation", "field": None},
    ]
    assert read["citations"] == detail["citations"] == durable["citations"] == expected
    assert '<!-- desk-citations-v2 [[24,28,"E1"],[33,37,"E1"]] -->' in read["external_data"]["report_markdown"]


@pytest.mark.parametrize("cancelled", [False, True])
def test_r6_recovery_requires_atomic_staging_and_honors_cancel(sandbox, cancelled):
    from contextlib import ExitStack

    from src.run_store.models import SwarmRun

    run = SwarmRun(id="report-window", kind="desk", created_at=lead._now(), preset_name="builtin/fixture")
    with ExitStack() as lease:
        directory = sandbox.create_run(run, desk_lease=lease)
        (directory / "lead.json").write_text('{"title":"Fixture","as_of":null,"required":[]}')
        run.status = RunStatus.running
        sandbox.update_run(run)
        (directory / "lead-report.md").write_text("A partial report.\n\n> Unverified — 99%\n")
        if cancelled:
            assert sandbox.request_cancel(run.id)
    recovered = sandbox.recover_desk_run(run.id)
    assert recovered.status == (RunStatus.cancelled if cancelled else RunStatus.failed)
    view = lead.read_desk_run(run.id)
    assert view.report_markdown is None
    assert "report not committed" in view.error
    assert sandbox.read_events(run.id)[-1].data["run_status"] == recovered.status.value


@pytest.mark.parametrize("reserve", [False, True])
@pytest.mark.parametrize("content", ["Brief surviving research text.", ""])
def test_r6_provider_length_verdict_uses_content_and_stop_signal(sandbox, monkeypatch, reserve, content):
    if reserve:
        monkeypatch.setattr(lead, "_configured_tokens", lambda _key, _default: 7_000)
        _limit_scripted_output(monkeypatch, 512)
    _provider(monkeypatch, lambda *_: LLMResponse(
        content=content, usage_metadata=_USAGE, finish_reason="length",
    ))
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert next(iter(view.usage["request_ledger"].values()))["phase"] == ("report" if reserve else "research")
    assert view.status == ("partial" if content else "failed")
    assert "truncated" in view.error
    assert bool(view.report_markdown) is bool(content)


def test_r6_late_receipt_reconciles_by_id_once_and_preserves_the_unknown_version(sandbox):
    account = RunAccounting(lead.RunBudget(), ceiling=100_000)
    journal = sandbox.base_dir / "usage.json"
    account.persist_to(lambda usage: lead._atomic_write_json(journal, usage))
    ticket = _admit(account, input_tokens=20, output_tokens=20)
    account.close(timeout=0)
    before = json.loads(journal.read_text())["request_ledger"][ticket.request_id]
    assert before["status"] == "unknown"
    assert account.settle(ticket, None) == {}
    assert account.settle(ticket, _USAGE)["charged_tokens"] == 20
    assert account.settle(ticket, _USAGE) == {}
    usage = json.loads(journal.read_text())
    assert account.spent("lead") == (20, 1)
    assert usage["requests"] == 1
    assert usage["unavailable_requests"] == usage["unknown_tokens"] == 0
    assert usage["total_tokens"] == usage["charged_tokens"] == 20
    after = usage["request_ledger"][ticket.request_id]
    assert after["status"] == "settled"
    assert after["version"] == before["version"] + 1
    assert after["previous"] == before


def test_r6_failed_retry_replaces_previous_success(sandbox, monkeypatch):
    from src.tools.desk_runs_tool import _required_progress

    child = 0

    def script(messages, _tools):
        nonlocal child
        if not messages[0]["content"].startswith("You are the lead"):
            child += 1
            return _answer("Seat findings.") if child == 1 else LLMResponse(
                content="Seat findings.", finish_reason="length", usage_metadata=_USAGE,
            )
        count = sum(message.get("role") == "tool" for message in messages)
        if count < 2:
            arguments = {"steps": ["stock"]}
            if count == 1:
                arguments["budget"] = {"requests": 3}
            return LLMResponse(
                tool_calls=[ToolCallRequest(f"delegate-{count}", "delegate", arguments)], usage_metadata=_USAGE,
            )
        return _answer("Final report.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("stock")), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert len(view.subtasks) == 2 and view.subtasks[0]["status"] == "complete"
    assert view.subtasks[1]["status"] != "complete"
    assert view.status == "partial"
    assert view.missing_steps == ("stock",)
    assert "truncated" in view.error
    assert _required_progress(sandbox, run_id, sandbox.read_events(run_id)) == {"completed": 0, "total": 1}


def test_hard_bound_rejects_second_child_in_the_r5_120_over_100_scenario():
    account = RunAccounting(lead.RunBudget(), ceiling=100, report_tokens=40)
    assert account.reserve_steps(("a", "b"), remaining=2, factor=1.0, minimum=1) == {"a": 30, "b": 30}
    first = _admit(account, "a", input_tokens=20, output_tokens=20, request_bytes=50)
    assert first.output_tokens == 10
    assert account._quote_output(report=False, owner="b", input_tokens=20, output_tokens=20) == 10
    assert _admit(account, "b", input_tokens=20, output_tokens=20, request_bytes=50) is None
    assert _admit(account, report=True, input_tokens=1, output_tokens=1, request_bytes=40) is None
    receipt = {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60}
    account.settle(first, receipt)
    assert account.usage()["total_tokens"] == 60 <= 100


def test_r6_attempt_projection_ignores_an_old_worker_finishing_after_retry():
    from src.desk.lead_attempts import latest_attempts
    from src.run_store.models import SwarmEvent

    def event(attempt, generation, status):
        return SwarmEvent(
            type="desk.step.started" if status == "running" else "desk.step.finished",
            timestamp=lead._now(),
            data={"step_id": "stock", "attempt_id": attempt, "generation": generation, "status": status},
        )

    events = [event("first", 1, "running"), event("second", 2, "running"),
              event("second", 2, "failed"), event("first", 1, "complete")]
    assert latest_attempts(events)["stock"] == events[2].data


@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="Requires OS filesystem isolation")
def test_lead_and_compute_child_each_receive_a_real_isolated_backtest_receipt(sandbox, monkeypatch):
    from src.desk import lead_compute
    from src.desk.contracts import ExecutionSettings

    execute = lead_compute._execute
    observed_limits = {}

    def audited_execute(directory, owner, *args, **kwargs):
        observed_limits[owner] = kwargs["backtest_limits"]["timeout_seconds"]
        return execute(directory, owner, *args, **kwargs)

    monkeypatch.setattr(lead_compute, "_execute", audited_execute)
    backtest_request = {
        "codes": ["AAPL.US"], "start_date": "2025-01-06", "end_date": "2025-02-14",
        "strategy": {"kind": "buy_and_hold"},
    }

    class Market(BaseTool):
        name = "get_market_data"

        def __init__(self, rows):
            self.rows = rows

        def execute(self, **_):
            rows = [
                {"trade_date": str(date(2025, 1, 6) + timedelta(days=i)), "open": 100 + i,
                 "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 100000}
                for i in range(self.rows)
            ]
            return json.dumps({"AAPL.US": rows})

    seen = set()

    def registry(names, *, policy):
        result = ToolRegistry(policy=policy)
        result.register(Market(40))
        return result

    monkeypatch.setattr(lead, "_build_desk_registry", registry)

    def script(messages, tools):
        chair = messages[0]["content"].startswith("You are the lead")
        seen.add("lead" if chair else "child")
        names = {tool["function"]["name"] for tool in tools}
        assert "backtest_declarative" in names
        assert "backtest" not in names
        raw = _tool_message(messages)
        if not raw:
            return _call("delegate", steps=["test"]) if chair else _call(
                "get_market_data", codes=backtest_request["codes"], start_date=backtest_request["start_date"],
                end_date=backtest_request["end_date"], interval="1D",
            )
        if raw.startswith("[E"):
            tag, body = raw.split("\n", 1)
            payload = json.loads(body)
            if "metrics" in payload:
                assert payload["metrics"]["trade_count"] > 0
                return _answer(f"Backtest trade count {payload['metrics']['trade_count']} {tag}.")
            return _call("backtest_declarative", **backtest_request, evidence_ids=["E1"])
        raise AssertionError(raw)

    _provider(monkeypatch, script)
    step = PlaybookStep("test", "builtin/strategy_backtest", "Run the fixture strategy.", None, None, True, ())
    step = replace(step, execution=ExecutionSettings(timeout_seconds=40))
    book = replace(_playbook(step), identity_request="Backtest AAPL.US from 2025-01-06 through 2025-02-14.")
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget())
    # This harness performs two real worker launches, each with the configured 45s wall ceiling.
    deadline = monotonic() + 90
    while monotonic() < deadline:
        view = lead.read_desk_run(run_id)
        if view.status not in {"pending", "running"}:
            break
        sleep(0.05)
    assert view.status == "complete", view
    assert seen == {"lead", "child"}
    assert observed_limits.pop("lead") <= 45
    child_timeout, = observed_limits.values()
    assert 0 < child_timeout < 40
    assert len([item for item in view.evidence if item.source == "backtest" and item.execution_receipt]) == 2


def test_debate_continuation_uses_one_ordered_batch_and_scoped_briefs(sandbox, monkeypatch):
    opening = replace(_step("open", blind="panel"), instruction="Opening\n\nFind the dated operands.")
    review = replace(_step("review", after=("open",)), instruction="Review\n\nCheck each operand.")
    chair = _step("chair", after=("review",))
    protocol = f"Question\n{opening.instruction}\n{review.instruction}\n{chair.instruction}\nFormat"
    objective = f"\nOriginal request\n{opening.instruction}\nPreserve this."
    book = replace(_playbook(opening, review, chair), goal=protocol + objective,
                   final_report_instruction=protocol, identity_request="Original request\nPrivate metadata")
    assert lead._specialist_objective(replace(book, final_report_instruction="")) == book.goal
    assert lead._specialist_objective(replace(book, goal=objective)) == objective
    seen = []

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            inputs = json.loads(messages[-1]["content"])
            assert inputs["objective"].endswith(objective)
            assert review.instruction not in inputs["objective"]
            assert chair.instruction in inputs["objective"]
            assert "Question" in inputs["objective"] and "Format" in inputs["objective"]
            seen.append(inputs["assignment"])
            return _answer("Checked the operands.")
        assert any(book.goal in m["content"] for m in messages if m["role"] == "user")
        if not seen:
            return _call("delegate", steps=["open"], blind=True)
        batch = json.loads(_tool_message(messages).splitlines()[-1])
        if len(seen) == 1:
            assert {t["function"]["name"] for t in tools} == {"delegate", "read_evidence"}
            assert "report_guidance" not in batch
            assert batch["next_batch"] == ["review", "chair"]
            return _call("delegate", steps=batch["next_batch"])
        assert "get_stock_news" in {t["function"]["name"] for t in tools}
        assert messages[-1]["role"] == "user" and "Original request" in messages[-1]["content"]
        assert "Private metadata" not in str(messages)
        assert "next_batch" not in batch
        assert "Never infer that the source lacks the data" in batch["report_guidance"]
        return _answer("## Findings\n\nDecision after review.")

    _provider(monkeypatch, script)
    view = _await_finish(sandbox, lead.start_desk_run(book, as_of=None, budget=lead.RunBudget(actual_token_limit=400_000)))
    assert seen == [step.instruction for step in book.steps]
    assert "Decision after review" in view.report_markdown


@pytest.mark.parametrize("ready,remaining,offer_tools", [(False, 500, True), (True, 501, True), (True, 500, False)])
def test_lead_writes_before_unusable_tool_call_only_with_current_reviews(
    sandbox, monkeypatch, ready, remaining, offer_tools,
):
    from src.desk import lead_budget

    monkeypatch.setattr(lead_budget, "estimate_tokens", lambda _: 500)
    observed = []

    class Client(ScriptedWire):
        def _reply(self, messages, *, tools=None, **kwargs):
            observed.append(bool(tools))
            return _answer("Research complete.")

    account = RunAccounting(lead.RunBudget(), ceiling=100_000)
    model = DeskModel(
        ToolPolicy.from_config(lead.get_env_config()), lead.resolve_config(), account, "lead",
        Allocation(tokens=remaining), 500, lead.NodeStop(Event(), 30), lambda _: None,
        evidence_label=lambda _: None, input_calibration=_InputCalibration(0),
        ready_to_write=lambda: ready, provider=Client,
    )
    model.stream_chat([{"role": "user", "content": "Research the issue."}],
                      tools=[{"type": "function", "function": {"name": "delegate"}}])
    assert observed == [offer_tools]
    assert not model.used_report_reserve
    assert account.spent("lead") == (20, 1)


def test_optional_notes_surface_the_required_synthesis_only_when_ready(sandbox, monkeypatch):
    book = _playbook(_step("left", required=False), _step("right", required=False),
                     _step("decision", after=("left", "right")), _step("extra", required=False, after=("left",)))
    done = []

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("Independent note")
        if not done:
            done.append("left")
            return _call("delegate", steps=["left"])
        payload = json.loads(_tool_message(messages).splitlines()[-1])
        if len(done) == 1:
            assert "next_batch" not in payload
            done.append("right")
            return _call("delegate", steps=["right"])
        if len(done) == 2:
            assert payload["next_batch"] == ["decision"]
            done.extend(payload["next_batch"])
            return _call("delegate", steps=payload["next_batch"])
        assert "next_batch" not in payload
        return _answer("## Findings\n\nDecided.")

    _provider(monkeypatch, script)
    view = _await_finish(sandbox, lead.start_desk_run(book, as_of=None, budget=lead.RunBudget(actual_token_limit=400_000)))
    assert "Decided." in view.report_markdown
    assert done == ["left", "right", "decision"]


def test_small_lead_budget_prioritizes_the_authored_join_then_restores_research(sandbox, monkeypatch):
    book = _playbook(_step("market", required=False), _step("flow", required=False),
                     _step("decision", after=("market", "flow")))
    received = []

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            received.append(json.loads(messages[-1]["content"])["assignment"])
            return _answer("One independent observation.")
        offers = {tool["function"]["name"] for tool in tools or []}
        if len(received) < 2:
            assert offers == {"delegate"}
            assert "Delegate required step decision" in messages[-1]["content"]
            return _call("delegate", steps=["market" if not received else "decision"])
        assert "get_stock_news" in offers
        return _answer("Decision with one relevant input.")

    _provider(monkeypatch, script)
    view = _await_finish(sandbox, lead.start_desk_run(book, as_of=None, budget=lead.RunBudget(actual_token_limit=200_000)))
    assert view.status == "complete"
    assert received == ["Assignment: market", "Assignment: decision"]


@pytest.mark.parametrize("grant", ["none", "explicit", "batch", "batch_without_grant", "later"])
def test_daily_handoff_requires_grant_even_after_the_analyst_finished(sandbox, monkeypatch, grant):
    build = lead._build_desk_registry

    def registry(names, *, policy):
        tools = build(names, policy=policy)
        tools.register(MarketDataTool(roots=policy.file_roots))
        return tools

    monkeypatch.setattr(lead, "_build_desk_registry", registry)

    def replay(arguments):
        symbol, = arguments["codes"]
        return json.dumps({
            symbol: [{"trade_date": day, "available_at": f"{day}T20:00:00+00:00", "close": price}
                     for day, price in [("2026-10-05", 100), ("2026-10-06", 105)]],
            "_provenance": {symbol: {"source": "sina", "quote_currency": "USD", "adjustment": "raw"}},
        })

    book = replace(_playbook(_step("market"), _step("review", after=("market",))),
                   identity_request="Review AAPL.US.", goal="Review AAPL.US.")
    seen = {}

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                if grant.startswith("batch"):
                    return _call("delegate", steps=["market", "review"], share_daily_closes=grant == "batch")
                return _call("delegate", steps=["market"])
            if "review" not in seen:
                return _call("delegate", steps=["review"], shared_evidence=["E1"] if grant == "explicit" else [],
                             share_daily_closes=grant == "later")
            return _answer("Review complete.")
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        step = payload["assignment"].split(": ")[-1]
        seen[step] = payload.get("shared_daily_closes")
        if step == "review" and grant == "batch":
            assert not payload["shared_evidence"]
            if not result:
                return _call("read_evidence", ids=["E1"])
            assert "unavailable to this agent" in result
        if step == "market" and not result:
            return _call("get_market_data", codes=["AAPL.US"], start_date="2026-10-05",
                         end_date="2026-10-06", interval="1D")
        if step == "market":
            assert result.startswith("[E1]"), result
        return _answer("Analysis complete.")

    _provider(monkeypatch, script)
    frozen = lead.FrozenReplay(_at(_AS_OF), {"get_market_data": replay}, frozenset({("sina", "1D")}))
    run_id = lead.start_desk_run(book, as_of=_AS_OF, budget=lead.RunBudget(), frozen=frozen)
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view.error
    assert seen["market"] is None
    if grant in {"explicit", "batch"}:
        assert "AAPL.US" in seen["review"] and "+5.0000%" in seen["review"]
    else:
        assert seen["review"] is None


@pytest.mark.parametrize("second_complete", [True, False])
def test_incomplete_blind_opening_recommends_one_fresh_group_before_review(sandbox, monkeypatch, second_complete):
    calls = []
    counts = {"up": 0, "down": 0}
    group = {"steps": ["up", "down"], "blind": True, "shared_evidence": []}

    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            result = _tool_message(messages)
            calls.append(json.loads(result.splitlines()[-1]) if result else {})
            if len(calls) == 1:
                return _call("delegate", **group)
            if len(calls) == 2:
                assert "retry_opening" in messages[-1]["content"]
                assert {t["function"]["name"] for t in tools} == {"delegate"}
                return replace(_call("delegate"), tool_calls=[
                    ToolCallRequest("new-opening", "delegate", calls[-1]["retry_opening"]),
                ])
            if len(calls) == 3 and second_complete:
                return _call("delegate", steps=["review"])
            return _answer("Report ready.")
        payload = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        step = payload["assignment"].split(": ")[-1]
        if step in counts:
            counts[step] += 1
            assert not payload["shared_evidence"] and "earlier_steps" not in payload
            if step == "up" and (counts[step] == 1 or not second_complete):
                return replace(_answer("Truncated"), finish_reason="length")
        return _answer("Research complete.")

    _provider(monkeypatch, script)
    book = _playbook(_step("up", blind="open"), _step("down", blind="open"), _step("review", after=("up", "down")))
    view = _await_finish(sandbox, lead.start_desk_run(book, as_of=None, budget=lead.RunBudget()))
    assert calls[1]["retry_opening"] == group and "next_batch" not in calls[1]
    assert counts == {"up": 2, "down": 2}
    assert "retry_opening" not in calls[2]
    if second_complete:
        assert calls[2]["next_batch"] == ["review"] and view.status == "complete"
    else:
        assert "next_batch" not in calls[2] and view.status == "partial"

@pytest.mark.parametrize("pool", [83_817, 80_000, 79_999])
def test_required_batch_can_use_slack_only_if_all_remaining_seats_fit(pool):
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=51_647))
    account = RunAccounting(lead.RunBudget(profile), ceiling=pool + 51_647 + 2 * 29_027,
                            lead_tokens=29_027, coordination_tokens=29_027)
    options = dict(remaining=4, factor=0.95, minimum=20_000)
    assert not account.reserve_steps(("optional",), **options)
    assert account.phase() == "research"
    shares = account.reserve_steps(("prices", "analysis"), report_on_shortfall=True, **options)
    if pool < 80_000:
        assert not shares and account.phase() == "report"
        return
    assert shares == {"prices": 20_000, "analysis": 20_000}
    second = 20_813 if pool == 83_817 else 20_000
    assert account.reserve_steps(("review", "chair"), remaining=2, factor=0.95,
                                 minimum=20_000, report_on_shortfall=True) == {"review": second, "chair": second}
    assert account._available_research() >= 2 * 29_027
    assert account._quote_output(report=True, input_tokens=1, output_tokens=60_000) == 51_646


def test_collector_rebalances_only_surplus_within_batch():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=50))
    account = RunAccounting(lead.RunBudget(profile), ceiling=400, lead_tokens=25, coordination_tokens=25)
    shares = account.reserve_steps(("fetch", "review"), remaining=3, factor=1, minimum=80,
                                   collectors=("fetch",), acquisition_fraction=0.5)
    assert shares == {"fetch": 110, "review": 90}
    assert account.reserve_steps(("future",), remaining=1, factor=1, minimum=80) == {"future": 100}
    assert not account.reserve_steps(("excess",), remaining=1, factor=1, minimum=1)


def test_user_graph_batches_before_and_after_a_sealed_group(sandbox, monkeypatch):
    book = replace(_playbook(
        _step("source"), _step("bull", blind="panel", after=("source",)),
        _step("bear", blind="panel", after=("source",)),
        _step("review", after=("bull", "bear")), _step("chair", after=("review",)),
    ), definition_id="user/review")
    batches = [(["source"], False), (["bull", "bear"], True), (["review", "chair"], False)]

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("Research complete.")
        if not batches:
            return _answer("Decision complete.")
        steps, blind = batches.pop(0)
        assert [tool["function"]["name"] for tool in tools] == ["delegate"]
        assert ", ".join(steps) in messages[-1]["content"]
        if blind:
            assert "blind=true, shared_evidence=[]" in messages[-1]["content"]
        return _call("delegate", steps=steps, blind=blind, shared_evidence=[])

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view.error
    assert not batches and not view.missing_steps


@pytest.mark.parametrize("tokens, expected_calls", [(10, 0), (100_000, 1)])
def test_node_override_controls_transport(sandbox, monkeypatch, tokens, expected_calls):
    calls = []

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            calls.append(messages)
            return _answer("Reviewed the supplied evidence.")
        if not _tool_message(messages):
            return _call("delegate", steps=["review"], blind=False)
        return _answer("Review complete.")

    _provider(monkeypatch, script)
    seat = replace(_step("review"), budget_override=Allocation(tokens=tokens), budget_node="review")
    run_id = lead.start_desk_run(_playbook(seat), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.subtasks
    assert len(calls) == expected_calls
