"""Exercise Desk admission through the real SDK serialization boundary."""

import json
from dataclasses import replace
from threading import Event

import httpx
import pytest

from src.config.accessor import get_env_config
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation
from src.desk.lead_budget import DeskModel, RunAccounting, RunBudget
from src.desk.model_client import _InputCalibration
from src.product.tool_policy import ToolPolicy
from src.providers import request_guards
from src.providers.settings import ModelOptions, ProviderConfig
from src.session.request import SummaryUnavailable
from src.run_store.node import NodeStop


@pytest.mark.parametrize("mode", ["research", "summary", "report"])
@pytest.mark.parametrize("fits", [True, False])
def test_exact_wire_body_is_journaled_before_transport(monkeypatch, mode, fits):
    report = mode == "report"
    profile = replace(DEFAULT_BUDGET_PROFILE, run=Allocation(requests=1),
                      report_reserve=Allocation(requests=int(report)))
    ceiling = 8_000 if fits else 600
    account = RunAccounting(RunBudget(profile), ceiling, report_tokens=ceiling if report else 0)
    journal = []
    account.persist_to(journal.append)
    bodies = []

    def handle(request):
        body = request.content
        bodies.append(body)
        assert json.loads(body)["max_completion_tokens"] == 64
        assert "研究" in body.decode("utf-8")
        pending, = journal[-1]["request_ledger"].values()
        assert pending["status"] == "pending"
        assert pending["phase"] == ("report" if report else "research")
        assert pending["request_bytes"] == len(body)
        assert pending["input_upper_bound"] == len(body) + 379
        assert pending["calibration_id"] == "fixture"
        return httpx.Response(200, json={
            "object": "chat.completion", "id": "fixture", "model": "gpt-4o-mini",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20},
        })

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(request_guards, "_build_http_clients", lambda: (
        httpx.Client(transport=transport), httpx.AsyncClient(transport=transport),
    ))
    snapshot = ProviderConfig("openai", "gpt-4o-mini", "openai_compatible", "https://test.invalid/v1",
                              ModelOptions(vibe_trading_disable_http_proxy=True), "sk-fixture")
    model = DeskModel(
        ToolPolicy.from_config(get_env_config()), snapshot, account, "lead", Allocation(), 64,
        NodeStop(Event(), 15), lambda usage: None, evidence_label=lambda call_id: None,
        input_calibration=_InputCalibration(379, "fixture"), final_instructions="Report the findings.",
    )
    messages = [{"role": "user", "content": "研究" * 90}]
    if not fits and mode == "summary":
        with pytest.raises(SummaryUnavailable):
            model.chat(messages)
    else:
        result = model.chat(messages) if mode == "summary" else model.stream_chat(messages)
        assert result.content == ("done" if fits else None)
    assert len(bodies) == int(fits)
    assert account.usage()["requests"] == int(fits)
    assert account.usage()["total_tokens"] == (20 if fits else 0)


def test_report_resizes_unsent_output_to_fit_wire_budget(monkeypatch):
    """Preserve the evidence, admit one smaller report and account for it once."""
    profile = replace(DEFAULT_BUDGET_PROFILE, run=Allocation(requests=1),
                      report_reserve=Allocation(requests=1))
    account = RunAccounting(RunBudget(profile), 3_000, report_tokens=3_000)
    sent = []

    def handle(request):
        body = json.loads(request.content)
        cap = body["max_completion_tokens"]
        assert 0 < cap < 2_000
        assert len(request.content) + 379 + cap <= account.ceiling
        assert body["messages"][0]["content"] == evidence
        sent.append(cap)
        return httpx.Response(200, json={
            "object": "chat.completion", "id": "fixture", "model": "gpt-4o-mini",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 350, "completion_tokens": 3, "total_tokens": 353},
        })

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(request_guards, "_build_http_clients", lambda: (
        httpx.Client(transport=transport), httpx.AsyncClient(transport=transport),
    ))
    snapshot = ProviderConfig("openai", "gpt-4o-mini", "openai_compatible", "https://test.invalid/v1",
                              ModelOptions(vibe_trading_disable_http_proxy=True), "sk-fixture")
    model = DeskModel(
        ToolPolicy.from_config(get_env_config()), snapshot, account, "lead", Allocation(), 2_000,
        NodeStop(Event(), 15), lambda usage: None, evidence_label=lambda call_id: None,
        input_calibration=_InputCalibration(379, "fixture"), final_instructions="Report the findings.",
    )
    evidence = "原始记录" * 100
    assert model.stream_chat([{"role": "user", "content": evidence}]).content == "done"
    assert model.used_report_reserve
    receipt, = account.usage()["request_ledger"].values()
    assert sent == [receipt["max_tokens"]]
    assert account.spent() == (353, 1)


def test_receipt_with_input_overrun_stops_even_when_total_fits():
    account = RunAccounting(RunBudget(), 1_000, report_tokens=0)
    ticket = account.begin_request(report=False, input_tokens=15, output_tokens=30,
                                   request_bytes=20, calibration=_InputCalibration(0))
    assert ticket is not None
    account.settle(ticket, {"input_tokens": 21, "output_tokens": 1, "total_tokens": 22})
    assert account.spent() == (22, 1)
    assert account.phase() == "stopped"
    assert account.begin_request(report=False, input_tokens=15, output_tokens=30,
                                 request_bytes=20, calibration=_InputCalibration(0)) is None


def test_report_keeps_short_source_data_ahead_of_longer_commentary():
    account = RunAccounting(RunBudget(), 20_000, report_tokens=2_000)
    snapshot = ProviderConfig("openai", "gpt-4o-mini", "openai_compatible", "https://test.invalid/v1",
                              ModelOptions(), "sk-fixture")
    contract = "Cite the observed fields. " * 60
    model = DeskModel(
        ToolPolicy.from_config(get_env_config()), snapshot, account, "lead", Allocation(), 1_000,
        NodeStop(Event(), 15), lambda usage: None, evidence_label=lambda call_id: None,
        input_calibration=_InputCalibration(379, "fixture"), final_instructions=contract,
    )
    bars = json.dumps({"prices": [{"close": "23.70"}, {"close": "24.50"}]})
    messages = [
        {"role": "system", "content": "Start by assigning work."},
        {"role": "user", "content": "Review the evidence."},
        {"role": "tool", "tool_call_id": "early", "content": bars},
        {"role": "tool", "tool_call_id": "later", "content": "Narrative " * 500},
    ]
    closing = model._closing_messages(messages, report=True)
    assert contract in closing[0]["content"] and contract not in closing[-1]["content"]
    assert closing[2] == messages[2]
    assert closing[3]["tool_call_id"] == "later" and "omitted" in closing[3]["content"]
    assert model._estimate(closing, None)[1] <= 1_000
    assert "Narrative" in messages[3]["content"]
