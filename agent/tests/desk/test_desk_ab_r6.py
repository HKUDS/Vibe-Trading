"""Verify the paired solo runner and the prelaunch Desk ledger contract offline."""

import json
import runpy
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from .scripted_wire import ScriptedWire

from evals.desk_ab import live, run_arms, single
from evals.desk_ab.run_arms import _run
from evals.desk_ab.snapshot import _read, _write, freeze, tool_result
from src.config.accessor import reset_env_config
from src.desk.lead_budget import DeskModel
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.swarm.models import RunStatus, SwarmRun
from src.swarm.store import SwarmStore

from .test_desk_ab import _sample_filing
from .test_desk_ab import expanded_equity as expanded_equity
from .test_desk_ab import experiment as experiment
from .test_desk_ab_r5 import _desk_usage, _provider


@pytest.mark.parametrize("interrupt", [False, True])
def test_pair_launches_from_bound_ledger_and_uses_d2_tool_surface(tmp_path, monkeypatch, expanded_equity, interrupt):
    config = _provider()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VIBE_TRADING_DESK_REPORT_RESERVE_TOKENS", "3210")
    reset_env_config()
    monkeypatch.setattr(live, "resolve_config", lambda: config)
    monkeypatch.setattr(live, "_prices", lambda *args: ("USD", {"input": "2", "cache_read": "1", "output": "3"}))
    case, collect = expanded_equity
    envelope = freeze(tmp_path, case, lambda _: collect(_sample_filing))
    caps = {"D2": 100_000, "A=": 100_000}
    store = SwarmStore(tmp_path / "desk-runs")
    monkeypatch.setattr(live, "swarm_runs_root", lambda: store.base_dir)
    instance = live.LiveExperiment(tmp_path, caps)
    launches = []
    solo_surfaces = []
    solo_limits = []
    solo_read_roots = []
    solo_skills = []
    archived_filings = []
    original_capture_registry = single.capture_registry

    def capture_registry(*args, **kwargs):
        registry = original_capture_registry(*args, **kwargs)
        reader = registry.get("read_file")
        solo_read_roots.append((reader._read_root, args[1]))
        return registry

    monkeypatch.setattr(single, "capture_registry", capture_registry)
    load_skill = single.LoadSkillTool

    def scoped_skill(*, allowed_skills):
        solo_skills.append(allowed_skills)
        return load_skill(allowed_skills=allowed_skills)

    monkeypatch.setattr(single, "LoadSkillTool", scoped_skill)

    def start_desk_run(playbook, *, as_of, budget, frozen=None, origin_session=None, provider=None, run_id=None):
        saved = _read(tmp_path / "state.json")
        job_id = f"{case['id']}/D2"
        assert saved["jobs"][job_id]["status"] == "running"
        assert saved["usage"] == [{"job": job_id, "wave": case["wave"], "reserved": caps["D2"], "run_id": run_id}]
        assert len(run_id) == 32 and provider is config and origin_session is None
        assert as_of == case["cutoff"] and frozen.as_of.isoformat().replace("+00:00", "Z") == as_of
        assert "get_sec_filings" in frozen.handlers and budget.actual_token_limit == caps["D2"]
        launches.append((playbook, run_id))
        now = datetime.now(timezone.utc).isoformat()
        run = SwarmRun(id=run_id, created_at=now, completed_at=now, preset_name=playbook.definition_id,
                       status=RunStatus.completed, provider=config.provider, model=config.model)
        directory = store.create_run(run)
        _write(directory / live._USAGE, _desk_usage(11, 1))
        if interrupt:
            raise KeyboardInterrupt
        return run_id

    monkeypatch.setattr(live, "start_desk_run", start_desk_run)
    monkeypatch.setattr(live, "read_desk_run", lambda run_id: SimpleNamespace(
        report_markdown="Desk report.", status="complete", unverified_count=0, proposed_count=0, derived_count=0, subtasks=(),
    ))

    class Transport(ScriptedWire):
        def __init__(self, *, snapshot, **kwargs):
            super().__init__(snapshot=snapshot)
            assert snapshot == replace(config, options=snapshot.options)

        def _reply(self, messages, *, tools=None, timeout=None):
            solo_surfaces.append({tool["function"]["name"] for tool in tools or []})
            prompt = next(message["content"] for message in messages if message["role"] == "user")
            assert prompt == launches[0][0].goal
            receipt = {"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}
            results = {message["tool_call_id"]: message["content"] for message in messages if message["role"] == "tool"}
            if "search" not in results:
                return LLMResponse(
                    tool_calls=[ToolCallRequest("search", "search_symbol", {"query": "AAPL.US"})],
                    usage_metadata=receipt,
                )
            if "filing" not in results:
                return LLMResponse(
                    tool_calls=[ToolCallRequest("filing", "get_sec_filings", {"ticker": "AAPL", "form": "10-K"})],
                    usage_metadata=receipt,
                )
            label, payload = results["filing"].split("\n", 1)
            archived_filings.append(json.loads(payload))
            return LLMResponse(content=(
                f"The archived filing was reviewed {label}.\n\n"
                "## Evidence gaps\n\nThe claimed close of 1234.56 USD lacked a market observation."
            ), usage_metadata=receipt)

    def desk_model(policy, snapshot, accounting, *args, **kwargs):
        assert snapshot is config
        solo_limits.append((accounting.ceiling, accounting.report_tokens))
        return DeskModel(policy, snapshot, accounting, *args, provider=Transport, **kwargs)

    monkeypatch.setattr(single, "DeskModel", desk_model)
    args = (tmp_path, [case], {str(case["wave"]): 200_000}, instance.run_arm, instance.identity, None)
    kwargs = dict(arms=("D2", "A="), live_binding=instance.binding, recover=instance.recover_d2,
                  disclose=instance.disclose)
    try:
        if interrupt:
            with pytest.raises(KeyboardInterrupt):
                _run(*args, **kwargs)
        state = _run(*args, **kwargs)
    finally:
        reset_env_config()

    assert len(launches) == 1
    table = state["disclosure"][case["id"]]
    assert table["snapshot"] == envelope["sha256"]
    rows = table["arms"]
    assert solo_limits == [(rows["D2"]["actual_token_ceiling"], 3210)]
    assert rows["A="]["report_reserve_tokens"] == rows["D2"]["report_reserve_tokens"] == 3210
    assert solo_surfaces == [set(rows["A="]["tools"]["solo"])] * 3
    assert archived_filings == [tool_result(envelope, "get_sec_filings", {"ticker": "AAPL", "form": "10-K"})]
    assert {"get_sec_filings", "read_file", "search_symbol"} <= solo_surfaces[0]
    assert {"read_evidence", "load_skill"} <= solo_surfaces[0]
    assert "delegate" not in solo_surfaces[0]
    expected_skills = frozenset(skill for step in launches[0][0].steps for skill in step.role_binding.skills)
    assert solo_skills == [expected_skills]
    assert rows["A="]["skills"]["solo"] == sorted(expected_skills)
    assert "get_stock_news" not in solo_surfaces[0]
    read_root, work = solo_read_roots[0]
    assert work.relative_to(read_root).parts == ("nodes", "lead")
    assert state["status"] == "complete"
    assert [row["tokens"] for row in state["usage"]] == [11, 33]
    assert state["usage"][0]["run_id"] == launches[0][1]
    solo = state["jobs"][f"{case['id']}/A="]
    assert solo["subagents"] == 0
    assert solo["outcome"] == "complete"
    assert solo["unverified_count"] == 1


def test_classic_persists_unknown_callbacks_without_settling(experiment, monkeypatch):
    from evals.desk_ab.run_arms import UsageMeter, UnsettledUsage
    from evals.desk_ab.snapshot import read_snapshot

    root, cases = experiment
    case = next(case for case in cases if not case["classic_replay_tools"])
    config = _provider()
    monkeypatch.setattr(live, "resolve_config", lambda: config)
    monkeypatch.setattr(live, "_prices", lambda *args: ("USD", {"input": "2", "cache_read": "1", "output": "3"}))
    instance = live.LiveExperiment(root, {"S": 100})
    state = {"status": "running", "wave_limits": {str(case["wave"]): 100}, "usage": []}
    meter = UsageMeter(root / "state.json", state, f"{case['id']}/S", case["wave"])
    cancelled = []

    def start(*args, record_usage, provider, frozen_tools):
        assert provider is config
        record_usage({"input_tokens": 4, "output_tokens": 1, "total_tokens": 5})
        record_usage(None)
        record_usage(None)
        return SimpleNamespace(id="classic-fixture")

    monkeypatch.setattr(instance.classic, "start_run", start)
    monkeypatch.setattr(instance.classic, "cancel_run", cancelled.append)
    monkeypatch.setattr(instance, "_wait", lambda run_id: SimpleNamespace(
        total_input_tokens=4, total_output_tokens=1, token_source="provider", tasks=(),
    ))
    with pytest.raises(UnsettledUsage, match="incomplete final provider usage"):
        instance.run_arm("S", read_snapshot(root, case), "Question", meter)
    row, = _read(root / "state.json")["usage"]
    assert "tokens" not in row and row["observed"]["usage_unknown"] is True
    assert row["observed"]["llm_usage"]["total_tokens"] == 5
    assert row["observed"]["llm_usage"]["request_counts"] == {
        "submitted": 3, "receipts": 1, "unknown": 2,
    }
    assert cancelled == ["classic-fixture"]


def test_module_cli_uses_the_same_result_types_as_live_runners(experiment, monkeypatch, capsys):
    root, _ = experiment
    calls = []

    def confirmed(path, cases, limits, wave, reservations, *, arms, d1_worktree):
        assert path == root and wave == 1 and arms == ("A=",)
        calls.append(run_arms.ArmResult("Solo report."))
        return {"mode": "confirmed", "status": "wave_complete"}

    monkeypatch.setattr(run_arms, "_confirmed", confirmed)
    monkeypatch.setattr("sys.argv", ["run_arms", root.name, "--confirmed", "--wave", "1", "--arms", "A="])
    with pytest.warns(RuntimeWarning, match="found in sys.modules"):
        runpy.run_module(run_arms.__name__, run_name="__main__")
    assert calls == [run_arms.ArmResult("Solo report.")]
    assert json.loads(capsys.readouterr().out)["status"] == "wave_complete"
