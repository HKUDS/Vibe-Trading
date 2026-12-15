"""Explicit caps survive compilation and govern actual wire admission."""

import pytest
from pydantic import TypeAdapter

from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation
from src.desk.definitions import load_definition_document
from src.desk.entry import resolve_desk_definition
from src.desk.lead_budget import RunAccounting, RunBudget
from src.desk.model_client import _InputCalibration
from src.desk.playbook import Playbook, compile_playbook
from src.desk.runner import run_profile


def test_node_caps_survive_compilation_and_older_plans_still_load():
    document = load_definition_document(resolve_desk_definition("equity_research_team"))
    nodes = document["nodes"]
    next(n for n in nodes if n["node_id"] == "macro")["budget_override"] = {"tokens": 10}
    next(n for n in nodes if n["kind"] == "report")["budget_override"] = {"requests": 2}
    plan = compile_playbook(document, {"market": "DEMO", "goal": "Compare"}, "en")
    assert next(s for s in plan.steps if s.step_id == "macro").budget_override == Allocation(tokens=10)
    assert plan.lead_budget_override == Allocation(requests=2)
    adapter = TypeAdapter(Playbook)
    raw = adapter.dump_python(plan, mode="json")
    assert adapter.validate_python(raw) == plan
    del raw["lead_budget_override"]
    for step in raw["steps"]:
        del step["budget_override"], step["budget_node"]
    old = adapter.validate_python(raw)
    assert old.lead_budget_override is None and all(s.budget_override is None for s in old.steps)
    next(n for n in nodes if n["kind"] == "collect")["budget_override"] = {"tokens": 1}
    with pytest.raises(ValueError, match="Collect"):
        compile_playbook(document, {"market": "DEMO", "goal": "Compare"}, "en")


@pytest.mark.parametrize("field", ["tokens", "requests", "seconds"])
def test_report_reserve_is_protected(field):
    profile = DEFAULT_BUDGET_PROFILE
    with pytest.raises(ValueError, match=field):
        run_profile(profile, Allocation(**{field: 0}))
    assert run_profile(profile, profile.report_reserve).run == profile.report_reserve


def _begin(account, owner, size=20):
    return account.begin_request(report=False, owner=owner, input_tokens=5, output_tokens=10,
                                 request_bytes=size, calibration=_InputCalibration(2))


def test_seats_and_retries_share_pending_and_settled_caps(monkeypatch):
    account = RunAccounting(RunBudget(), 100_000)
    owners = ("bull", "bear", "retry", "other")
    assert account.reserve_steps(owners, remaining=4, factor=1, minimum=1)
    cap = Allocation(tokens=63, requests=2, seconds=10)
    monkeypatch.setattr("src.desk.lead_budget.monotonic", lambda: 10)
    for owner in owners[:2]:
        assert account.bind_node(owner, "debate", cap) == 20
    assert _begin(account, "bull", 52) is None
    ticket = _begin(account, "bull")
    assert ticket and _begin(account, "bear") is None
    account.settle(ticket, {"input_tokens": 5, "output_tokens": 10, "total_tokens": 15})
    monkeypatch.setattr("src.desk.lead_budget.monotonic", lambda: 15)
    assert account.bind_node("retry", "debate", cap) == 20
    second = _begin(account, "retry")
    assert second and _begin(account, "bear", 5) is None
    account.settle(second, None, no_response=True)
    assert _begin(account, "bear", 5) is None
    assert _begin(account, "other") is not None
    account.bind_node("lead", "@report", Allocation(seconds=2))
    monkeypatch.setattr("src.desk.lead_budget.monotonic", lambda: 17)
    assert _begin(account, "lead") is None


def test_designated_author_keeps_both_role_and_report_limits():
    account = RunAccounting(RunBudget(), 100_000)
    assert account.reserve_steps(("writer",), remaining=1, factor=1, minimum=1)
    cap = Allocation(requests=1)
    account.bind_node("writer", "author", cap)
    request = _begin(account, "writer")
    assert request
    account.settle(request, None, no_response=True)
    account.bind_node("lead", "@report", Allocation(requests=3))
    account.bind_node("lead", "author", cap)
    assert _begin(account, "lead") is None
