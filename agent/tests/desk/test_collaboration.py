"""Desk collaboration across real runtime turns using a scripted provider."""

from dataclasses import replace
import json

import pytest

from src.desk import lead
from .test_lead import _answer, _await_finish, _call, _playbook, _provider, _step, _tool_message, sandbox as sandbox


def _run(store, book):
    run_id = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget())
    return _await_finish(store, run_id)


def test_specialist_invites_and_routes_to_author(sandbox, monkeypatch):
    trace = []
    def script(messages, tools):
        system = messages[0]["content"]
        text = str(messages[1])
        trace.append((system[:52], text[:90], _tool_message(messages)))
        if system.startswith("Designated report author:"):
            assert "risk detail" in text and "reviewed finding" in text
            assert "workflow_changes" in text and "revise" in text
            return _answer("## Findings\nDelivered by review")
        if "Assignment: analyst" in text:
            if not _tool_message(messages):
                return _call("collaborate", action="invite", role="credit_analysis", question="Check covenants")
            reply = json.loads(_tool_message(messages))
            if reply["status"] == "complete":
                return _call("collaborate", action="revise", target="review", after=["analyst", reply["step"]])
            return _answer("Research conclusion")
        if "Check covenants" in text:
            return _answer("risk detail")
        assert "Assignment: review" in text and "risk detail" in text
        return _answer("reviewed finding")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("analyst"), _step("review", after=("analyst",))),
                   adaptive=True, deliver_by="review")
    view = _run(sandbox, book)
    events = sandbox.read_events(view.run_id)
    changes = [e.data["action"] for e in events if e.type == "desk.workflow.changed"]
    assert changes == ["invite", "revise"], (trace, view.error, view.subtasks)
    assert view.missing_steps == () and "Delivered by review" in view.report_markdown, (trace, view)
    assert len(book.steps) == 2 and len(view.subtasks) == 3


@pytest.mark.parametrize("control", ["locked", "fixed", "blind"])
def test_isolated_seats_do_not_get_collaboration(sandbox, monkeypatch, control):
    available = []
    def script(messages, tools):
        available.append(str(tools))
        return _answer("## Findings\nDone")
    _provider(monkeypatch, script)
    blind = "opening" if control == "blind" else None
    book = replace(_playbook(_step("a", blind=blind), _step("b", blind=blind)),
                   adaptive=control != "fixed", locked=("a","b") if control == "locked" else (), deliver_by="a")
    view = _run(sandbox, book)
    assert view.missing_steps == () and len(available) == 3, view
    assert all("collaborate" not in tools for tools in available)


def test_nested_followup_with_recovery_and_execution_settings(sandbox, monkeypatch):
    from src.desk.checkpoint import retry_run
    from src.desk.contracts import ExecutionSettings
    from src.tools.desk_runs_tool import desk_run_payload

    models = []
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated report author:"):
            raise ValueError("interrupted during final delivery")
        text = str(messages[1])
        if "Assignment: source" in text and "Test overlap" not in text:
            return _answer("Original fund selection")
        if "Assignment: analyst" in text:
            if not _tool_message(messages):
                return _call("collaborate", action="consult", target="source", question="Test overlap")
            assert "Peer follow-up" in _tool_message(messages)
            return _answer("Asset allocation summary")
        if "Test overlap" in text:
            assert "Original fund selection" in text
            if not _tool_message(messages):
                return _call("collaborate", action="invite", role="portfolio_risk", question="Inspect volatility")
            assert "additional risk" in _tool_message(messages)
            return _answer("Peer follow-up")
        assert "Inspect volatility" in text
        return _answer("additional risk")

    source = replace(_step("source"), execution=ExecutionSettings(model_name="fund-model"))
    book = replace(_playbook(source, _step("analyst", after=("source",))),
                   adaptive=True, deliver_by="source")
    _provider(monkeypatch, script, models=models)
    view = _run(sandbox, book)
    result = desk_run_payload(view, sandbox)
    assert [change["action"] for change in result["workflow_changes"]] == ["consult", "invite"]
    assert result["deliver_by"] == "source" and not view.missing_steps
    assert len(view.subtasks) == 4 and all(t["status"] == "complete" for t in view.subtasks), view
    assert models.count("fund-model") >= 3
    calls = []

    def finish(messages, tools):
        calls.append(messages[0]["content"])
        assert "additional risk" in str(messages)
        return _answer("## Findings\nRestored")
    _provider(monkeypatch, finish)
    recovered = _await_finish(sandbox, retry_run(sandbox, view.run_id, resume=True))
    assert len(calls) == 1 and calls[0].startswith("Designated report author:"), recovered
    assert all(t.get("reused_from") for t in recovered.subtasks) and len(recovered.subtasks) == 4
    assert "Restored" in recovered.report_markdown


def test_concurrent_consultations_preserve_both_graph_updates(sandbox, monkeypatch):
    from threading import Barrier

    barrier = Barrier(2)
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated report author:"):
            return _answer("## Findings\nDone")
        if "Assignment:" in str(messages[1]) and not _tool_message(messages):
            barrier.wait(timeout=3)
            return _call("collaborate", action="invite", role="equity_research", question="Check valuation")
        return _answer("Equity findings")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("left"), _step("right")), adaptive=True, deliver_by="right")
    view = _run(sandbox, book)
    assert len(view.subtasks) == 4 and all(t["status"] == "complete" for t in view.subtasks), view
    plan = json.loads((sandbox.run_dir(view.run_id) / "checkpoint.json").read_text())["payload"]["playbook"]
    assert {s["requested_by"] for s in plan["steps"] if s["requested_by"]} == {"left", "right"}
    assert all(len(s["after"]) == 1 for s in plan["steps"] if not s["requested_by"])


@pytest.mark.parametrize("request_args", [
    dict(action="revise", target="review", after=["fixed", "review"]),
    dict(action="revise", target="review", after=["unknown"]),
    dict(action="revise", target="review", after=[]),
    dict(action="revise", target="fixed", after=[]),
    dict(action="revise", target="analyst", after=[]),
    dict(action="consult", target="fixed", question="Check margins"),
    dict(action="invite", role="credit_analysis", question="Check margins", evidence_ids=["E999"]),
    dict(action="invite", role="unauthorized", question="Check margins"),
])
def test_reject_invalid_edits_and_nonvisible_evidence(sandbox, monkeypatch, request_args):
    answers = []
    def script(messages, tools):
        if "Assignment: analyst" in str(messages[1]) and not messages[0]["content"].startswith("Designated"):
            if not _tool_message(messages):
                return _call("collaborate", **request_args)
            answers.append(json.loads(_tool_message(messages)))
        return _answer("## Findings\nDone")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("fixed"), _step("analyst"), _step("review", after=("fixed", "analyst"))),
                   adaptive=True, deliver_by="review", locked=("fixed",))
    view = _run(sandbox, book)
    assert answers and answers[0]["status"] == "error"
    assert not any(e.type == "desk.workflow.changed" for e in sandbox.read_events(view.run_id))
    assert not view.missing_steps


def test_insufficient_step_budget_cannot_spend_report_reserve(sandbox, monkeypatch):
    errors = []
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated report author:"):
            return _answer("## Findings\nDelivered")
        if not _tool_message(messages):
            return _call("collaborate", action="invite", role="credit_analysis", question="Review debt")
        errors.append(_tool_message(messages))
        return _answer("Done")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("credit")), adaptive=True, deliver_by="credit")
    rid = lead.start_desk_run(book, as_of=None, budget=lead.RunBudget(actual_token_limit=105000))
    view = _await_finish(sandbox, rid)
    assert errors and "Insufficient research budget" in errors[0], view
    assert len(view.subtasks) == 1 and "Delivered" in view.report_markdown


def test_analyst_shares_only_selected_observation_with_new_specialist(sandbox, monkeypatch):
    reads = []
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated"):
            return _answer("## Findings\nReview complete")
        text = str(messages[1])
        outcome = _tool_message(messages)
        if "Assignment: source" in text:
            if not outcome:
                return _call("get_stock_news")
            if "consult_" not in outcome:
                return _call("collaborate", action="invite", role="equity_research",
                             question="Check the reported close", evidence_ids=["E1"])
            assert "analyst confirmed" in outcome
            return _answer("Confirmed the source")
        if not outcome:
            assert "Check the reported close" in text and "E1" in text
            return _call("read_evidence", ids=["E1"], fields=["close"])
        reads.append(json.loads(outcome)["evidence"])
        return _answer("analyst confirmed")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("source")), adaptive=True, deliver_by="source")
    view = _run(sandbox, book)
    assert reads == [{"E1": {"close": 42}}], view
    assert not view.missing_steps and all(row["status"] == "complete" for row in view.subtasks)
    child = next(t for t in view.subtasks if t.get("requested_by"))
    assert "E1" in child["inherited_evidence_ids"]


def test_adaptive_lead_recomputes_ready_steps_after_worker_revision(sandbox, monkeypatch):
    order = []
    def script(messages, tools):
        if messages[0]["content"].startswith("You are the lead"):
            if not order:
                return _call("delegate", steps=["issuer"])
            if len(order) == 1:
                return _call("delegate", steps=["review", "decision"])
            return _answer("## Findings\nLead conclusion")
        text = str(messages[1])
        if "Assignment: issuer" in text:
            if not _tool_message(messages):
                return _call("collaborate", action="revise", target="decision", after=["issuer", "review"])
            assert json.loads(_tool_message(messages))["status"] == "ok"
            order.append("issuer")
        elif "Assignment: review" in text:
            order.append("review")
        else:
            assert "review finding" in text
            order.append("decision")
        return _answer(f"{order[-1]} finding")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("issuer"), _step("review", after=("issuer",)),
                             _step("decision", after=("issuer",))), definition_id="user/team", adaptive=True)
    view = _run(sandbox, book)
    assert order == ["issuer", "review", "decision"] and not view.missing_steps, view
    assert "Lead conclusion" in view.report_markdown


def test_consultation_receipt_reaches_review_but_peer_numbers_stay_unverified(sandbox, monkeypatch):
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated"):
            return _answer("## Findings\nCredit opinion [E1]. Hypothetical spread 2.75% [E1].")
        text = str(messages[1])
        if "Assignment: issuer" in text:
            if not _tool_message(messages):
                return _call("collaborate", action="invite", role="credit_analysis", question="Check spread")
            return _answer("Issuer summary")
        if "Assignment: review" in text:
            assert "upstream_consultations" in text and "credit_analysis" in text
            assert "2.75" not in text
            return _answer("Review complete")
        return _answer("An analyst estimates 2.75%")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("issuer"), _step("review", after=("issuer",))),
                   adaptive=True, deliver_by="review")
    view = _run(sandbox, book)
    assert not view.missing_steps, view
    assert view.unverified_count == 1 and "Unverified — 2.75%" in view.report_markdown, view.report_markdown
    assert "Unverified — `[E1]`" not in view.report_markdown


@pytest.mark.parametrize("denied", ["collaborate", "delegate"])
def test_host_policy_applies_to_authored_workflows(sandbox, monkeypatch, denied):
    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", denied)
    calls = []

    def script(messages, tools):
        calls.append(str(tools))
        return _answer("## Findings\nDelivered")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("credit")), adaptive=True, deliver_by="credit")
    view = _run(sandbox, book)
    if denied == "delegate":
        assert not calls and view.status == "failed" and "denied" in view.error
    else:
        assert len(calls) == 2 and all("collaborate" not in tools for tools in calls)


def test_optional_blind_peer_preserved_for_required_author(sandbox, monkeypatch):
    _provider(monkeypatch, lambda messages, tools: _answer("## Findings\nComplete"))
    book = replace(_playbook(_step("bull", blind="pair"), _step("bear", blind="pair", required=False)),
                   adaptive=True, deliver_by="bull")
    view = _run(sandbox, book)
    assert len(view.subtasks) == 2 and all(t["blind"] for t in view.subtasks), view.error


def test_decimal_checks_reach_author_without_becoming_observations(sandbox, monkeypatch):
    def script(messages, tools):
        if messages[0]["content"].startswith("Designated report author:"):
            body = json.loads(messages[1]["content"].split("\n", 1)[1])
            note = body["evidence"][0]
            assert note["tool"] == "delegate_reply"
            assert note["arithmetic_checks"][0]["result"] == "0.0488"
            return _answer("## Findings\nLoss within limit.")
        return _answer("CHECK loss = 1 - (0.98 * 0.94 + 0.5 * 0.06)\nReview required.")

    _provider(monkeypatch, script)
    view = _run(sandbox, replace(_playbook(_step("risk")), adaptive=True, deliver_by="risk"))
    assert "Loss within limit" in (view.report_markdown or ""), view.error
    assert view.derived_count == 0


def test_bound_check_language_and_never_evaluate_a_cut_line():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from src.desk.arithmetic import check_handoff
    from src.desk.evidence_capture import evidence_catalog

    for expr in ("1/0", "2**8", "1 // 3", "open(2)", "(1,2)", "()", "1e4", "+1" * 44):
        assert check_handoff("CHECK test = " + expr)[0]["result"] == "invalid"
    assert check_handoff("CHECK net = (0.1 + 0.2) - 0.30")[0]["result"] == "0.00"
    checks = check_handoff("CHECK net Z = 4+7-2\r\nCHECK (1-0.04)*(1-0.08)-1+0.5*0.08")
    assert [(c["name"], c["result"]) for c in checks] == [("net Z", "9"), ("expr_2", "-0.0768")]
    prefix = "CHECK x = 1+2"
    record = SimpleNamespace(source="delegate_reply", subject="risk", value=prefix + "*9",
                             observed_at=datetime.now(timezone.utc))
    assert "arithmetic_checks" not in evidence_catalog({"E1": record}, reply_chars=len(prefix))[0]
    assert evidence_catalog({"E1": record}, reply_chars=100)[0]["arithmetic_checks"][0]["result"] == "19"
    record.source = "read_url"
    assert "arithmetic_checks" not in evidence_catalog({"E1": record}, reply_chars=100)[0]


def test_scoped_scenarios_are_analysis_and_compare_before_rounding():
    from src.desk.arithmetic import research_state

    note = ("SCENARIO debt | USD | Q1 | E1,E2 | 10/3 | 3.3333 | <= 3.3333\n"
            "OPEN Need next quarter\nDISPUTE Different unit\nREJECTED Stale quarter")
    state = research_state(note, {"E1"})
    assert state["scenario"]["unresolved_refs"] == ["E2"]
    assert state["scenario"]["passes"] == [False, True] and state["scenario"]["flips"]
    assert len(state["issues"]) == 3
    for bad in ("1/0", "2**5", "__import__('os')", "NaN", "1+" * 120 + "1"):
        assert "error" in research_state(note.replace("10/3", bad), set())["scenario"]


def test_report_only_chair_has_no_phantom_research_or_external_tools(sandbox, monkeypatch):
    from src.tools.desk_runs_tool import desk_run_payload

    calls = []

    def script(messages, tools):
        calls.append(messages[0]["content"])
        assert "search_symbol" not in str(tools) and "get_stock_news" not in str(tools)
        if calls[-1].startswith("Designated report author:"):
            body = json.loads(messages[1]["content"].split("\n", 1)[1])
            assert set(body["findings"]) == {"analyst"}
            assert body["evidence"][0]["analysis"]["scenario"]["passes"] == [True, False]
            return _answer("## Findings\nDo not approve.")
        return _answer("SCENARIO cost | USD | Q1 | given | 9+1 | 9+2 | <= 10")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("analyst", required=False), _step("chair", after=("analyst",))),
                   deliver_by="chair", synthesis_only=True, supplied_only=True)
    view = _run(sandbox, book)
    result = desk_run_payload(view, sandbox)
    assert result["synthesis_only"] and result["supplied_only"]
    assert len(calls) == 2 and len(view.subtasks) == 1 and view.status == "complete", view
    assert not view.missing_steps and view.derived_count == 0


def test_independent_brief_consultation_omits_previous_conclusion_and_tools(sandbox, monkeypatch):
    from src.tools.desk_runs_tool import desk_run_payload

    def script(messages, tools):
        if messages[0]["content"].startswith("Designated report author:"):
            return _answer("## Findings\nReviewed")
        body = json.loads(messages[1]["content"])
        if body.get("follow_up_for"):
            assert not tools and "private opinion" not in str(messages)
            return _answer("Fresh calculation")
        if body["seat_id"] == "source":
            return _answer("private opinion")
        if not _tool_message(messages):
            return _call("collaborate", action="consult", target="source", question="Recalculate",
                         brief=True, independent=True)
        assert "Fresh calculation" in _tool_message(messages)
        return _answer("Considered")

    _provider(monkeypatch, script)
    book = replace(_playbook(_step("source"), _step("review", after=("source",))),
                   adaptive=True, deliver_by="review", supplied_only=True)
    view = _run(sandbox, book)
    change, = desk_run_payload(view, sandbox)["workflow_changes"]
    assert change["brief"] and change["independent"]
    assert view.status == "complete" and len(view.subtasks) == 3 and view.usage["requests"] == 5, view
    assert all(task["status"] == "complete" for task in view.subtasks)


def test_bounded_payoff_and_risk_expressions():
    from src.desk.arithmetic import check_handoff, research_state

    note = ("SCENARIO payoff | USD | expiry | given | max(0,100-92)-max(0,90-92)-(7-3) | "
            "max(0,100-99)-max(0,90-99)-(7-3) | >= 0")
    pair = research_state(note, set())["scenario"]
    assert (pair["base"], pair["changed"], pair["passes"]) == ("4", "-3", [True, False])
    assert check_handoff("CHECK risk = min(4,sqrt(9))")[0]["result"] == "3"
    assert check_handoff("CHECK portfolio = sqrt(3^2+4^2)")[0]["result"] == "5"
    assert check_handoff("CHECK low = min(2,1,-3)")[0]["result"] == "-3"
    for expr in ("sqrt(-1)", "sqrt(4,2)", "min(1)", "min((1,2),2)", "max(0)", "2^8", "2^2^2", "sqrt.__call__(4)", "sum(1,2)"):
        assert check_handoff("CHECK bad = " + expr)[0]["result"] == "invalid"


def test_discount_period_and_geometric_mean_are_bounded():
    from src.desk.arithmetic import check_handoff

    from decimal import Decimal

    assert Decimal(check_handoff("CHECK pv = 133.1/(1+0.1)^3")[0]["result"]) == 100
    assert Decimal(check_handoff("CHECK cagr = ((1.44*0.81)^(1/2)-1)*100")[0]["result"]) == 8
    for expr in ("2^4", "2^0.500000000000000000001", "4^(2/4)", "2^(2+1)", "2**-1"):
        assert check_handoff("CHECK bad = " + expr)[0]["result"] == "invalid"


def test_paired_percentage_conflict_suspends_comparison_without_guessing():
    from src.desk.arithmetic import research_state

    line = "SCENARIO margin | percent | FY | given | 60/400 | 60/350 | >= 16\n"
    prose = "Base = 15.0000% and changed = 17.1429%"
    conflict = research_state(line + prose, set())["scenario"]
    assert conflict["passes"] is None and conflict["flips"] is None and conflict["warning"]
    assert research_state(line + "15.0000%", set())["scenario"]["passes"] == [False, False]
    correct = line.replace("60/", "6000/")
    assert research_state(correct + prose, set())["scenario"]["passes"] == [False, True]
    assert research_state(line.replace("percent", "bp") + prose, set())["scenario"]["passes"] == [False, False]
