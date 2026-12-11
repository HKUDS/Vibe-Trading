"""Exercise Desk through the real agent and store with scripted provider replies."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from threading import Barrier, Event
from time import monotonic, sleep

import pytest

from src.agent.tools import BaseTool, ToolRegistry
from src.api import state
from src.desk import lead
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation
from src.desk.definitions import load_definition_document
from src.desk.frozen import _at
from src.desk.lead_budget import DeskModel, RunAccounting
from src.desk.playbook import Playbook, PlaybookStep, compile_playbook
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.providers.settings import ModelOptions, ProviderConfig
from src.swarm.store import SwarmStore
from src.tools.read_file_tool import ReadFileTool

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

    monkeypatch.setattr(lead, "build_swarm_registry", registry)
    return store


def _provider(monkeypatch, script):
    class Client:
        def __init__(self, *, snapshot, **kwargs):
            assert snapshot.options.max_retries == 0
            assert snapshot.options.langchain_max_tokens > 0

        def chat(self, messages, *, tools, timeout):
            return script(messages, tools or [])

        def close(self):
            pass

    monkeypatch.setattr(lead, "DeskModel", partial(DeskModel, provider=Client))


def _await_finish(store, run_id):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        events = store.read_events(run_id)
        if events and events[-1].type == "desk.finished":
            return lead.read_desk_run(run_id)
        sleep(0.02)
    pytest.fail(f"Desk run {run_id} did not finish")


def _tool_message(messages):
    return next((message["content"] for message in reversed(messages) if message["role"] == "tool"), None)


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
        assert not names & {"spawn_agent", "run_swarm", "bash", "remember"}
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
    assert view.missing_steps == ()
    assert all("independent child finding" not in prompt for prompt in child_prompts)
    assert all(sum(f"Assignment: {name}" in prompt for name in ("up", "down")) == 1 for prompt in child_prompts)
    assert [(session_id, event) for session_id, event, _ in session_events] == [
        ("isolated-session", "desk.started"), ("isolated-session", "desk.finished"),
    ]


def test_start_returns_before_model_and_cross_store_cancel_wins(sandbox, monkeypatch):
    started = Event()
    release = Event()

    def script(messages, tools):
        started.set()
        assert release.wait(4)
        return _answer("Late report must be hidden.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget())
    try:
        assert started.wait(4)
        assert lead.read_desk_run(run_id).status == "running"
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
        }
        return _call("get_stock_news")

    _provider(monkeypatch, script)
    frozen = lead.FrozenReplay(_at(_AS_OF), {"get_stock_news": replay})
    playbook = _playbook(_step("fixture", required=False))
    with pytest.raises(ValueError, match="match the frozen"):
        lead.start_desk_run(playbook, as_of="2026-10-05T20:00:00+00:00", budget=lead.RunBudget(), frozen=frozen)
    run_id = lead.start_desk_run(playbook, as_of=_AS_OF, budget=lead.RunBudget(), frozen=frozen)
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    assert view.unverified_count == 0
    assert len(view.evidence) == (0 if future else 1)
    assert live_calls == []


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


def test_run_guard_charges_all_settlements_and_fails_closed_on_unknown_usage():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=5_000))
    account = RunAccounting(lead.RunBudget(profile, actual_token_limit=10_000), ceiling=20_000)
    assert account.begin_request(report=False)
    assert account.begin_request(report=False)
    account.settle("lead", _reply_usage(_answer(""), 6_000).usage_metadata)
    account.end_request()
    assert account.phase() == "report"
    assert not account.begin_request(report=False)
    account.settle("child", None, no_response=True)
    assert account.phase() == "report"
    account.settle("lead", None)
    assert account.usage()["unavailable_requests"] == 1
    assert account.phase() == "stopped"
    assert not account.begin_request(report=True)
    account.settle("another-child", _reply_usage(_answer(""), 500).usage_metadata)
    account.end_request()
    account.close()
    assert account.usage()["total_tokens"] == 6_500


def test_child_reservations_admit_batch_atomically_and_hold_inflight_capacity():
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=50))
    account = RunAccounting(lead.RunBudget(profile), ceiling=250, lead_tokens=25)

    def reserve(*owners, remaining=2, minimum=80):
        return account.reserve_steps(owners, remaining=remaining, factor=1, minimum=minimum)

    assert not reserve("a", "b", "c")
    assert reserve("a", "b") == {"a": 87, "b": 87}
    assert not reserve("c")
    assert account.begin_request(owner="a", report=False)
    assert account.begin_request(owner="b", report=False)
    assert not account.begin_request(owner="b", report=False)
    assert not reserve("c", remaining=1, minimum=2)
    account.settle("a", _reply_usage(_answer(""), 70).usage_metadata)
    account.end_request()
    # Unspent tokens stay with that owner until the batch releases them.
    assert not reserve("c", remaining=1, minimum=2)
    assert account.begin_request(owner="a", report=False)
    account.settle("b", _reply_usage(_answer(""), 25).usage_metadata)
    account.end_request()
    account.settle("a", _reply_usage(_answer(""), 17).usage_metadata)
    account.end_request()
    assert not account.begin_request(owner="a", report=False)
    account.release_batch(("a", "b"))
    assert account.spent() == (112, 3)
    assert reserve("c", remaining=1, minimum=1) == {"c": 63}
    assert account.begin_request(owner="c", report=False)
    # A timed-out summary can settle after its worker returns. Keep the
    # reservation until that receipt and prevent any further submissions.
    account.release_batch(("c",))
    assert not reserve("d", remaining=1, minimum=1)
    account.settle("c", _reply_usage(_answer(""), 10).usage_metadata)
    account.end_request()
    assert not account.begin_request(owner="c", report=False)
    assert reserve("d", remaining=1, minimum=1) == {"d": 53}
    assert account.begin_request(report=True)
    account.end_request()
    account.close()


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
    capture.record_presentation("child", [{"role": "tool", "content": '{"_result_file":"ref"}'}])
    assert capture.presentations["child"] == {}
    capture.record_presentation("child", [{"role": "tool", "content": result}])
    assert capture.presentations["child"] == {public: {("series", 1)}}

    lead_read = _ReadEvidenceTool("lead", capture, lambda: False)
    page = json.loads(lead_read.execute(ids=[sealed]))
    assert page["next_offset"] > 0
    tail = json.loads(lead_read.execute(ids=[sealed], offset=page["next_offset"]))
    assert tail["next_offset"] is None
    assert page["evidence"][sealed] + tail["evidence"][sealed] == "sealed " * 2_000


def test_long_input_reaches_provider_under_actual_budget(sandbox, monkeypatch):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=1_000, seconds=160),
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
    assert view.status == "complete", view
    assert view.usage["stop_reason"] is None
    assert view.usage["total_tokens"] == 20


@pytest.mark.parametrize("defined,cap", [(100, 500), (500, 100)])
def test_actual_run_guard_stops_new_model_and_tool_calls(sandbox, monkeypatch, defined, cap):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=defined, seconds=160),
        report_reserve=Allocation(tokens=20, seconds=30),
    )
    requests = []

    def script(messages, tools):
        requests.append(tools)
        assert len(requests) == 1 and tools
        return _reply_usage(_call("delegate", steps=["review"]), 101)

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(_step("review")), as_of=None, budget=lead.RunBudget(profile, actual_token_limit=cap),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "failed", view
    assert len(requests) == 1
    assert not view.subtasks
    assert view.usage["total_tokens"] == 101
    assert view.usage["actual_token_limit"] == 100
    assert view.usage["stop_reason"] == "Desk run reached the actual token limit"


def test_first_turn_can_research_and_report_reserve_uses_actual_remaining(sandbox, monkeypatch):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=160_000, requests=4, seconds=160),
        report_reserve=Allocation(tokens=137_000, requests=1, seconds=30),
    )
    requests = []

    def script(messages, tools):
        requests.append(tools)
        if len(requests) == 1:
            assert {"delegate", "get_stock_news"} <= {schema["function"]["name"] for schema in tools}
            assert "Use delegate to complete all required steps" in messages[0]["content"]
            return _reply_usage(_call("get_stock_news"), 22_999)
        if len(requests) == 2:
            # The first receipt leaves the run just above the report reserve.
            assert tools
            assert "Wrap up outstanding work" in messages[-1]["content"]
            assert "[E1]" in _tool_message(messages)
            return _reply_usage(_call("delegate", steps=["review"]), 2)
        assert len(requests) == 3 and not tools
        assert "Write the final Markdown report" in messages[-1]["content"]
        assert any("[E1]" in message["content"] for message in messages if message.get("role") == "tool")
        return _answer("## Evidence gaps\n\nThe required review could not run.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    assert view.status == "partial", view
    assert view.report_markdown and "required review could not run" in view.report_markdown
    assert view.usage["total_tokens"] == 23_021
    assert view.error == "Research budget reached; delivered with the protected report reserve"
    assert view.missing_steps == ("review",)
    assert not view.subtasks


def test_delegation_result_is_delivered_when_child_overruns_its_share(sandbox, monkeypatch):
    profile = replace(
        DEFAULT_BUDGET_PROFILE, run=Allocation(tokens=200, seconds=160),
        report_reserve=Allocation(tokens=80, seconds=30),
    )

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _reply_usage(_answer("The delegated finding."), 110)
        if result := _tool_message(messages):
            assert "The delegated finding." in result
            assert not tools
            return _answer("## Findings\n\nThe step delivered its finding.")
        assert tools
        return _call("delegate", steps=["review"])

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(_step("review")), as_of=None, budget=lead.RunBudget(profile))
    view = _await_finish(sandbox, run_id)
    assert view.report_markdown
    assert view.status == "partial"
    assert view.missing_steps == ("review",)
    assert view.subtasks[0]["status"] == "partial"
    assert view.subtasks[0]["reason"] == "Desk step exceeded its allocated tokens"
    assert view.usage["total_tokens"] == 150
    assert view.error == "Research budget reached; delivered with the protected report reserve"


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
                return _reply_usage(_call("get_stock_news"), 71_000)
            if "opening independently" in next(message["content"] for message in messages if message["role"] == "user"):
                assert not tools
                assert "Write your final answer" in messages[-1]["content"]
            return _reply_usage(_answer("The role considered the available evidence."), 30_000)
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
            return _reply_usage(_answer("## Findings\n\nThe committee could not convene."), 12_000)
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
        assert view.usage["total_tokens"] == 638_000


def test_last_admitted_lead_turn_can_delegate_without_reopening_lead_research(sandbox, monkeypatch):
    profile = replace(DEFAULT_BUDGET_PROFILE, report_reserve=Allocation(tokens=10_000))

    def script(messages, tools):
        if not messages[0]["content"].startswith("You are the lead"):
            return _answer("The chair made a decision.")
        if _tool_message(messages) is None:
            return _reply_usage(LLMResponse(tool_calls=[
                ToolCallRequest("chair_at_boundary", "delegate", {"steps": ["chair"]}),
                ToolCallRequest("news_at_boundary", "get_stock_news", {}),
            ]), 16_000)
        assert not tools
        return _answer("## Findings\n\nThe chair delivered a decision.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(
        _playbook(replace(_step("chair"), role_id="builtin/chair_decision")),
        as_of=None, budget=lead.RunBudget(profile, actual_token_limit=100_000),
    )
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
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

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(playbook, as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)

    assert view.status == "complete", view
    assert view.missing_steps == ()
    assert [(child["step_id"], child["status"]) for child in view.subtasks][-2:] == [
        ("independent_review", "complete"), ("chair_decision", "complete"),
    ]
    assert len(schemas) == 10
    assert all("delegate" in tools for tools in schemas[:-1])
    assert schemas[-1] == set()
    assert view.usage["total_tokens"] == 183_333 + 6 * _USAGE["total_tokens"]


def test_mode_limits_child_tools_skills_and_compute(sandbox, monkeypatch):
    from src.tools import build_swarm_registry

    monkeypatch.setattr(lead, "build_swarm_registry", build_swarm_registry)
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
    from src.swarm.runtime import cancel_runs_for_session

    started, release = Event(), Event()

    def script(messages, tools):
        started.set()
        assert release.wait(5)
        return _answer("Desk response.")

    _provider(monkeypatch, script)
    run_id = lead.start_desk_run(_playbook(), as_of=None, budget=lead.RunBudget(), origin_session="primary")
    try:
        assert started.wait(4)
        assert cancel_runs_for_session("primary") == 0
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


def test_role_compute_runs_quantlib_and_binds_verified_receipt(sandbox, monkeypatch):
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.quantlib_tool import QuantlibCallTool

    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    registry.register(QuantlibCallTool(roots=policy.file_roots))
    monkeypatch.setattr(lead, "build_swarm_registry", lambda *_, **__: registry)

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


def test_role_backtest_reuses_frozen_inputs_and_returns_an_auditable_metric(sandbox, monkeypatch):
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.backtest_tool import BacktestTool
    from src.tools.write_file_tool import WriteFileTool

    symbol = "1000PEPE-USDT-PERP"
    config = {
        "source": "local", "codes": [symbol], "start_date": "2026-01-01", "end_date": "2026-02-09",
        "initial_cash": 10000,
    }
    strategy = """import pandas as pd

class SignalEngine:
    def generate(self, data_map):
        return {
            symbol: pd.Series([1 if i % 10 < 5 else -1 for i in range(len(frame))], index=frame.index)
            for symbol, frame in data_map.items()
        }
"""
    bars = [
        {"trade_date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "open": 100 + i,
         "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 100000}
        for i in range(40)
    ]

    class Bars(BaseTool):
        name = "get_market_data"

        def execute(self, **kwargs):
            return json.dumps({symbol: bars})

    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    for tool in (Bars(), BacktestTool(roots=policy.file_roots), WriteFileTool(roots=policy.file_roots)):
        registry.register(tool)
    monkeypatch.setattr(lead, "build_swarm_registry", lambda *_, **__: registry)

    def script(messages, tools):
        result = _tool_message(messages)
        if messages[0]["content"].startswith("You are the lead"):
            if result is None:
                return _call("delegate", steps=["backtest"])
            if not result.startswith("[E"):
                data = json.loads(result)["evidence"]
                if "Backtest trade count" in str(data):
                    return LLMResponse(tool_calls=[ToolCallRequest("read_metric", "read_evidence", {
                        "ids": [delegate["metric_id"]], "fields": ["trade_count"],
                    })], usage_metadata=_USAGE)
                assert delegate["metric_id"] in data
                return _answer(delegate["answer"])
            nested = json.loads(result.split("\n", 1)[1])["results"][0]
            delegate["metric_id"] = nested["evidence_ids"][-1]
            return _call("read_evidence", ids=[nested["answer_id"]])
        turn = sum(message["role"] == "tool" for message in messages)
        if turn == 0:
            return _call("get_market_data")
        marker, payload = result.split("\n", 1)
        assert marker.startswith("[E")
        if turn == 1:
            return LLMResponse(
                tool_calls=[ToolCallRequest("config", "write_file", {
                    "path": "config.json", "content": json.dumps(config),
                })], usage_metadata=_USAGE,
            )
        if turn == 2:
            return LLMResponse(
                tool_calls=[ToolCallRequest("strategy", "write_file", {
                    "path": "code/signal_engine.py", "content": strategy,
                })], usage_metadata=_USAGE,
            )
        if turn == 3:
            return _call("backtest", evidence_ids=["E1"])
        count = json.loads(payload)["metrics"]["trade_count"]
        assert count == 8
        delegate["answer"] = f"Backtest trade count was {count} {{{marker.strip('[]')}:trade_count}}."
        return _answer(delegate["answer"])

    delegate = {}
    _provider(monkeypatch, script)
    step = PlaybookStep("backtest", "builtin/strategy_backtest", "Backtest this fixture.", None, None, True, ())
    run_id = lead.start_desk_run(_playbook(step), as_of=None, budget=lead.RunBudget())
    view = _await_finish(sandbox, run_id)
    assert view.status == "complete", view
    backed = next(record for record in view.evidence if record.source == "backtest")
    assert backed.execution_receipt is not None
    assert backed.parent_evidence_ids == {"E1"}
    assert f"{backed.evidence_id} field trade_count" in view.report_markdown
