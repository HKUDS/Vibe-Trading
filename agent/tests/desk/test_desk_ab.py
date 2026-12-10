"""Offline rehearsal of the P6 paired experiment and its failure boundaries."""

from __future__ import annotations

import json
import random
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from evals.desk_ab.gate import evaluate
from evals.desk_ab.judge_pack import JUDGES, RUBRIC, build_packets
from evals.desk_ab.recompute import audit
from evals.desk_ab.run_arms import GLOBAL_TOKEN_LIMIT, run_wave
from evals.desk_ab.snapshot import freeze, load_plan, read_snapshot, run_path, tool_result


IDENTITY = {"provider": "fixture-provider", "model": "fixture-model"}


def _fixture_evidence(case):
    facts = {}
    for index, symbol in enumerate(case["symbols"]):
        for field, date_key, amount in [("close", "day", 110), ("prior_close", "previous", 100)]:
            facts[f"{symbol}.{field}"] = {
                "value": str(amount + 25 * index),
                "unit": "USDT" if symbol.endswith("-USDT") else "USD",
                "date": case[date_key], "source": "local fixture", "locator": f"fixture#{symbol}/{field}",
                "observed_at": f"{case[date_key]}T20:00:00Z",
                "available_at": f"{case[date_key]}T21:00:00Z",
            }
    return {
        "facts": facts,
        "tools": [{
            "name": "get_market_data", "arguments": {"symbols": case["symbols"], "end": case["day"]},
            "available_at": case["cutoff"], "fact_ids": list(facts),
            "result": {"rows": [fact["value"] for fact in facts.values()]},
        }],
    }


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    """Freeze the same six independent case inputs for both scripted arms."""
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    root = run_path("offline")
    assert root == tmp_path / ".vibe-trading" / "desk_ab" / "offline"
    cases, _ = load_plan()
    for case in cases:
        freeze(root, case, _fixture_evidence)
    return root, cases


def _report(arm, snapshot):
    name = "D**e**sk" if arm == "desk" else "classic Swarm"
    reasoning = "Counterargument limited." if arm == "desk" else "Counterargument included."
    lines = [
        f"# {name} report", f"**Arm**: {arm}", "<!-- internal: Swarm fallback -->",
        "[Report file](file:///Users/private/raw-report.md)", reasoning, "", "```figures",
    ]
    for identifier, metric in snapshot["case"]["metrics"].items():
        # Independently fixed expected values of the fixture, without using the audit implementation.
        close = {"AAPL.US": "110", "SPY.US": "135", "BTC-USDT": "110", "ETH-USDT": "135"}
        operation = metric["operation"]
        if operation == "value":
            value, role = close[metric["facts"][0].rsplit(".", 1)[0]], "observed"
        else:
            value, role = ("10.000" if operation == "return" else "2.000"), "derived"
        unit = metric["unit"]
        display = f"{value}{unit}" if unit in {"%", "pp"} else f"{value} {unit}"
        lines.append(f"{display} | {role} | historical figure | {identifier}")
    return "\n".join([*lines, "```"])


def _charge(meter, *, reserve=8, used=6, paid="1"):
    receipt = meter.reserve(reserve)
    meter.settle(
        receipt, {**IDENTITY, "input_tokens": used, "output_tokens": 0, "total_tokens": used},
        paid=paid, currency="USD",
    )


def _runner(calls, *, desk_paid="0.30", reserve=8, used=6):
    def run(arm, snapshot, prompt, meter):
        case = snapshot["case"]
        _charge(meter, reserve=reserve, used=used, paid=desk_paid if arm == "desk" else "1.00")
        calls.append((case["id"], arm, snapshot["sha256"], prompt))
        payload = tool_result(snapshot, "get_market_data", {"end": case["day"], "symbols": case["symbols"]})
        assert payload["rows"] and case["cutoff"] in prompt
        return _report(arm, snapshot)
    return run


def _judge(packet, *, baseline, penalty):
    return {
        item["id"]: {
            criterion: str(baseline - penalty if "limited" in item["report"] else baseline)
            for criterion in packet["rubric"]
        }
        for pair in packet["pairs"] for item in pair["reports"]
    }


def _blind_scores(root, cases, state, *, penalty="0.50"):
    packets, key = build_packets(root, cases, state, rng=random.Random(54))
    scores = {
        JUDGES[0]: _judge(packets[JUDGES[0]], baseline=Decimal("8"), penalty=Decimal(penalty)),
        JUDGES[1]: _judge(packets[JUDGES[1]], baseline=Decimal("9"), penalty=Decimal(penalty)),
    }
    return packets, key, scores


def test_dry_run_six_pairs_and_two_blind_judges(experiment):
    root, cases = experiment
    calls = []
    first = run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), wave=1, **IDENTITY)
    assert first["status"] == "wave_complete"
    assert len(calls) == 6
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), wave=2, **IDENTITY)
    assert state["status"] == "complete"
    assert len(calls) == 12
    assert [arm for _, arm, _, _ in calls[:4]] == ["swarm", "desk", "desk", "swarm"]
    assert all(calls[index][2:] == calls[index + 1][2:] for index in range(0, len(calls), 2))
    assert all(row["llm_usage"]["provider"] == IDENTITY["provider"] for row in state["usage"])
    packets, key, scores = _blind_scores(root, cases, state)
    assert set(packets) == set(JUDGES) and set(RUBRIC) == {"accuracy", "traceability", "reasoning", "actionability"}
    assert set(key["mappings"][JUDGES[0]]).isdisjoint(key["mappings"][JUDGES[1]])
    for packet in packets.values():
        public = json.dumps(packet)
        assert not re.search(r"\b(?:desk|swarm)\b|D\*\*e\*\*sk|/Users/|fixture-provider|run_id", public, re.I)
        assert all(len(pair["reports"]) == 2 for pair in packet["pairs"])
    orders = [
        {pair["question"] + pair["date"]: key["mappings"][judge][pair["reports"][0]["id"]]
         for pair in packets[judge]["pairs"]}
        for judge in JUDGES
    ]
    assert any(orders[0][case] != orders[1][case] for case in orders[0])
    result = evaluate(root, cases, state, key, scores)
    assert result["passed"] and result["mode"] == "dry-run"
    assert len(result["cases"]) == 6
    assert all(row["desk_mean"] == "8.00" and row["swarm_mean"] == "8.5" for row in result["tasks"].values())


@pytest.mark.parametrize(
    ("penalty", "paid", "score_ok", "paid_ok"),
    [("0.50", "0.30", True, True), ("0.51", "0.30", False, True), ("0.50", "0.3001", True, False)],
)
def test_gate_exact_and_just_outside_boundaries(experiment, penalty, paid, score_ok, paid_ok):
    root, cases = experiment
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner([], desk_paid=paid), **IDENTITY)
    _, key, scores = _blind_scores(root, cases, state, penalty=penalty)
    result = evaluate(root, cases, state, key, scores)
    assert result["passed"] is (score_ok and paid_ok)
    assert all(row["score_ok"] is score_ok and row["paid_ok"] is paid_ok for row in result["tasks"].values())


def test_gate_requires_clean_desk_audits_and_two_complete_judges(experiment):
    root, cases = experiment
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner([]), **IDENTITY)
    family = cases[0]["family"]
    job = state["jobs"][f"{cases[0]['id']}/desk"]
    job["report"] = job["report"].replace("110 USD", "109 USD") + "\n<tool_calls>"
    _, key, scores = _blind_scores(root, cases, state)
    result = evaluate(root, cases, state, key, scores)
    assert not result["passed"]
    assert result["tasks"][family]["desk_major_errors"] == 1
    assert result["tasks"][family]["desk_tool_leaks"] == 1
    del scores[JUDGES[1]]
    incomplete = evaluate(root, cases, state, key, scores)
    assert not incomplete["passed"]
    assert not any(row["complete"] for row in incomplete["tasks"].values())


def test_wave_limit_stops_before_second_call_and_resumes_without_replaying_completed_arm(experiment):
    root, cases = experiment
    calls = []
    state = run_wave(root, cases, {1: 10, 2: 100}, _runner(calls), wave=1, **IDENTITY)
    assert state["status"] == "budget_stopped"
    assert state["budget_stop"]["scope"] == "wave"
    assert len(calls) == len(state["usage"]) == 1
    assert json.loads((root / "state.json").read_text()) == state
    first = calls[0]
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), **IDENTITY)
    assert state["status"] == "complete" and len(calls) == 12 and calls.count(first) == 1
    assert len(state["usage"]) == 12


def test_global_limit_across_waves(experiment):
    root, cases = experiment
    cases = [cases[0], cases[-1]]
    calls = []

    def run(arm, snapshot, prompt, meter):
        used = 25_000_000 if snapshot["case"]["wave"] == 1 else 25_000_001
        _charge(meter, reserve=used, used=used)
        calls.append(arm)
        return _report(arm, snapshot)

    state = run_wave(root, cases, {1: GLOBAL_TOKEN_LIMIT, 2: GLOBAL_TOKEN_LIMIT}, run, **IDENTITY)
    assert state["status"] == "budget_stopped"
    assert state["budget_stop"]["scope"] == "global"
    assert len(calls) == 3
    assert sum(row["tokens"] for row in state["usage"]) == 75_000_001
    assert not evaluate(root, cases, state)["passed"]


def test_pending_attempt_is_not_replayed_or_freed(experiment):
    root, cases = experiment

    def interrupted(arm, snapshot, prompt, meter):
        meter.reserve(8)
        raise RuntimeError("interrupted before settlement")

    with pytest.raises(RuntimeError, match="interrupted before settlement"):
        run_wave(root, cases, {1: 100, 2: 100}, interrupted, **IDENTITY)
    calls = []
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), **IDENTITY)
    assert state["status"] == "unsettled"
    assert [row["reserved"] for row in state["usage"]] == [8]
    assert not calls


def test_reservation_breach_records_actual_usage_and_blocks_resume(experiment):
    root, cases = experiment
    calls = []
    state = run_wave(root, cases, {1: 100, 2: 100}, _runner(calls, reserve=5, used=6), **IDENTITY)
    assert state["status"] == "budget_breached"
    assert state["usage"][0]["tokens"] == 6
    assert run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), **IDENTITY) == state
    assert not calls


def test_freeze_reuse_tamper_and_replay_miss(experiment):
    root, cases = experiment
    case = cases[0]
    snapshot = freeze(root, case, lambda _: pytest.fail("Already frozen"))
    assert snapshot == read_snapshot(root, case)
    with pytest.raises(KeyError, match="No frozen receipt"):
        tool_result(snapshot, "get_market_data", {})
    path = root / "evidence" / f"{case['id']}.json"
    path.write_text(path.read_text().replace("local fixture", "tampered"))
    with pytest.raises(ValueError, match="Invalid snapshot binding"):
        read_snapshot(root, case)


def test_concurrent_freeze_reads_source_once(experiment):
    root, cases = experiment
    case = cases[0]
    fetched = []

    def fetch(requested):
        fetched.append(requested["id"])
        return _fixture_evidence(requested)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(freeze, root / "race", case, fetch)
        second = workers.submit(freeze, root / "race", case, fetch)
        assert first.result() == second.result()
    assert fetched == [case["id"]]


def test_freeze_rejects_missing_fact_and_future_availability(experiment):
    root, cases = experiment
    case = cases[0]
    incomplete = _fixture_evidence(case)
    incomplete["facts"].pop("SPY.US.close")
    with pytest.raises(ValueError, match="Missing frozen facts"):
        freeze(root / "missing", case, lambda _: incomplete)
    future = _fixture_evidence(case)
    future["facts"]["SPY.US.close"]["available_at"] = "2026-11-15T20:00:00Z"
    with pytest.raises(ValueError, match="outside the cutoff"):
        freeze(root / "future", case, lambda _: future)


@pytest.mark.parametrize("leak", ["<｜DSML｜invoke", "&lt;tool_calls&gt;", '{"type":"function_call"}'])
def test_audit_detects_bad_number_and_tool_call_even_if_wrapped(experiment, leak):
    root, cases = experiment
    snapshot = read_snapshot(root, cases[0])
    report = _report("desk", snapshot).replace("110 USD", "109 USD")
    result = audit(f"{report}\nA separate claim says 29.3%.\n`{leak}`", snapshot)
    assert {issue["code"] for issue in result["major_errors"]} == {"metric_mismatch", "undeclared_prose_figure"}
    assert result["tool_leaks"] == ["unparsed_tool_call"]


def test_cli_defaults_to_dry_run_and_blocks_confirmed(experiment, monkeypatch, capsys):
    from evals.desk_ab.run_arms import main

    root, _ = experiment
    monkeypatch.setattr("sys.argv", ["run_arms", "offline"])
    main()
    assert json.loads(capsys.readouterr().out)["mode"] == "dry-run"
    assert not (root / "state.json").exists()
    monkeypatch.setattr("sys.argv", ["run_arms", "offline", "--confirmed"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "STOP" in capsys.readouterr().err
