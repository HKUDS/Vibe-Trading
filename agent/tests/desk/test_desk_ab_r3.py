"""Exercise common coverage, resume and request accounting through Desk A/B."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest

from .scripted_wire import ScriptedWire

from evals.desk_ab import live, single
from src.desk.model_client import _InputCalibration

from evals.desk_ab.accounting import _desk_usage
from evals.desk_ab.binding import provider_binding
from evals.desk_ab.gate import evaluate
from evals.desk_ab.judge_pack import score_reports
from evals.desk_ab.recompute import _required_steps, coverage, report_instruction
from evals.desk_ab.run_arms import ARM_CHOICES, UsageMeter, UnsettledUsage, run_wave
from evals.desk_ab.snapshot import _read, _write, freeze, load_plan, read_snapshot
from src.config.accessor import reset_env_config
from src.desk import lead, lead_budget
from src.desk.contracts import DEFAULT_BUDGET_PROFILE
from src.desk.lead_budget import DeskModel, RunAccounting, RunBudget
from src.kernel.contracts import LLMResponse
from src.run_store.models import RunStatus, SwarmRun

from .test_desk_ab import _blind_scores, _fixture_evidence, _sample_filing
from .test_desk_ab import expanded_equity as expanded_equity
from .test_desk_ab import experiment as experiment
from .test_desk_ab_r5 import _provider


@pytest.mark.parametrize("words", [99, 100])
def test_shared_coverage_requires_at_least_200_character_equivalents(experiment, words):
    root, cases = experiment
    case = next(case for case in cases if case["family"] == "investment_committee")
    snapshot = read_snapshot(root, case)
    first, second, *rest = [step.step_id for step in _required_steps(case)]
    key, fact = next(iter(snapshot["evidence"]["facts"].items()))
    link = f"[{fact['value']} {fact['unit']}](#frozen-{key})"
    prose = " ".join(["research"] * words)
    report = f"""## {first}

{prose} {link}.

## {second}

{link}

## Other

This reference is outside the required sections {link}.
"""
    for step in rest:
        report += f"\n## {step}\n\nThis fenced quotation is excluded.\n\n```md\n{link}\n```\n"
    assert coverage(report, snapshot) == {"covered": int(words == 100), "total": len(rest) + 2}
    assert f"## {first}" in report_instruction(case)
    assert "at least 100 English words or 200 Chinese characters" in report_instruction(case)

    def runner(arm, _, prompt, meter):
        assert prompt == report_instruction(case)
        index = meter.reserve(10)
        meter.settle(index, {"provider": "fixture", "model": "model", "input_tokens": 1,
                             "output_tokens": 2, "total_tokens": 3}, paid="0", currency="USD")
        return live.ArmResult(report, "partial" if arm == "D2" else "complete")

    state = run_wave(root, [case], {case["wave"]: 100}, runner,
                     provider="fixture", model="model", arms=ARM_CHOICES)
    result = evaluate(root, [case], state)
    rows = result["cases"][case["id"]]
    assert all(row["coverage"] == coverage(report, snapshot) for row in rows.values())
    assert rows["D2"]["outcome"] == "partial" and rows["A="]["outcome"] == "complete"


def test_saved_failed_classic_report_is_a_blind_anchor_only(experiment):
    root, cases = experiment
    case = next(case for case in cases if case["family"] == "investment_committee")
    case_id = case["id"]
    primary = f"{case_id}/D2"
    anchor = f"{case_id}/anchor:S"

    def runner(arm, _, prompt, meter):
        index = meter.reserve(10)
        meter.settle(index, {"provider": "fixture", "model": "model", "input_tokens": 1,
                             "output_tokens": 2, "total_tokens": 3}, paid="0", currency="USD")
        return live.ArmResult("", "failed")

    state = run_wave(root, [case], {case["wave"]: 100}, runner, provider="fixture", model="model", arms=("D2",))
    state["judge_anchors"] = {
        anchor: {**state["jobs"][primary], "arm": "S", "report": "Saved Classic Swarm findings.", "source": "archive"},
    }
    packets, key, scores = _blind_scores(root, [case], state)
    assert all(list(mapping.values()) == [anchor] for mapping in key["mappings"].values())
    assert all("anchor:S" not in json.dumps(packet) and "Swarm" not in json.dumps(packet) for packet in packets.values())
    assert score_reports(key, scores, state) == {anchor: 8.5, primary: 0}
    assert set(state["jobs"]) == {primary} and state["judge_anchors"][anchor]["outcome"] == "failed"
    state["judge_anchors"][anchor]["report"] += " Changed."
    with pytest.raises(ValueError, match="bound to this state"):
        score_reports(key, scores, state)


def test_route_binding_ignores_credentials_even_in_encoded_path_segments():
    config = _provider()
    original = replace(config, base_url="https://user:password@first.invalid/v1/ab%2Fcd?key=first#first",
                       api_key="ab/cd", auth_token="unused-first")
    rotated = replace(config, base_url="https://other:new@first.invalid/v1/xy/zz?key=second#second",
                      api_key="xy/zz", auth_token="unused-second")
    assert provider_binding(original) == provider_binding(rotated)
    blob = json.dumps(provider_binding(original))
    assert not any(value in blob for value in ("ab%2Fcd", "password", "unused-first", "/v1"))


@pytest.fixture
def desk_live(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    reset_env_config()
    monkeypatch.setattr(live, "resolve_config", _provider)
    monkeypatch.setattr(live, "_prices", lambda *args: ("USD", {"input": "2", "cache_read": "1", "output": "3"}))
    yield live.LiveExperiment(tmp_path, dict.fromkeys(ARM_CHOICES, 100_000))
    reset_env_config()


@pytest.mark.parametrize("arm", ["D2", "A", "A="])
def test_budgeted_final_turn_keeps_shared_protocol_and_space_to_write(desk_live, monkeypatch, arm):
    cases, _ = load_plan()
    case = next(case for case in cases if case["family"] == "investment_committee")
    root = desk_live.root
    freeze(root, case, _fixture_evidence)
    compile_case = live._case_playbook

    def one_report_slot(case):
        playbook, allocation = compile_case(case)
        return playbook, replace(allocation, requests=1)

    format_evidence = lead_budget.evidence_messages

    def simulate_long_history(messages, label):
        current = format_evidence(messages, label)
        return [*current, {"role": "assistant", "content": ""},
                {"role": "tool", "content": "Older filing page. " * 12_000, "tool_call_id": "old"},
                {"role": "tool", "content": "The newest observation.", "tool_call_id": "latest"}]

    class Provider(ScriptedWire):
        def __init__(self, *, snapshot, **kwargs):
            super().__init__(snapshot=snapshot)
            assert snapshot.options.langchain_max_tokens >= 16_000

        def _reply(self, messages, *, tools, **kwargs):
            assert tools is None
            protocol = report_instruction(case)
            assert protocol in messages[0]["content"]
            assert sum((m.get("content") or "").count(protocol) for m in messages) == 1
            assert any("Desk objective:" in m["content"] for m in messages if m["role"] == "user")
            by_call = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
            assert "omitted to preserve report output" in by_call["old"]
            assert by_call["latest"] == "The newest observation."
            return LLMResponse(content="A report from the protected request.", usage_metadata={
                "input_tokens": 13, "output_tokens": 7, "total_tokens": 20,
            })

    def model(*args, **kwargs):
        return DeskModel(*args, provider=Provider, **kwargs)

    monkeypatch.setattr(live, "_case_playbook", one_report_slot)
    monkeypatch.setattr(lead_budget, "evidence_messages", simulate_long_history)
    monkeypatch.setattr(lead, "DeskModel", model)
    monkeypatch.setattr(single, "DeskModel", model)
    state = run_wave(root, [case], {case["wave"]: 100_000}, desk_live.run_arm, arms=(arm,),
                     provider=desk_live.identity[0], model=desk_live.identity[1])
    job = state["jobs"][f"{case['id']}/{arm}"]
    assert "A report from the protected request." in job["report"]
    assert job["outcome"] == "partial"
    assert state["usage"][0]["tokens"] == 20


@pytest.mark.parametrize("arm", ["D2", "A", "A="])
@pytest.mark.parametrize("unknown", [False, True])
def test_bounded_desk_usage_keeps_report_and_conservative_charge(
    desk_live, expanded_equity, monkeypatch, arm, unknown,
):
    case, collect = expanded_equity
    root = desk_live.root
    freeze(root, case, lambda _: collect(_sample_filing))
    receipt = None if unknown else {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20}
    published = []

    class Provider(ScriptedWire):
        def __init__(self, *, snapshot, **kwargs):
            super().__init__(snapshot=snapshot)
            if arm == "D2":
                saved = _read(root / "state.json")
                run_id = saved["usage"][0]["run_id"]
                card = _read(lead._store().run_dir(run_id) / "run.json")
                assert (card["provider"], card["model"]) == (snapshot.provider, snapshot.model)
                assert snapshot.api_key not in json.dumps(card)
            published.append(snapshot)

        def _reply(self, messages, **kwargs):
            return LLMResponse(content="The report preserves the evidence gap.", usage_metadata=receipt)

    def model(*args, **kwargs):
        return DeskModel(*args, provider=Provider, **kwargs)

    monkeypatch.setattr(lead, "DeskModel", model)
    monkeypatch.setattr(single, "DeskModel", model)
    state = run_wave(root, [case], {case["wave"]: 100_000}, desk_live.run_arm, arms=(arm,),
                     provider=desk_live.identity[0], model=desk_live.identity[1])
    assert len(published) == 1
    job = state["jobs"][f"{case['id']}/{arm}"]
    assert "preserves the evidence gap" in job["report"]
    row, = state["usage"]
    if unknown:
        assert state["status"] == "unsettled" and "tokens" not in row
        assert row["observed"]["usage_unknown"]
        usage = row["observed"]["llm_usage"]
        assert usage["total_tokens"] == 0 < usage["charged_tokens"] == usage["unknown_tokens"]
    else:
        assert row["tokens"] == 20
        usage = row["llm_usage"]
        assert usage["unknown_tokens"] == 0
    assert usage["request_counts"] == {"submitted": 1, "receipts": int(not unknown), "unknown": int(unknown)}


@pytest.mark.parametrize("stage", ["no_metadata", "no_receipts", "receipt"])
def test_d2_resume_reaps_only_the_free_lease_and_prices_the_original_run(desk_live, stage):
    store = lead._store()
    identity = desk_live.identity[:2] if stage != "no_metadata" else (None, None)
    run = SwarmRun(id="orphan-fleet", preset_name="fixture", kind="desk", status=RunStatus.running,
                   created_at=datetime.now(timezone.utc).isoformat(),
                   provider=identity[0], model=identity[1])
    state = {"status": "running", "identity": desk_live.identity, "usage": [], "wave_limits": {"1": 100}}
    meter = UsageMeter(desk_live.root / "state.json", state, "fixture/D2", 1)
    index = meter.reserve(100, run_id=run.id)
    account = RunAccounting(RunBudget(replace(DEFAULT_BUDGET_PROFILE, run=replace(
        DEFAULT_BUDGET_PROFILE.run, tokens=100))), 100, report_tokens=0)
    with ExitStack() as lease:
        directory = store.create_run(run, desk_lease=lease)
        if stage != "no_metadata":
            _write(directory / lead._METADATA, {"title": "Fixture", "required": [], "as_of": None})
            account.persist_to(lambda usage: _write(directory / live._USAGE, usage))
        if stage == "receipt":
            ticket = account.begin_request(report=False, input_tokens=10, output_tokens=10,
                                           request_bytes=13, calibration=_InputCalibration(0))
            assert ticket is not None
            account.settle(ticket, {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20})
        desk_live.wait_seconds = 0
        with pytest.raises(UnsettledUsage):
            desk_live.recover_d2(state["usage"][0], index, meter)
        assert store.load_run(run.id).status == RunStatus.running
    result = desk_live.recover_d2(state["usage"][0], index, meter)
    assert result.outcome == "failed" and store.load_run(run.id).status == RunStatus.failed
    assert state["usage"][0]["tokens"] == (20 if stage == "receipt" else 0)
    assert state["usage"][0]["paid"] == ("0.000047" if stage == "receipt" else "0")


@pytest.mark.parametrize("change", [None, "wrong_id", "wrong_version", "wrong_previous", "wrong_bound"])
def test_d2_resume_retires_only_the_matching_versioned_unknown(desk_live, change):
    store = lead._store()
    now = datetime.now(timezone.utc).isoformat()
    run = SwarmRun(id="corrected-fleet", preset_name="fixture", kind="desk", status=RunStatus.running,
                   created_at=now, provider=desk_live.identity[0], model=desk_live.identity[1])
    state = {"status": "running", "identity": desk_live.identity, "usage": [], "wave_limits": {"1": 100}}
    meter = UsageMeter(desk_live.root / "state.json", state, "fixture/D2", 1)
    index = meter.reserve(100, run_id=run.id)
    account = RunAccounting(RunBudget(replace(DEFAULT_BUDGET_PROFILE, run=replace(
        DEFAULT_BUDGET_PROFILE.run, tokens=100))), 100, report_tokens=0)
    with ExitStack() as lease:
        directory = store.create_run(run, desk_lease=lease)
        _write(directory / lead._METADATA, {"title": "Fixture", "required": [], "as_of": None})
        journal = directory / live._USAGE
        account.persist_to(lambda usage: _write(journal, usage))
        ticket = account.begin_request(report=False, input_tokens=20, output_tokens=20,
                                       request_bytes=25, calibration=_InputCalibration(5, "fixture"))
        assert ticket is not None
        account.close()
        desk_live.wait_seconds = 0
        with pytest.raises(UnsettledUsage):
            desk_live.recover_d2(state["usage"][0], index, meter)
        before = state["usage"][0]["observed"]["llm_usage"]
        assert before["charged_tokens"] == 50 and before["request_counts"]["unknown"] == 1
        account.settle(ticket, {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20})
        raw = _read(journal)
        ledger = raw["request_ledger"]
        if change == "wrong_id":
            ledger["different"] = ledger.pop(ticket.request_id)
        elif change == "wrong_version":
            ledger[ticket.request_id]["version"] = 2
        elif change == "wrong_previous":
            ledger[ticket.request_id]["previous"]["owner"] = "different"
        elif change == "wrong_bound":
            ledger[ticket.request_id]["input_upper_bound"] += 1
        _write(journal, raw)
    if change:
        with pytest.raises(UnsettledUsage):
            desk_live.recover_d2(state["usage"][0], index, meter)
        assert state["usage"][0]["observed"]["llm_usage"] == before
        assert "tokens" not in state["usage"][0]
    else:
        result = desk_live.recover_d2(state["usage"][0], index, meter)
        assert result.outcome == "failed"
        usage = state["usage"][0]["llm_usage"]
        assert state["usage"][0]["tokens"] == usage["charged_tokens"] == 20
        assert usage["request_counts"] == {"submitted": 1, "receipts": 1, "unknown": 0}
        assert _desk_usage(raw, desk_live.identity, usage) == usage


def test_classic_recovery_reads_settled_report_without_relaunch_or_rebilling(tmp_path):
    from types import SimpleNamespace

    from src.run_store.store import SwarmStore

    store = SwarmStore(tmp_path / "runs")
    run = SwarmRun(id="classic", preset_name="archive", status=RunStatus.completed,
                   created_at="2026-10-01T00:00:00+00:00", completed_at="2026-10-01T00:01:00+00:00",
                   final_report="Original report")
    store.create_run(run)
    receipt = {"job": "case/S", "run_id": run.id, "tokens": 12}
    result = live.LiveExperiment.recover_arm(SimpleNamespace(store=store), receipt, 0, None)
    assert result.report == run.final_report
    assert result.outcome == "complete"
    with pytest.raises(UnsettledUsage, match="no persisted terminal state"):
        live.LiveExperiment.recover_arm(SimpleNamespace(store=store), {**receipt, "run_id": "missing"}, 0, None)
