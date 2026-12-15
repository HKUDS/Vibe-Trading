"""Offline positive and negative coverage for Desk experiment admission and accounting."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.desk_ab import live
from evals.desk_ab.binding import provider_binding
from evals.desk_ab.gate import evaluate
from evals.desk_ab.judge_pack import _report_text
from evals.desk_ab.run_arms import ARMS, ArmResult, UnsettledUsage, _run, main, run_wave
from evals.desk_ab.snapshot import _read, _write
from src.providers.settings import resolve_config
from src.run_store.models import RunStatus, SwarmRun
from src.run_store.store import SwarmStore

from .test_desk_ab import IDENTITY, _blind_scores, _charge, _report, experiment as experiment


@pytest.mark.parametrize("failed", [False, True])
def test_four_arm_gate_keeps_failed_empty_report_in_denominator(experiment, failed):
    root, cases = experiment

    def runner(arm, snapshot, prompt, meter):
        _charge(meter, paid="0.30" if arm == "D2" else "1")
        if failed and arm in {"A", "D1"} and snapshot["case"] == cases[0]:
            return ArmResult("", "failed")
        return _report(arm, snapshot)

    state = run_wave(root, cases, {1: 100, 2: 100}, runner, **IDENTITY)
    packets, key, scores = _blind_scores(root, cases, state)
    outcome = evaluate(root, cases, state, key, scores)
    assert outcome["release_passed"]
    assert outcome["four_arm_gate"]["passed"] is (not failed)
    assert outcome["passed"] is (not failed)
    assert all(sum(len(pair["reports"]) for pair in p["pairs"]) == 24 - 2 * failed for p in packets.values())
    for arm in ARMS:
        arm_result = outcome["four_arm_gate"]["arms"][arm]
        failures = int(failed and arm in {"A", "D1"})
        assert arm_result["scheduled"] == 6 and arm_result["failed"] == failures
        assert arm_result["pending_or_missing"] == 0
        assert outcome["cases"][cases[0]["id"]][arm]["score"] == (
            "0" if failures else "8.00" if arm == "D2" else "8.5"
        )
        assert arm_result["failure_rate"] == str(Decimal(failures) / 6)


def test_blind_renderer_normalizes_supported_styles_without_removing_claims():
    assert _report_text("AAPL rose [E12]. **Unverified**", ()).strip() == "AAPL rose [source]."
    assert _report_text("AAPL rose.\n\n> [E12] · Unverified — `2%`", ()) == "AAPL rose. [source]"
    assert _report_text(
        "AAPL rose [3]. **未核实**\n\n<!-- desk-evidence -->\n\n## Evidence\n\n"
        "- [3] SEC filing · 10-K · 2026-10-01 · `archive-id`", (),
    ) == "AAPL rose [source: SEC filing · 10-K · 2026-10-01]."
    assert _report_text("AAPL rose[^opaque].\n\n[^opaque]: SEC filing\n    published October 1", ()) == (
        "AAPL rose[source: SEC filing published October 1]."
    )
    assert _report_text("Unverified rumors remain a research gap. [SEC](https://sec.gov)", ()) == (
        "Unverified rumors remain a research gap. [SEC](https://sec.gov)"
    )


def test_pair_arm_is_listed_and_requires_registered_coverage(experiment, monkeypatch, capsys):
    root, _ = experiment
    monkeypatch.setattr("sys.argv", ["run_arms", root.name, "--arms", "A=,D2"])
    main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["arms"] == ["A=", "D2"]
    assert plan["reservation_per_run"]["A="] == plan["reservation_per_run"]["D2"]
    for case in plan["disclosure"].values():
        rows = case["arms"]
        assert "read_evidence" in rows["A="]["pairing"]
        assert rows["A="]["actual_token_ceiling"] == rows["D2"]["actual_token_ceiling"]
        assert rows["A="]["report_reserve_tokens"] == rows["D2"]["report_reserve_tokens"]
        assert "backtest_declarative" in rows["D2"]["tools"]["lead"]
        d2_tools = {name for names in rows["D2"]["tools"].values() for name in names}
        assert set(rows["A="]["tools"]["solo"]) == d2_tools - {"delegate"}
        assert rows["A="]["skills"]["solo"]
    monkeypatch.setattr("sys.argv", ["run_arms", root.name, "--arms", "A=", "--confirmed", "--wave", "1"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "requires public-market coverage" in capsys.readouterr().err
    assert not (root / "state.json").is_file()


def _provider():
    return resolve_config(environment={
        "LANGCHAIN_PROVIDER": "openai", "LANGCHAIN_MODEL_NAME": "desk-fixture",
        "OPENAI_API_KEY": "test-key-only", "OPENAI_BASE_URL": "https://user:password@first.invalid/v1?key=private",
        "LANGCHAIN_TEMPERATURE": "0.2", "LANGCHAIN_REASONING_EFFORT": "high",
    })


@pytest.mark.parametrize("change", ["scheme", "host", "port", "path", "backend", "temperature", "reasoning", "runner"])
def test_binding_rejects_drift_before_disclosure_or_dispatch(experiment, change):
    root, all_cases = experiment
    cases = all_cases[:1]
    config = _provider()
    binding = {"provider_snapshot": provider_binding(config), "runner": {"head": "old"}}
    state_json = json.dumps(binding)
    assert binding["provider_snapshot"]["endpoint_host"] == "first.invalid"
    assert all(secret not in state_json for secret in ("test-key-only", "password", "?key", "/v1"))
    limits = {str(cases[0]["wave"]): 100}
    identity = [config.provider, config.model, "USD"]
    dispatched = []

    def runner(arm, snapshot, prompt, meter):
        dispatched.append(arm)
        receipt = meter.reserve(10)
        meter.settle(receipt, {"provider": config.provider, "model": config.model,
                               "input_tokens": 5, "output_tokens": 1, "total_tokens": 6}, paid="0", currency="USD")
        return _report(arm, snapshot)

    state = _run(root, cases, limits, runner, identity, None, arms=("A",), live_binding=binding)
    assert state["status"] == "complete" and dispatched == ["A"]
    _run(root, cases, limits, runner, identity, None, arms=("A",), live_binding=binding)
    assert dispatched == ["A"]
    changes = {
        "scheme": replace(config, base_url="http://first.invalid/v1"),
        "host": replace(config, base_url="https://second.invalid/v1"),
        "port": replace(config, base_url="https://first.invalid:8443/v1"),
        "path": replace(config, base_url="https://first.invalid/v2"),
        "backend": replace(config, backend="anthropic"),
        "temperature": replace(config, options=config.options.model_copy(update={"langchain_temperature": 0.5})),
        "reasoning": replace(config, options=config.options.model_copy(update={"langchain_reasoning_effort": "low"})),
        "runner": config,
    }
    changed = {"provider_snapshot": provider_binding(changes[change]),
               "runner": {"head": "new" if change == "runner" else "old"}}
    with pytest.raises(ValueError, match="same experiment"):
        _run(root, cases, limits, runner, identity, None, arms=("A",), live_binding=changed,
             disclose=lambda *args: pytest.fail("Drift must be checked before preflight"))
    assert dispatched == ["A"] and _read(root / "state.json")["live_binding"] == binding


def _desk_usage(tokens, requests, unknown=0):
    return {
        "input_tokens": tokens - 1, "output_tokens": 1, "total_tokens": tokens,
        "cache_read_tokens": 1, "cache_creation_tokens": 0,
        "requests": requests, "unavailable_requests": unknown,
    }


@pytest.mark.parametrize("ending", ["settled", "partial_unknown", "timeout", "already_settled"])
def test_d2_recovery_persists_progress_without_replaying(experiment, monkeypatch, ending):
    root, all_cases = experiment
    cases = all_cases[:1]
    identity = [*IDENTITY.values(), "USD"]
    wave = cases[0]["wave"]
    limits = {str(wave): 100}
    binding = {"test": "crash recovery"}
    run_id = "abc123"
    store = SwarmStore(root / "desk-runs")
    created = datetime.now(timezone.utc).isoformat()
    run = SwarmRun(id=run_id, preset_name="fixture", status=RunStatus.running, kind="desk",
                   provider=IDENTITY["provider"], model=IDENTITY["model"], created_at=created)
    journal = store.create_run(run) / live._USAGE
    _write(journal, _desk_usage(7, 1))
    monkeypatch.setattr(live, "swarm_runs_root", lambda: store.base_dir)
    instance = object.__new__(live.LiveExperiment)
    instance.identity = identity
    instance.rates = {"input": "2", "cache_read": "1", "output": "3"}
    instance.wait_seconds = 1

    def interrupted(arm, snapshot, prompt, meter):
        index = meter.reserve(30)
        meter.bind_run(index, run_id, cold_start_seconds=0.1)
        if ending == "already_settled":
            usage = {**IDENTITY, **_desk_usage(9, 2)}
            meter.settle(index, usage, paid="0.000018", currency="USD")
        raise UnsettledUsage("simulated interruption")

    state = _run(root, cases, limits, interrupted, identity, None, arms=("D2",), live_binding=binding)
    assert state["status"] == "unsettled"
    clock = [0.0]
    seen = []

    def finish(run_status=RunStatus.completed):
        run.status, run.completed_at = run_status, created
        _write(journal, _desk_usage(9, 2, int(ending == "partial_unknown")))
        store.update_run(run)

    def poll(_):
        receipt = _read(root / "state.json")["usage"][0]
        assert "tokens" not in receipt and receipt["reserved"] == 30
        assert receipt["observed"]["usage_unknown"]
        assert receipt["observed"]["llm_usage"]["total_tokens"] == 7
        seen.append(receipt["run_id"])
        clock[0] += 1.0
        if ending == "settled":
            finish()
        elif ending == "partial_unknown":
            finish(RunStatus.failed)

    if ending == "already_settled":
        finish()
    monkeypatch.setattr(live, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=poll))
    view = SimpleNamespace(report_markdown="" if ending == "partial_unknown" else "Recovered report.",
                           status="failed" if ending == "partial_unknown" else "complete", unverified_count=0, proposed_count=0, derived_count=0,
                           subtasks=({"step_id": "one"}, {"step_id": "one"}, {"step_id": "two"}))
    monkeypatch.setattr(live, "read_desk_run", lambda key: view if key == run_id else pytest.fail("Wrong run"))

    def replay(*args):
        pytest.fail("Resuming an attached D2 run must never dispatch a new arm")

    for _ in range(2):
        state = _run(root, cases, limits, replay, identity, None, arms=("D2",), live_binding=binding,
                     recover=instance.recover_d2)
        assert len(state["usage"]) == 1
        receipt = state["usage"][0]
        job = state["jobs"][f"{cases[0]['id']}/D2"]
        if ending in {"settled", "already_settled"}:
            assert state["status"] == "complete" and receipt["tokens"] == 9
            assert job["report"] == view.report_markdown
            assert (job["subagents"], job["worker_attempts"], job["cold_start_seconds"]) == (2, 3, 0.1)
        else:
            assert state["status"] == "unsettled" and "tokens" not in receipt
            usage = receipt["observed"]["llm_usage"]
            assert usage["total_tokens"] == (9 if ending == "partial_unknown" else 7)
            assert receipt["observed"]["usage_unknown"] and receipt["observed"]["paid"] is not None
            assert usage["request_counts"]["unknown"] == int(ending == "partial_unknown")
            if ending == "partial_unknown":
                summary = evaluate(root, cases, state)["four_arm_gate"]["arms"]["D2"]
                assert summary["failed"] == 1 and summary["mean_score"] == "0"
    if ending == "already_settled":
        assert not seen
    else:
        assert seen and set(seen) == {run_id}


@pytest.fixture
def d1_archive(tmp_path, monkeypatch):
    import io
    import subprocess
    import tarfile

    from evals.desk_ab.archive import d1 as legacy

    archive = tmp_path / "archive"
    packed = subprocess.check_output(
        ["git", "archive", legacy.REVISION, "agent/src", "agent/evals"],
        cwd=Path(__file__).resolve().parents[3],
    )
    with tarfile.open(fileobj=io.BytesIO(packed)) as snapshot:
        snapshot.extractall(archive, filter="data")
    monkeypatch.setattr(legacy, "verify_d1_worktree", lambda path: archive)
    return archive


def test_disclosure_uses_custom_snapshot_from_stdin(experiment, d1_archive, monkeypatch):
    from evals.desk_ab.archive import d1 as legacy
    from evals.desk_ab.snapshot import read_snapshot
    from src.providers.settings import ModelOptions, ProviderConfig

    root, cases = experiment
    model = "deepseek-v4-1-flash-261017"
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "custom")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "stale-ambient-model")
    wire = ProviderConfig(
        provider="custom", model=model, backend="openai_compatible",
        base_url="https://example.invalid/v1", api_key="offline-test-key",
        options=ModelOptions(LANGCHAIN_PROVIDER="custom", LANGCHAIN_MODEL_NAME=model),
    )
    monkeypatch.setattr(live, "resolve_config", lambda: wire)
    prohibit_network = """
import sys

network_attempts = []

def prohibit_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        network_attempts.append(event)
        raise AssertionError(f"Unexpected network event: {event}")

sys.addaudithook(prohibit_network)
"""
    monkeypatch.setattr(legacy, "_DISCLOSE", prohibit_network + legacy._DISCLOSE + "\nassert not network_attempts\n")
    instance = live.LiveExperiment(root, {"D1": 600_000}, d1_worktree=d1_archive)
    case = next(case for case in cases if case["family"] == "crypto_research")
    row = legacy.disclose_d1(instance, [read_snapshot(root, case)])[case["id"]]
    assert row["reservation_tokens"] == 600_000 and row["actual_token_ceiling"] > 0
    assert row["roles"] and any("get_market_data" in names for names in row["tools"].values())
    assert not (root.parent.parent / "custom-llm-providers.json").exists()


def test_disclosure_uses_archived_tool_scopes_and_rejects_child_provider_drift(
    experiment, d1_archive, tmp_path, monkeypatch,
):
    from evals.desk_ab.archive import d1 as legacy
    from evals.desk_ab.snapshot import read_snapshot
    from src.config.accessor import reset_env_config

    root, cases = experiment
    archive = d1_archive
    tariff = 'currency: USD\nproviders:\n  openai:\n    desk-fixture: {input: "2", cache_read: "1", output: "3"}\n'
    archived_prices = archive / "agent" / "evals" / "desk_ab" / "prices.yaml"
    archived_prices.write_text(tariff, encoding="utf-8")
    prices = tmp_path / "fixture-prices.yaml"
    prices.write_text(tariff, encoding="utf-8")
    config = _provider()
    for key, value in config.environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(live, "PRICES_PATH", prices)
    reset_env_config()
    try:
        # Use the production pinning and subprocess, with the clean git archive
        # materialized in the fixture rather than creating a Git worktree.
        instance = live.LiveExperiment(root, dict.fromkeys(ARMS, 600_000), d1_worktree=archive)
        selected = [case for case in cases if case["family"] == "crypto_research"][:1]
        active = tuple(arm for arm in ARMS if arm != "S")
        table = instance.disclose(selected, active)[selected[0]["id"]]["arms"]
        assert set(table) == set(active)
        assert table["D1"]["actual_token_ceiling"] > 0 and table["D1"]["roles"]
        assert "delegate" in table["D2"]["tools"]["lead"] and "delegate" not in table["A"]["tools"]["solo"]
        assert table["A"]["actual_token_ceiling"] == table["D2"]["actual_token_ceiling"]
        assert all("get_market_data" in {tool for tools in row["tools"].values() for tool in tools} for row in table.values())
        # Use the real isolated archive adapter and meters with scripted outcomes
        # at the callback boundary. The aggregated raw "calls" field is incidental.
        script = """
from src.swarm.models import RunStatus, SwarmRun

def scripted(self, arm, snapshot, prompt, meter, **kwargs):
    account = archive._RunAccount(meter, self.reservations[arm], self.identity, self.rates)
    account.record({"input_tokens": 4, "output_tokens": 1, "total_tokens": 5, "calls": 3})
    account.record(None, no_response=True)
    if prompt == "unknown":
        account.record(None)
    account.finish(expected=5)
    run = SwarmRun(id="fixture", preset_name="fixture", status=RunStatus.completed,
                   created_at="2026-10-01T00:00:00+00:00")
    self.store.create_run(run)
    return "Report from the archive."

LiveExperiment.run_arm = scripted
"""
        monkeypatch.setattr(legacy, "_WORKER", legacy._WORKER.replace(
            "root = Path(sys.argv[2])", script + "\nroot = Path(sys.argv[2])", 1,
        ))
        for unknown in (False, True):
            state = {"status": "running", "usage": [], "wave_limits": {"1": 600_000}, "identity": instance.identity}
            meter = live.UsageMeter(root / "state.json", state, "D1", 1)
            envelope = read_snapshot(root, selected[0])
            if unknown:
                with pytest.raises(ValueError, match="did not settle"):
                    legacy.run_d1(instance, envelope, "unknown", meter)
                assert "tokens" not in state["usage"][0]
                usage = state["usage"][0]["observed"]["llm_usage"]
            else:
                assert legacy.run_d1(instance, envelope, "known", meter).report == "Report from the archive."
                assert state["usage"][0]["tokens"] == 5
                usage = state["usage"][0]["llm_usage"]
            assert usage["request_counts"] == {"submitted": 1 + unknown, "receipts": 1, "unknown": int(unknown)}
        changed_options = config.options.model_copy(update={"langchain_reasoning_effort": "low"})
        instance.config = replace(config, options=changed_options)
        with pytest.raises(ValueError, match="D1 archive provider"):
            legacy.disclose_d1(instance, [read_snapshot(root, selected[0])])
    finally:
        reset_env_config()
