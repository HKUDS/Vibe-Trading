"""Legacy history reports gain current read-only counts from authenticated tapes."""

from hashlib import sha256
import json

import pandas as pd
import pytest

from src.research_lab import diagnostics, service


def archive(tmp_path):
    values = pd.DataFrame({"AAPL.US": [1.0, 1.0, 0.0, 1.0]},
                          index=["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"])
    changed = values.iloc[1:].copy()
    changed.iloc[0, 0] = 0.0
    report = dict(kind="walk_forward", history_audit={"later_start": {}}, trial_evidence={})
    for name, frame in zip(("history-0", "history-1", "history-2"), (values, values.iloc[:3], changed)):
        root = tmp_path / "trials" / name
        (root / "artifacts").mkdir(parents=True)
        entries = []
        for filename in ("target_positions.csv", "raw_signals.csv"):
            path = root / "artifacts" / filename
            frame.to_csv(path)
            entries.append(dict(path="artifacts/" + filename, sha256=sha256(path.read_bytes()).hexdigest()))
        path = root / "run_card.json"
        path.write_text(json.dumps(dict(artifacts=entries)))
        report["trial_evidence"][name] = dict(card_sha256=sha256(path.read_bytes()).hexdigest())
    return report


def test_legacy_tapes_expose_actual_difference_count_without_rewriting_report(tmp_path, monkeypatch):
    report = archive(tmp_path)
    raw = json.dumps(report).encode()
    path = tmp_path / "report.json"
    path.write_bytes(raw)
    state = dict(id="a" * 32, action="walk_forward", status="completed", result=report,
                 report_sha256=sha256(raw).hexdigest())
    monkeypatch.setattr(service, "get_job", lambda _: dict(state))
    monkeypatch.setattr(service, "job_root", lambda _: tmp_path)
    monkeypatch.setattr(service, "check_study_files", lambda *_: 12)
    result = service.review_job(state["id"])
    observed = result["history_observations"]
    assert observed["cutoff"]["target_positions.csv"]["different_samples"] == 0
    later = observed["later_start"]["raw_signals.csv"]
    assert later["samples"] == 3 and later["different_samples"] == 1
    assert later["first_change"]["day"] == later["last_change"]["day"] == "2025-01-03"
    assert path.read_bytes() == raw and result["result"] == report
    assert result["report_sha256"] == state["report_sha256"]


def test_unverified_report_does_not_read_history_tapes(tmp_path, monkeypatch):
    state = dict(id="b" * 32, status="completed", result={"history_audit": {"old": True}}, report_sha256="c" * 64,
                 history_observations={"stale": True})
    monkeypatch.setattr(service, "get_job", lambda _: dict(state))
    monkeypatch.setattr(service, "job_root", lambda _: tmp_path)
    monkeypatch.setattr(service, "check_study_files", lambda *_: (_ for _ in ()).throw(ValueError("changed")))
    monkeypatch.setattr(diagnostics, "history_observations", lambda *_: pytest.fail("must not read unverifiable files"))
    result = service.review_job(state["id"])
    assert result["evidence_check"]["status"] == "unavailable" and "history_observations" not in result


def test_changed_tape_and_redirected_file_are_refused(tmp_path):
    report = archive(tmp_path)
    path = tmp_path / "trials/history-2/artifacts/target_positions.csv"
    raw = path.read_bytes()
    path.write_bytes(raw + b"2025-01-08,1\n")
    with pytest.raises(ValueError, match="changed"):
        diagnostics.history_observations(tmp_path, report)
    path.unlink()
    target = tmp_path / "other.csv"
    target.write_bytes(raw)
    path.symlink_to(target)
    with pytest.raises(ValueError, match="Redirected"):
        diagnostics.history_observations(tmp_path, report)


def test_tool_keeps_measured_history_when_trimming_large_report(monkeypatch):
    from src.tools.research_lab_tool import ResearchLabTool

    point = dict(start="2025-01-02", end="2025-12-31", samples=243, different_samples=27,
                 max_delta=1, tolerance=1e-10, last_change=dict(day="2025-05-19"))
    observation = {kind: {"target_positions.csv": dict(point, after_five_bars=point)}
                   for kind in ("cutoff", "later_start")}
    state = dict(id="d" * 32, action="walk_forward", status="completed", report_sha256="e" * 64,
                 history_observations=observation,
                 result=dict(kind="walk_forward", history_audit={"huge_legacy_detail": "x" * 10000},
                             oos_total_return=.05, folds=[{"description": "x" * 10000}]))
    monkeypatch.setattr(service, "review_job", lambda *_: state)
    result = ResearchLabTool().execute(action="show", request={"job_id": state["id"]})
    data = json.loads(result)
    assert len(result) <= 9000
    assert data["history_observations"]["later_start"]["target_positions.csv"]["different_samples"] == 27
    assert "after_five_bars" not in data["history_observations"]["later_start"]["target_positions.csv"]
    assert "history_audit" not in data["summary"]
