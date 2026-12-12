"""Exercise the batch and blind-grading contracts without provider access."""

import json
from threading import Lock
from types import SimpleNamespace

import pytest

from evals.desk_ab import live, run_arms
from evals.desk_ab.gate import evaluate
from evals.desk_ab.judge_pack import JUDGES
from evals.desk_ab.snapshot import _read, _write
from src.swarm import runtime
from src.swarm.node import UsageMeasure, WorkerResult

from .test_desk_ab import IDENTITY, _blind_scores, _charge, _report, _runner
from .test_desk_ab import experiment as experiment
from .test_desk_ab_r5 import _provider


def _disclose(cases, arms):
    return {
        case["id"]: {"arms": {
            arm: {"actual_token_ceiling": None if arm == "S" else 3, "reservation_tokens": 100}
            for arm in arms
        }}
        for case in cases
    }


def test_batch_reserves_before_dispatch_across_waves_and_skips_only_cells_that_do_not_fit(experiment):
    root, cases = experiment
    cases = [cases[0], cases[3]]
    calls = []

    def runner(arm, snapshot, prompt, meter):
        saved = _read(root / "state.json")["usage"][-1]
        assert saved["job"] == f"{snapshot['case']['id']}/{arm}"
        assert saved["dispatch_pending"] and saved["reserved"] == meter.ceiling
        calls.append(arm)
        _charge(meter, reserve=meter.ceiling, used=4 if arm == "S" else 2)
        return _report(arm, snapshot)

    options = dict(arms=("S", "D2"), disclose=_disclose, budget_tokens=11,
                   classic_cutoffs={case["preset"]: 5 for case in cases})
    identity = [*IDENTITY.values(), "USD"]
    limits = {"1": 40, "2": 40}
    first = run_arms._run(root, cases, limits, runner, identity, 1, **options)
    assert first["status"] == "wave_complete"
    assert [receipt["tokens"] for receipt in first["usage"]] == [4, 2]
    with pytest.raises(ValueError, match="same batch token budget"):
        run_arms._run(root, cases, limits, runner, identity, 2, **{**options, "budget_tokens": 12})
    final = run_arms._run(root, cases, limits, runner, identity, 2, **options)
    assert calls == ["S", "D2", "D2"]
    assert final["status"] == "budget_limited"
    skipped = final["jobs"][f"{cases[1]['id']}/S"]
    assert (skipped["status"], skipped["attempts"], skipped["budget_scope"]) == ("skipped-budget", 0, "batch")
    assert [receipt["reserved"] for receipt in final["usage"]] == [5, 3, 3]
    packets, key, scores = _blind_scores(root, cases, final)
    assert all(sum(len(pair["reports"]) for pair in packet["pairs"]) == 3 for packet in packets.values())
    result = evaluate(root, cases, final, key, scores)
    assert result["cases"][cases[1]["id"]]["S"]["score"] is None
    assert result["batch_budget"]["actual_overrun_tokens"] == 0


@pytest.mark.parametrize("claimed", [True, False])
def test_batch_resume_releases_only_a_reservation_never_claimed_for_dispatch(experiment, claimed):
    root, cases = experiment
    cases = cases[:1]
    identity = [*IDENTITY.values(), "USD"]
    limits = {"1": 40}
    options = dict(arms=("D2",), disclose=_disclose, budget_tokens=3)

    def interrupt(arm, snapshot, prompt, meter):
        if claimed:
            meter.reserve(meter.ceiling)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_arms._run(root, cases, limits, interrupt, identity, None, **options)
    calls = []
    state = run_arms._run(root, cases, limits, _runner(calls, reserve=3, used=2), identity, None, **options)
    assert len(state["usage"]) == 1
    assert bool(calls) is not claimed
    assert state["status"] == ("unsettled" if claimed else "complete")
    assert run_arms._batch_accounting(state)["actual_overrun_tokens"] == (None if claimed else 0)


@pytest.mark.parametrize(("late", "overrun"), [(0, 0), (2, 2)])
def test_s_callback_cancels_after_threshold_and_charges_late_receipts(experiment, late, overrun):
    root, cases = experiment
    cases = cases[:1]
    cancellations = []

    def runner(arm, snapshot, prompt, meter):
        assert arm == "S"
        account = live._RunAccount(meter, meter.ceiling, [*IDENTITY.values(), "USD"],
                                   {"input": "2", "cache_read": "1", "output": "3"})
        account.bind_cancel(lambda: cancellations.append(True))
        account.record({"input_tokens": 4, "output_tokens": 1, "total_tokens": 5})
        assert not cancellations
        if late:
            account.record({"input_tokens": 1, "output_tokens": 0, "total_tokens": 1})
            assert cancellations
            account.record({"input_tokens": 1, "output_tokens": 0, "total_tokens": 1})
        account.finish()
        return _report(arm, snapshot)

    state = run_arms._run(root, cases, {"1": 40}, runner, [*IDENTITY.values(), "USD"], None,
                          arms=("S", "D2"), disclose=_disclose, budget_tokens=5,
                          classic_cutoffs={cases[0]["preset"]: 5})
    assert run_arms._batch_accounting(state)["actual_overrun_tokens"] == overrun
    assert state["jobs"][f"{cases[0]['id']}/D2"]["status"] == "skipped-budget"


def test_classic_scheduler_binds_cancellation_before_any_worker_starts(experiment, monkeypatch):
    root, cases = experiment
    case = next(case for case in cases if not case["classic_replay_tools"])
    monkeypatch.setattr(live, "resolve_config", _provider)
    monkeypatch.setattr(live, "_prices", lambda *args: ("USD", {"input": "2", "cache_read": "1", "output": "3"}))
    instance = live.LiveExperiment(root, {"S": 100})
    submitted = []
    lock = Lock()

    def worker(*, record_usage, cancel_event, run_dir, task, **kwargs):
        with lock:
            if cancel_event.is_set():
                return WorkerResult(status="cancelled", summary="")
            row, = _read(root / "state.json")["usage"]
            assert row["run_id"] == run_dir.name and row["reserved"] == 5
            submitted.append(task.id)
            record_usage(UsageMeasure(5, 1, 0, 0, "provider"),
                         {"input_tokens": 5, "output_tokens": 1, "total_tokens": 6})
            assert cancel_event.is_set()
            return WorkerResult(status="cancelled", summary="")

    monkeypatch.setattr(runtime, "run_node", worker)
    state = run_arms._run(root, [case], {str(case["wave"]): 40}, instance.run_arm, instance.identity, None,
                          arms=("S",), disclose=_disclose, budget_tokens=5, classic_cutoffs={case["preset"]: 5})
    assert len(submitted) == 1
    assert state["jobs"][f"{case['id']}/S"]["outcome"] == "failed"
    assert run_arms._batch_accounting(state)["actual_overrun_tokens"] == 1


@pytest.mark.parametrize("second_fits", [True, False])
def test_judges_use_remaining_batch_capacity(experiment, monkeypatch, second_fits):
    root, cases = experiment
    cases = cases[:1]
    state = run_arms._run(root, cases, {"1": 40}, _runner([], reserve=3, used=2),
                          [*IDENTITY.values(), "USD"], None, arms=("D2",), disclose=_disclose,
                          budget_tokens=8 if second_fits else 7)
    instance = object.__new__(live.LiveExperiment)
    instance.root, instance.reservations = root, {"judge": 4}
    instance.identity = state["identity"]
    instance.rates = {"input": "2", "cache_read": "1", "output": "3"}
    instance.config = instance.policy = None
    monkeypatch.setattr(live, "ChatLLM", lambda **kwargs: SimpleNamespace(close=lambda: None))
    calls = []

    def chat(model, messages):
        calls.append(messages)
        packet = json.loads(messages[0]["content"])
        assert "material_errors" in packet["instruction"]
        response = {
            row["id"]: {**dict.fromkeys(packet["rubric"], 8), "material_errors": []}
            for pair in packet["pairs"] for row in pair["reports"]
        }
        return SimpleNamespace(content=json.dumps(response),
                               usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})

    monkeypatch.setattr(live, "_chat_with_usage", chat)
    instance.judge(cases, state, 1)
    assert len(calls) == 1 + second_fits
    assert (root / "judge_scores.json").exists() is second_fits
    if not second_fits:
        assert state["judge_jobs"][JUDGES[1]]["status"] == "skipped-budget"
    assert len(state["usage"]) == 2 + second_fits


@pytest.mark.parametrize("failed", [False, True])
def test_selected_gate_requires_a_equal_without_changing_original_gates(experiment, failed):
    root, cases = experiment
    calls = []
    runner = _runner(calls)

    def finish(arm, snapshot, prompt, meter):
        report = runner(arm, snapshot, prompt, meter)
        return run_arms.ArmResult("", "failed") if failed and arm == "A=" else report

    state = run_arms.run_wave(root, cases, {1: 100, 2: 100}, finish, arms=run_arms.ARM_CHOICES, **IDENTITY)
    _, key, scores = _blind_scores(root, cases, state)
    result = evaluate(root, cases, state, key, scores)
    assert result["release_passed"] and result["four_arm_gate"]["passed"]
    assert result["selected_arm_gate"]["complete"] is (not failed)
    assert result["selected_arm_gate"]["passed"] is (not failed)
    assert result["passed"] is (not failed)
    assert result["selected_arm_gate"]["arms"]["A="]["scheduled"] == 6


@pytest.mark.parametrize("invalid", [None, "missing", "unrecognized", "blank"])
def test_both_judges_require_valid_material_errors_and_scores_ignore_the_findings(experiment, invalid):
    root, cases = experiment
    state = run_arms.run_wave(root, cases, {1: 100, 2: 100}, _runner([]), **IDENTITY)
    _, key, scores = _blind_scores(root, cases, state)
    job_id = f"{cases[0]['id']}/D2"
    for judge, severity in zip(JUDGES, ("major", "minor"), strict=True):
        identifier = next(identifier for identifier, job in key["mappings"][judge].items() if job == job_id)
        response = scores[judge][identifier]
        response["material_errors"].append(
            {"claim": "Counterargument limited.", "why": "The frozen evidence contradicts this assertion.",
             "severity": severity}
        )
    if invalid == "missing":
        del response["material_errors"]
    elif invalid == "unrecognized":
        response["material_errors"][0]["severity"] = "critical"
    elif invalid == "blank":
        response["material_errors"][0]["claim"] = " "
    result = evaluate(root, cases, state, key, scores)
    if invalid:
        assert not result["passed"] and any("Invalid blind scores" in issue for issue in result["issues"])
    else:
        assert result["passed"]
        assert result["cases"][cases[0]["id"]]["D2"]["score"] == "8.00"
        groups = result["selected_arm_gate"]["arms"]
        assert groups["D2"]["material_errors"] == {"major": 1, "minor": 1}
        assert groups["S"]["material_errors"] == {"major": 0, "minor": 0}


def test_classic_budget_requires_measured_history_for_each_preset(experiment, monkeypatch, capsys):
    root, cases = experiment
    invocation = ["run_arms", root.name, "--confirmed", "--wave", "1", "--arms", "S", "D2",
                  "--budget-tokens", "30000000"]
    monkeypatch.setattr("sys.argv", invocation)
    monkeypatch.setattr(run_arms, "_confirmed", lambda *args, **kwargs: pytest.fail("Missing history admitted"))
    with pytest.raises(SystemExit, match="2"):
        run_arms.main()
    assert "requires --classic-history" in capsys.readouterr().err
    history_path = root / "classic-history.json"
    _write(history_path, {case["preset"]: 7 for case in cases})

    def confirmed(path, cases_arg, limits, wave, reservations, **kwargs):
        assert path == root
        assert kwargs["budget_tokens"] == 30_000_000
        assert kwargs["classic_cutoffs"] == {case["preset"]: 10 for case in cases_arg}
        return {"mode": "confirmed", "status": "wave_complete"}

    monkeypatch.setattr(run_arms, "_confirmed", confirmed)
    monkeypatch.setattr("sys.argv", [*invocation, "--classic-history", str(history_path)])
    run_arms.main()
    assert json.loads(capsys.readouterr().out)["status"] == "wave_complete"
