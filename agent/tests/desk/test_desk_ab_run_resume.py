"""Offline regressions for conservative D1 and concurrent formal resume."""

from copy import deepcopy
from threading import Barrier, Lock
from types import SimpleNamespace

import pytest

from evals.desk_ab import recompute, run_arms
from evals.desk_ab.archive.d1 import _recover_d1
from evals.desk_ab.snapshot import _digest, _write


IDENTITY = ["fixture", "fixture-model", "USD"]
RATES = {"input": "2", "output": "8", "cache_read": "1"}


@pytest.mark.parametrize(
    ("body", "covered"),
    [
        (" ".join(["research"] * 99) + " 中", 0),
        (" ".join(["research"] * 99) + " 中文", 1),
        ("研" * 200, 1),
        ("research " * 100 + "[999 USD](#frozen-invalid)", 1),
        ("[^1]\n\n[^1]: " + "evidence " * 110, 0),
        ("brief note\n\n```text\n" + "research " * 101 + "\n```", 0),
        ("[5 USD](#frozen-valid)\n\n## Unrelated\n\n" + "research " * 110, 0),
    ],
)
def test_coverage_uses_normalized_body_length(monkeypatch, body, covered):
    monkeypatch.setattr(recompute, "_required_steps", lambda case: [SimpleNamespace(step_id="required_step")])
    assert recompute.coverage(f"## `Required_Step`\n\n{body}", {"case": {"preset": "fixture"}}) == {
        "covered": covered, "total": 1,
    }


@pytest.mark.parametrize("bad_ticket", [False, True])
def test_d1_recovery_prices_only_evidenced_pending_report_tickets(tmp_path, bad_ticket):
    path = tmp_path / "state.json"
    state = {"identity": IDENTITY, "status": "running", "usage": [], "wave_limits": {"1": 600_000}}
    meter = run_arms.UsageMeter(path, state, "case/D1", 1)
    index = meter.reserve(600_000, run_id="d1-for-test")
    receipt = state["usage"][index]
    run = tmp_path / receipt["run_id"]
    archive = run / "runs" / "archive"
    live = SimpleNamespace(root=tmp_path, identity=IDENTITY, rates=RATES, binding={"provider_snapshot": {}},
                           reservations={"D1": 600_000})
    usage = {"provider": IDENTITY[0], "model": IDENTITY[1], "input_tokens": 100_000, "output_tokens": 33_308,
             "total_tokens": 133_308, "cache_read_tokens": 30, "cache_creation_tokens": 0}
    _write(run / "request.json", {"identity": IDENTITY, "rates": RATES, "maximum": 600_000, "provider_snapshot": {}})
    _write(run / "usage.json", {"identity": IDENTITY, "usage": [{
        "reserved": 600_000, "observed": {"llm_usage": usage, "paid": "0.466434"},
    }]})
    _write(run / "request-events.json", {"provider": 12, "unknown": 0})
    _write(run / "result.json", {"status": "failed", "partial": True, "report": "", "subagents": 5,
                                  "unverified_count": 1, "worker_attempts": 5, "cold_start_seconds": 1,
                                  "run_seconds": 20})
    _write(archive / "run.json", {
        "status": "failed", "completed_at": "2026-10-06T00:00:00Z", "provider": IDENTITY[0], "model": IDENTITY[1],
        "total_input_tokens": 100_000, "total_output_tokens": 33_308,
    })
    _write(archive / "desk" / "budget.summary.json", {
        "total": {"actual": {"tokens": 133_308, "requests": 12}, "pending": {"tokens": 56_182, "requests": 1}},
        "pending_reservations": [{"node_id": "report", "reservation_id": "pending", "status": "unknown",
                                   "allocation": {"requests": 1, "tokens": 56_182}}],
        "model_submissions": [{"reservation_id": "other" if bad_ticket else "pending", "status": "pending"}],
    })
    (archive / "report.md").write_text("# Original partial report\n")
    if bad_ticket:
        with pytest.raises(ValueError, match="did not settle"):
            _recover_d1(live, receipt, index, meter)
        assert "tokens" not in receipt
        assert receipt["observed"]["llm_usage"]["total_tokens"] == 133_308
    else:
        result = _recover_d1(live, receipt, index, meter)
        assert result.outcome == "partial" and result.report == "# Original partial report\n"
        assert receipt["tokens"] == 189_490
        assert receipt["llm_usage"]["estimated_tokens"] == 56_182
        assert receipt["llm_usage"]["request_counts"] == {"submitted": 13, "receipts": 12, "unknown": 1}
        assert _recover_d1(live, receipt, index, meter) == result
        assert len(state["usage"]) == 1


def test_concurrent_wave_keeps_one_cell_per_case_and_completed_cells_on_resume(tmp_path, monkeypatch):
    cases = [{"id": f"case-{i}", "wave": 1} for i in range(3)]
    monkeypatch.setattr(run_arms, "read_snapshot", lambda _, case: {"sha256": case["id"], "case": case})
    monkeypatch.setattr(run_arms, "report_instruction", lambda _: "Research prompt")
    arms = ("D1", "D2", "A", "A=")
    barrier = Barrier(3, timeout=5)
    lock = Lock()
    active = set()
    sequence = {case["id"]: [] for case in cases}

    def disclose(cases, arms):
        return {case["id"]: {"arms": {arm: {"actual_token_ceiling": 10, "reservation_tokens": 10}
                                     for arm in arms}} for case in cases}

    def runner(arm, snapshot, prompt, meter):
        case_id = snapshot["case"]["id"]
        with lock:
            assert case_id not in active
            active.add(case_id)
            sequence[case_id].append(arm)
            first = len(sequence[case_id]) == 1
        index = meter.reserve(10, run_id=f"{case_id}/{arm}")
        if first:
            barrier.wait()
        meter.settle(index, {"provider": IDENTITY[0], "model": IDENTITY[1], "input_tokens": 2,
                             "output_tokens": 3, "total_tokens": 5}, paid="0", currency=IDENTITY[2])
        with lock:
            active.remove(case_id)
        return run_arms.ArmResult("Report")

    options = dict(arms=arms, disclose=disclose, budget_tokens=100, concurrency=3)
    args = (tmp_path, cases, {"1": 100})
    first = run_arms._run(*args, runner, IDENTITY, 1, **options)
    assert list(map(tuple, sequence.values())) == [arms, arms[::-1], arms]
    assert first["status"] == "complete"
    assert len(first["usage"]) == 12 and all(receipt["tokens"] == 5 for receipt in first["usage"])
    second = run_arms._run(*args, lambda *args: pytest.fail("Completed cell dispatched again"), IDENTITY, 1, **options)
    assert second == first


def test_resume_manifest_preserves_provider_and_protected_source_binding():
    changed = "evals/desk_ab/archive/d1.py"
    protected = "src/providers/settings.py"
    old = {changed: "legacy", protected: "provider"}
    new = {changed: "repair", protected: "provider"}
    previous = {"provider_snapshot": "same", "rates": RATES,
                "runner": {"head": "fixed", "d1_head": "archive", "source_sha256": _digest(old)}}
    current = deepcopy(previous)
    current["runner"]["source_sha256"] = _digest(new)
    assert run_arms._source_transition(previous, current, (old, new)) == {
        "from": _digest(old), "to": _digest(new), "files": [changed],
    }
    with pytest.raises(ValueError, match="only approved"):
        run_arms._source_transition(previous, {**current, "provider_snapshot": "other"}, (old, new))
    new[protected] = "drifted"
    current["runner"]["source_sha256"] = _digest(new)
    with pytest.raises(ValueError, match="only approved"):
        run_arms._source_transition(previous, current, (old, new))
