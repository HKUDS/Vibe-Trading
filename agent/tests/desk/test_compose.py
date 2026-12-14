"""Exercise actual Desk tool, definitions, API revision checks and compiled handoffs."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api_server
from src.desk import compose, entry
from src.desk.definitions import list_definition_ids, load_definition_document
from src.tools.swarm_tool import RunDeskTool


def _proposal():
    return {
        "title": "Allocation review",
        "seats": [
            {"id": "fund", "role": "fund_selection", "mode": "etf"},
            {"id": "risk", "role": "portfolio_risk", "mode": "drawdown"},
            {"id": "audit", "role": "independent_review", "after": ["risk"]},
            {"id": "chair", "role": "chair_decision", "after": ["fund", "audit"]},
        ],
        "sections": ["Evidence", "Vote"], "decision": "Vote",
    }


def test_agent_team_human_edits_and_revision_checked_relaunch(isolated):
    tool = RunDeskTool()
    library = json.loads(tool.execute(action="roles"))
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    cards = client.get("/api/desk/roles").json()
    assert "crypto_derivatives" in library["no_price_access"]
    assert "technical_analysis" not in library["no_price_access"]
    assert library["roles"] == {card["role_id"].split("/")[1]: [m["name"] for m in card["modes"]]
                                for card in cards["cards"]}
    assert library["lenses"] == cards["lenses"]
    receipt = json.loads(tool.execute(action="compose", prompt="Compare ETFs", proposal=_proposal()))
    assert receipt["status"] == "saved" and "run_id" not in receipt
    ref = receipt["preset_name"]
    assert receipt["editor_url"] == f"/desk/edit?id={ref}"
    first, _ = entry.prepare_desk_playbook(ref, {}, revision=1)
    assert [step.after for step in first.steps] == [(), (), ("risk",), ("fund", "audit")]
    assert first.steps[0].parallel_group == first.steps[1].parallel_group
    url = f"/api/desk/definitions/{ref}"
    doc = client.get(url).json()
    doc["variables"][0]["default"] = "Compare allocation risk"
    doc["playbook"]["stages"] = [["fund"], ["risk"], ["audit"], ["chair"]]
    assert client.put(url, json=doc).json()["revision"] == 2
    assert client.put(url, json=doc).status_code == 409
    with pytest.raises(entry.DeskRevisionConflict):
        entry.prepare_desk_playbook(ref, {}, revision=1)
    edited, _ = entry.prepare_desk_playbook(ref, {}, revision=2)
    assert edited.steps[1].after == ("fund",)
    assert edited.decision_sections == ("Vote",)
    assert "Compare allocation risk" in edited.goal
    assert "Compare ETFs" not in edited.goal


@pytest.mark.parametrize("seat", [
    {"decision": "Vote"}, {"role": "../../user/run"}, {"mode": "unavailable"}, {"after": ["chair"]}, {"id": "report"},
    {"tools": ["write_file"]}, {"custom_instructions": "x"}, {"lenses": ["../other"]},
    {"opponent": "audit"}, {"rounds": 3}, {"required": "false"}, {"id": "risk"},
])
def test_invalid_proposal_leaves_no_workflow(isolated, seat):
    before = list_definition_ids()
    proposal = _proposal()
    proposal["seats"][0].update(seat)
    result = json.loads(RunDeskTool().execute(action="compose", prompt="test", proposal=proposal))
    assert result["status"] == "error"
    assert list_definition_ids() == before


def test_compose_api_pair_and_debate_rounds(isolated):
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    proposal = _proposal()
    proposal["seats"][0].update(opponent="risk", rounds=2)
    response = client.post("/api/desk/compose", json={"prompt": "Make a decision", "proposal": proposal})
    assert response.status_code == 201
    doc = response.json()["definition"]
    compiled, _ = entry.prepare_desk_playbook(doc["definition_id"], {})
    assert [s.step_id for s in compiled.steps][:4] == ["fund", "risk", "fund_rebuttal", "risk_rebuttal"]
    assert compiled.steps[4].after == ("fund_rebuttal", "risk_rebuttal")
    proposal["seats"] = [{"id": "debate", "role": "bull_bear_debate", "rounds": 1}]
    other = compose.compose_desk("Debate", proposal=proposal)["definition"]
    assert other["definition_id"] != doc["definition_id"]
    assert len(entry.prepare_desk_playbook(other["definition_id"], {})[0].steps) == 2


def test_model_only_sees_redacted_task_and_no_tools(isolated, monkeypatch):
    from src.kernel.contracts import LLMResponse
    from src.providers.settings import ModelOptions, ProviderConfig

    token = "ghp_" + "A" * 36
    closed = []
    config = ProviderConfig("openai", "fixture", "openai_compatible", "", ModelOptions())
    monkeypatch.setattr(entry, "_validate_model_configuration", lambda: config)
    monkeypatch.setattr(compose, "ChatLLM", lambda **kwargs: SimpleNamespace(
        close=lambda: closed.append(True), options=kwargs["snapshot"].options,
    ))

    def submit(client, messages, *, tools, timeout, admit):
        assert tools is None and client.options.max_retries == 0
        assert token not in str(messages)
        system = messages[0]["content"]
        assert "technical_analysis" in system
        example = next(line for line in system.splitlines() if line.startswith("{"))
        plan = compose._Proposal.model_validate_json(example)
        assert plan.decision in plan.sections
        with pytest.raises(ValueError):
            admit(10**6, client.options.langchain_max_tokens)
        with pytest.raises(ValueError):
            admit(10, client.options.langchain_max_tokens + 1)
        admit(500, client.options.langchain_max_tokens)
        return LLMResponse(content=json.dumps(_proposal()), usage_metadata={
            "input_tokens": 111, "output_tokens": 22, "total_tokens": 133,
        })

    monkeypatch.setattr(compose, "_submit_bounded_chat", submit)
    result = json.loads(RunDeskTool().execute(action="compose", prompt=f"Compare funds {token}"))
    assert closed == [True]
    assert result["token_usage"]["total"] == 133
    assert token not in str(load_definition_document(result["preset_name"]))


def test_planning_failure_does_not_fall_back_to_a_template_or_write_a_file(isolated, monkeypatch):
    from src.kernel.contracts import LLMResponse
    from src.providers.settings import ModelOptions, ProviderConfig

    config = ProviderConfig("openai", "fixture", "openai_compatible", "", ModelOptions())
    monkeypatch.setattr(entry, "_validate_model_configuration", lambda: config)
    monkeypatch.setattr(compose, "ChatLLM", lambda **kwargs: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(compose, "_submit_bounded_chat", lambda *args, **kwargs: LLMResponse(
        content='{"seats": [', finish_reason="length",
    ))
    before = list_definition_ids()
    result = json.loads(RunDeskTool().execute(action="compose", prompt="Investment committee"))
    assert result["status"] == "error" and "truncated" in result["error"]
    assert list_definition_ids() == before


def test_repeated_compose_never_overwrites_an_existing_team(isolated, monkeypatch):
    monkeypatch.setattr(compose, "uuid4", lambda: SimpleNamespace(hex="f" * 32))
    first = compose.compose_desk("First task", proposal=_proposal())["definition"]
    with pytest.raises(FileExistsError):
        compose.compose_desk("Other task", proposal=_proposal())
    assert load_definition_document(first["definition_id"]) == first

def test_repeated_task_stays_complete_without_copying_report_contract_to_children(isolated):
    from dataclasses import replace

    from src.desk.lead import _specialist_objective

    task = "Compare ETFs.\nOnly use the supplied dates."
    ref = compose.compose_desk(task, proposal=_proposal())["definition"]["definition_id"]
    book, _ = entry.prepare_desk_playbook(ref, {}, revision=1)
    assert book.goal == task
    protocol = task + "\nReport sections and other role cards"
    wrapped = replace(book, final_report_instruction=protocol, goal=f"{protocol}\nObjective\n{task}")
    assert _specialist_objective(wrapped) == task
    extended = replace(wrapped, goal=wrapped.goal + "\nAlso consider tracking errors")
    assert _specialist_objective(extended) == extended.goal


def test_composed_team_preserves_author_and_locks_across_api_and_tool(isolated):
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    proposal = dict(_proposal(), deliver_by="risk", adaptive=True, locked=["fund"])
    response = client.post("/api/desk/compose", json={"prompt": "Fund review", "proposal": proposal})
    assert response.status_code == 201
    ref = response.json()["definition"]["definition_id"]
    book, _ = entry.prepare_desk_playbook(ref, {})
    assert book.adaptive and book.deliver_by == "risk" and book.locked == ("fund",)
    for bad in ({"locked": ["missing"]}, {"locked": ["risk", "risk"]}, {"deliver_by": "report"}, {"adaptive": "yes"}):
        output = json.loads(RunDeskTool().execute(action="compose", prompt="Review", proposal={**proposal, **bad}))
        assert output["status"] == "error", output


def test_concurrent_first_compositions_save_distinct_teams(isolated):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(4)

    def save(index):
        ready.wait(timeout=5)
        doc = compose.compose_desk(f"Task {index}", proposal=_proposal())["definition"]
        return doc["definition_id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        refs = list(pool.map(save, range(4)))
    assert len(set(refs)) == 4
    for index, ref in enumerate(refs):
        assert load_definition_document(ref)["variables"][0]["default"] == f"Task {index}"


def test_only_matching_automatic_workflows_skip_planning(isolated, monkeypatch):
    from src.providers.settings import ModelOptions, ProviderConfig

    config = ProviderConfig("openai", "fixture", "openai_compatible", "", ModelOptions())
    calls = []

    def generate(prompt, *_):
        calls.append(prompt)
        return _proposal(), {"total_tokens": 20}

    monkeypatch.setattr(compose, "_generate", generate)
    monkeypatch.setattr(entry, "_validate_model_configuration", lambda: config)
    api = TestClient(api_server.app, client=("127.0.0.1", 50000))
    first = compose.compose_desk("Stress -6% vs 4.94%")["definition"]
    ref = first["definition_id"]
    result = api.post("/api/desk/compose", json={"prompt": "Stress -8% vs 7.8%"}).json()
    assert result["reused_from"] == ref and result["usage"] is None
    new = result["definition"]
    assert new["definition_id"] != ref
    assert new["variables"][0]["default"] == "Stress -8% vs 7.8%"
    assert new["nodes"] == first["nodes"] and new["edges"] == first["edges"]
    book, _ = entry.prepare_desk_playbook(new["definition_id"], {})
    assert "7.8%" in book.goal and "4.94%" not in str(book)
    assert load_definition_document(ref) == first
    tool = json.loads(RunDeskTool().execute(action="compose", prompt="Stress -5% vs 6%"))
    assert tool["reused_from"] == ref and "token_usage" not in tool
    assert len(calls) == 1
    for request in ("Stress +8% vs 7.8%", "Stress -6% vs 4.94% in 2025", "Stress -6% vs 4.94% fixed"):
        assert "reused_from" not in compose.compose_desk(request)
    explicit = compose.compose_desk("Stress -6% vs 4.94%", proposal=_proposal())
    assert "reused_from" not in explicit
    assert len(calls) == 4
    first["display_name"] = "Human edit"
    assert api.put(f"/api/desk/definitions/{ref}", json=first).status_code == 200
    assert "reused_from" not in compose.compose_desk("Stress -6% vs 4.94%")
    assert len(calls) == 5
    original = compose.compose_desk("压力上限为4.94%，以年末为准")["definition"]
    assert compose.compose_desk("压力上限为4.80%，以年末为准")["reused_from"] == original["definition_id"]
    assert "reused_from" not in compose.compose_desk("压力上限为4.80%，以年初为准")


@pytest.mark.parametrize("change", ["execution", "title", "broken_index", "model", "deleted"])
def test_stale_or_task_specific_plan_recomposes(isolated, monkeypatch, change):
    from dataclasses import replace

    from src.providers.settings import ModelOptions, ProviderConfig

    config = ProviderConfig("openai", "fixture", "openai_compatible", "", ModelOptions())
    proposal = _proposal()
    if change == "execution":
        proposal["seats"][0]["execution"] = {"max_iterations": 7}
    if change == "title":
        proposal["title"] = "Loss at 8%"
    monkeypatch.setattr(compose, "_generate", lambda *_: (proposal, {"total_tokens": 50}))
    doc = compose.compose_desk("Shock 8%", snapshot=config)["definition"]
    path = compose.definitions._path(doc["definition_id"], roles=False)
    if change == "broken_index":
        path.with_name(".plan-index.json").write_text("{")
    if change == "model":
        config = replace(config, model="another")
    if change == "deleted":
        path.unlink()
    assert "reused_from" not in compose.compose_desk("Shock 9%", snapshot=config)


def test_delivery_options_round_trip_and_reject_impossible_research(isolated):
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    proposal = dict(_proposal(), deliver_by="chair", synthesis_only=True, supplied_only=True)
    response = client.post("/api/desk/compose", json={"prompt": "Vote from supplied facts", "proposal": proposal})
    assert response.status_code == 201
    book, _ = entry.prepare_desk_playbook(response.json()["definition"]["definition_id"], {})
    assert book.supplied_only and book.synthesis_only
    assert {s.step_id for s in book.steps if s.required} == {"audit", "risk", "fund"}
    for change in ({"deliver_by": None}, {"deliver_by": "fund"}, {"synthesis_only": 1},
                   {"supplied_only": "yes"}, {"seats": [{"id": "chair", "role": "chair_decision"}]}):
        with pytest.raises(ValueError):
            compose.compose_desk("Vote", proposal={**proposal, **change})


@pytest.mark.parametrize("first,expected", [(100, 2), (None, 1), (23000, 1)])
@pytest.mark.parametrize("bad", ["bad output", '{"title":"x","sections":["V"],"seats":[{"id":"a","role":"valuation","brief":true}]}'])
def test_single_json_repair_shares_budget_and_requires_known_usage(isolated, monkeypatch, first, expected, bad):
    from src.kernel.contracts import LLMResponse
    from src.providers.settings import ModelOptions, ProviderConfig

    config = ProviderConfig("openai", "fixture", "openai_compatible", "", ModelOptions())
    monkeypatch.setattr(compose, "ChatLLM", lambda **kwargs: SimpleNamespace(
        close=lambda: None, options=kwargs["snapshot"].options,
    ))
    sent = []

    def submit(client, messages, *, tools, timeout, admit):
        assert bad not in str(messages)
        admit(500, client.options.langchain_max_tokens)
        sent.append(timeout)
        n = first if len(sent) == 1 else 200
        return LLMResponse(content=bad if len(sent) == 1 else json.dumps(_proposal()),
                           usage_metadata={"input_tokens": n, "output_tokens": 10, "total_tokens": n + 10} if n else None)

    monkeypatch.setattr(compose, "_submit_bounded_chat", submit)
    if expected == 1:
        with pytest.raises(ValueError):
            compose.compose_desk("Review", snapshot=config)
    else:
        result = compose.compose_desk("Review", snapshot=config)
        assert result["usage"]["total_tokens"] == 320 and result["usage"]["calls"] == 2
        assert sent[1] <= sent[0]
    assert len(sent) == expected
