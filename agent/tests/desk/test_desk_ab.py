"""Offline rehearsal of the P6 paired experiment and its failure boundaries."""

from __future__ import annotations

import json
import os
import random
import re
import socket
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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


def test_resume_rejects_a_replaced_package_before_dispatching_the_second_arm(experiment):
    root, cases = experiment
    calls = []
    assert run_wave(root, cases, {1: 8, 2: 100}, _runner(calls), **IDENTITY)["status"] == "budget_stopped"
    case = cases[0]
    (root / "evidence" / f"{case['id']}.json").unlink()

    def changed_evidence(case):
        evidence = _fixture_evidence(case)
        evidence["facts"]["AAPL.US.close"]["value"] = "111"
        evidence["tools"][0]["result"]["rows"][0] = "111"
        return evidence

    freeze(root, case, changed_evidence)
    with pytest.raises(ValueError, match="Resume snapshot changed"):
        run_wave(root, cases, {1: 100, 2: 100}, _runner(calls), **IDENTITY)
    assert len(calls) == 1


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


def test_cli_defaults_to_full_plan_and_requires_online_coverage(experiment, monkeypatch, capsys):
    from evals.desk_ab.run_arms import main

    root, _ = experiment
    monkeypatch.setattr("sys.argv", ["run_arms", "offline"])
    main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["mode"] == "dry-run"
    assert plan["reservation_per_run"] == {"swarm": 12_000_000, "desk": 3_000_000, "judge": 1_000_000}
    assert [(row["runs"], row["reserved_tokens"]) for row in plan["waves"]] == [
        ({"swarm": 3, "desk": 3, "judge": 0}, 45_000_000),
        ({"swarm": 3, "desk": 3, "judge": 2}, 47_000_000),
    ]
    assert plan["total_planned_tokens"] == 92_000_000 <= plan["global_token_limit"]
    assert not (root / "state.json").exists()
    monkeypatch.setattr("sys.argv", ["run_arms", "offline", "--confirmed", "--wave", "1"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "requires public-market coverage" in capsys.readouterr().err
    assert not (root / "state.json").exists()


def test_okx_snapshot_requires_all_utc_hours_and_uses_final_close():
    from evals.desk_ab.snapshot import market_evidence

    case = next(case for case in load_plan()[0] if case["family"] == "crypto_research")
    missing_hour = False

    def hourly(**kwargs):
        assert kwargs["source"] == "okx" and kwargs["interval"] == "1H"
        assert kwargs["start_date"] == case["previous"] and kwargs["end_date"] == case["day"]
        symbol = kwargs["codes"][0]
        start = datetime.combine(datetime.fromisoformat(case["previous"]), time())
        return {
            "_provenance": {symbol: {"source": "okx"}},
            symbol: [
                {"trade_date": (start + timedelta(hours=hour)).isoformat(), "close": 1000 + hour}
                for hour in range(48) if not missing_hour or hour != 24
            ],
        }

    evidence = market_evidence(case, hourly)
    assert evidence["facts"]["BTC-USDT.prior_close"]["value"] == "1023"
    assert evidence["facts"]["BTC-USDT.close"]["value"] == "1047"
    assert datetime.fromisoformat(evidence["facts"]["BTC-USDT.close"]["available_at"]) == datetime.fromisoformat(
        case["cutoff"]
    )
    missing_hour = True
    with pytest.raises(ValueError, match="missing BTC-USDT 1H bars"):
        market_evidence(case, hourly)


def test_equity_snapshot_reaches_raw_sina_reader_without_fallback(monkeypatch):
    import pandas as pd

    from backtest.loaders.sina_loader import DataLoader
    from evals.desk_ab.snapshot import market_evidence

    case = load_plan()[0][0]
    requests = []

    def recorded(self, codes, start_date, end_date, *, interval):
        requests.append((codes[0], start_date, end_date, interval))
        if codes == ["SPY.US"]:
            return {}
        frame = pd.DataFrame(
            {"open": [100, 101], "high": [102, 103], "low": [98, 100], "close": [101, 102], "volume": [25, 50]},
            index=pd.DatetimeIndex([start_date, end_date], name="trade_date"),
        )
        return {codes[0]: frame}

    monkeypatch.setattr(DataLoader, "fetch", recorded)
    with pytest.raises(ValueError, match="missing sina coverage or provenance for SPY.US"):
        market_evidence(case)
    assert requests == [(symbol, case["previous"], case["day"], "1D") for symbol in case["symbols"]]


def test_run_level_accounting_charges_cached_input_and_counts_overrun(experiment):
    from evals.desk_ab.live import _RunAccount

    root, cases = experiment
    cancelled = []
    issued = []

    def runner(arm, snapshot, prompt, meter):
        issued.append(arm)
        account = _RunAccount(meter, 10, [*IDENTITY.values(), "USD"], {
            "input": "2", "cache_read": "0.5", "cache_write": "3", "output": "4",
        })
        account.bind_cancel(lambda: cancelled.append(arm))
        account.record({
            "input_tokens": 8, "output_tokens": 3, "total_tokens": 11,
            "input_token_details": {"cache_read": 4, "cache_creation": 2},
        })
        account.finish()
        pytest.fail("An overrun continued execution")

    state = run_wave(root, cases, {1: 100, 2: 100}, runner, **IDENTITY)
    assert state["status"] == "budget_breached"
    assert cancelled == issued == ["swarm"]
    assert state["usage"][0]["tokens"] == 11
    assert Decimal(state["usage"][0]["paid"]) == Decimal("0.000024")


def test_verified_tariff_required_and_cache_read_rate_loaded(tmp_path):
    from evals.desk_ab.live import _prices

    prices = tmp_path / "prices.yaml"
    prices.write_text("currency: USD\nproviders: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing verified tariff"):
        _prices(prices, "provider", "model")
    prices.write_text(
        'currency: USD\nproviders: {provider: {model: {input: "2", cache_read: "0.25", output: "4"}}}\n',
        encoding="utf-8",
    )
    assert _prices(prices, "provider", "model") == ("USD", {"input": "2", "cache_read": "0.25", "output": "4"})


def test_real_entrypoints_send_the_same_first_question_bytes(tmp_path, monkeypatch, expanded_equity):
    from evals.desk_ab import live
    from evals.desk_ab.recompute import report_instruction
    from evals.desk_ab.run_arms import _run
    from src.config.accessor import reset_env_config
    from src.desk import model_client
    from src.kernel.contracts import LLMResponse, ToolCallRequest
    from src.providers.settings import resolve_config
    from src.swarm import node, runtime

    settings = {
        "LANGCHAIN_PROVIDER": "openai", "LANGCHAIN_MODEL_NAME": "desk-ab-test",
        "OPENAI_API_KEY": "sk-fixture-only", "OPENAI_BASE_URL": "https://invalid.invalid/v1",
    }
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    reset_env_config()
    monkeypatch.setattr(runtime, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(live, "resolve_config", lambda: resolve_config(environment=settings))
    monkeypatch.setattr(live, "_prices", lambda *args: ("USD", {"input": "1", "cache_read": "0.5", "output": "2"}))
    case, collect = expanded_equity
    envelope = freeze(tmp_path, case, lambda _: collect(_sample_filing))
    prompt = report_instruction(case)
    observed = {"swarm": [], "desk": []}
    classic_schemas = []
    desk_filings = []
    judged = []
    usage = {"input_tokens": 31, "output_tokens": 19, "total_tokens": 50}

    def user(messages, arm):
        content = next(message["content"] for message in messages if message["role"] == "user")
        observed[arm].append(content.split("\n\n", 1)[0].encode("utf-8"))
        return content

    class ClassicTransport:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            user(messages, "swarm")
            classic_schemas.append(tuple(schema["function"]["name"] for schema in tools))
            return LLMResponse(content=_report("swarm", envelope), usage_metadata=usage, finish_reason="stop")

        def close(self):
            pass

    class DeskTransport:
        def chat(self, messages, *, tools):
            content = user(messages, "desk")
            assert "in the launch language (en)" in messages[0]["content"]
            if "Plan and execute research" in messages[0]["content"]:
                if len(messages) > 2:
                    return LLMResponse(content="{}", usage_metadata=usage)
                return LLMResponse(tool_calls=[
                    ToolCallRequest("collect-close", "get_market_data", {
                        "need_id": "security.price_history", "codes": ["AAPL.US"],
                        "start_date": case["day"], "end_date": case["day"],
                    }),
                ], usage_metadata=usage)
            if any(entry["function"]["name"] == "get_sec_filings" for entry in tools):
                if len(messages) == 2:
                    return LLMResponse(tool_calls=[
                        ToolCallRequest("frozen-filing", "get_sec_filings", {"ticker": "AAPL", "form": "10-K"}),
                    ], usage_metadata=usage)
                if messages[-1]["role"] == "tool":
                    desk_filings.append(json.loads(messages[-1]["content"]))
            ports = re.findall(r"(\w+) \(", content.split("## Output ports\n", 1)[1].split("\n", 1)[0])
            projection = json.loads(content.split("## Evidence\n", 1)[1].split("\n\n", 1)[0])
            price_ids = [row["evidence_id"] for row in projection["records"] if row["source"] == "get_market_data"]
            outputs = {
                key: {"text": _report("desk", envelope), "evidence_ids": price_ids} if key == "report_md"
                else {"text": "Frozen inputs reviewed.", "evidence_ids": []}
                for key in ports
            }
            return LLMResponse(content=json.dumps({"outputs": outputs}), usage_metadata=usage)

        def close(self):
            pass

    class JudgeTransport:
        def chat(self, messages, **kwargs):
            prompt = json.loads(messages[0]["content"])
            judged.append(prompt)
            result = _judge(prompt, baseline=8, penalty=0)
            return LLMResponse(content=json.dumps(result), usage_metadata=usage)

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ClassicTransport())
    monkeypatch.setattr(model_client, "ChatLLM", lambda **kwargs: DeskTransport())
    monkeypatch.setattr(live, "ChatLLM", lambda **kwargs: JudgeTransport())
    try:
        experiment = live.LiveExperiment(tmp_path, {"swarm": 12_000_000, "desk": 3_000_000, "judge": 1_000_000})
        state = _run(
            tmp_path, [case], {"1": 17_000_000}, experiment.run_arm, experiment.identity, 1,
            live_binding=experiment.binding,
        )
        experiment.judge([case], state, 1)
        experiment.judge([case], state, 1)
    finally:
        reset_env_config()
    assert state["status"] == "complete"
    assert observed["swarm"] and observed["desk"]
    assert set(observed["swarm"] + observed["desk"]) == {prompt.encode("utf-8")}
    assert case["question"].encode("utf-8") in observed["swarm"][0]
    filing, = desk_filings
    assert filing == tool_result(envelope, "get_sec_filings", {"ticker": "AAPL", "form": "10-K"})
    recorded = {
        event.task_id: tuple(event.data["tools"])
        for run in experiment.store.list_runs() for event in experiment.store.read_events(run.id)
        if event.type == "worker_frozen_tools"
    }
    assert set(recorded) == {"task-macro", "task-sector", "task-stock", "task-aggregate"}
    assert Counter(recorded.values()) == Counter(classic_schemas)
    assert {task for task, tools in recorded.items() if "get_sec_filings" in tools} == {"task-stock"}
    assert all("get_stock_news" not in tools for tools in recorded.values())
    assert all(row["tokens"] > 0 and Decimal(row["paid"]) > 0 for row in state["usage"])
    assert len(judged) == 2
    assert [row["job"] for row in state["usage"][-2:]] == list(JUDGES)
    assert [row["tokens"] for row in state["usage"][-2:]] == [50, 50]
    assert (tmp_path / "judge_scores.json").is_file()


@pytest.mark.parametrize("case", load_plan()[0], ids=lambda case: case["id"])
@pytest.mark.parametrize("coverage_mode", ["all", "one_row"])
def test_recorded_pack_desk_role_replay(case, coverage_mode, tmp_path, monkeypatch):
    """Run the Desk arm with a mock provider and read every page from its frozen role capability."""
    from evals.desk_ab import live
    from evals.desk_ab.recompute import report_instruction
    from evals.desk_ab.run_arms import UsageMeter
    from src.config.accessor import reset_env_config
    from src.desk import model_client, runner
    from src.kernel.contracts import LLMResponse, ToolCallRequest
    from src.tools.get_fundamentals_tool import GetFundamentalsTool
    from src.tools.redaction import RESULT_SINK, redact_payload
    from src.providers.settings import ModelOptions, ProviderConfig

    archive = os.environ.get("DESK_AB_REPLAY_PACK")
    if not archive:
        pytest.skip("Set DESK_AB_REPLAY_PACK to the recorded experiment directory")
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    def forbid_network(*args, **kwargs):
        pytest.fail("The offline Desk arm attempted network I/O")

    monkeypatch.setattr(socket, "getaddrinfo", forbid_network)
    for method in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, method, forbid_network)

    snapshot = read_snapshot(Path(archive), case)
    book = snapshot["evidence"]
    committee_acceptance = case["id"] == "investment_committee__2026-10-06"
    usage = {"input_tokens": 31, "output_tokens": 19, "total_tokens": 50}
    prompt = report_instruction(case)
    config = ProviderConfig(
        provider="custom", model="deepseek-v4-1-flash-261017", backend="openai_compatible",
        base_url="https://desk.invalid/v1", options=ModelOptions(),
    )
    monkeypatch.setenv("LANGCHAIN_PROVIDER", config.provider)
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", config.model)
    monkeypatch.setattr(live, "resolve_config", lambda: config)
    reset_env_config()
    observed_outputs = []
    unchecked = []
    monkeypatch.setattr(runner, "_execute_desk_tool", lambda *args: unchecked.append(args) or "{}")
    collection_rounds = []
    documents = set()
    seen_feedback = []

    def collect(messages, tools):
        specs = []
        market = "get_market_data"
        sec = "get_sec_filings"
        price_need = "crypto.price_history" if case["family"] == "crypto_research" else "security.price_history"
        if len(messages) == 2:
            for symbol, intervals in book["prices"].items():
                for interval, entry in intervals.items():
                    need = price_need
                    if symbol == "SPY.US":
                        need = "market.benchmark_history"
                    start_date = entry["end_date"] if coverage_mode == "one_row" else entry["start_date"]
                    specs.append((market, need, {
                        "codes": [symbol], "interval": interval, "max_rows": 0,
                        "start_date": start_date, "end_date": entry["end_date"],
                    }))
                    if coverage_mode == "one_row":
                        break
                if coverage_mode == "one_row":
                    break
            for symbol in book["filings"]:
                specs.append((sec, "issuer.sec_filings", {"ticker": symbol}))
            # A model may return a name outside the supplied schema. Even a
            # declared need and a place in the built-in registry cannot grant it.
            forbidden_need = price_need if case["family"] == "crypto_research" else "security.valuation"
            specs.append(("get_fundamentals", forbidden_need, {"symbol": case["symbols"][0]}))
        else:
            state = json.loads(messages[-1]["content"])
            if coverage_mode == "one_row":
                assert state["missing_coverage"]
                assert not state["pending_pages"]
                seen_feedback.extend(state["feedback"])
                collection_rounds.append([])
                return LLMResponse(content="{}", usage_metadata=usage)
            for query in state["pending_pages"]:
                assert query["received"] > 0 and query["remaining"] > 0
                specs.append((query["tool"], query["need_id"], {
                    **query["arguments"], "offset": query["next_offset"],
                }))
            for row in state["evidence"]:
                for item in row.get("filings", ()):
                    accession = item["accession_number"]
                    if accession not in documents:
                        documents.add(accession)
                        specs.append((sec, row["need_id"], {
                            "ticker": row["arguments"]["ticker"].removesuffix(".US"), "accession_number": accession,
                        }))
            seen_feedback.extend(state["feedback"])
        names = {entry["function"]["name"] for entry in tools}
        assert market in names and "get_fundamentals" not in names
        assert "offset" in next(
            entry["function"]["parameters"]["properties"] for entry in tools if entry["function"]["name"] == market
        )
        collection_rounds.append(specs)
        if not specs:
            return LLMResponse(content="{}", usage_metadata=usage)
        return LLMResponse(usage_metadata=usage, tool_calls=[
            ToolCallRequest(f"collect-{len(collection_rounds)}-{index}", name, {"need_id": need, **args})
            for index, (name, need, args) in enumerate(specs)
        ])

    class DeskTransport:
        def __init__(self, *, snapshot, policy):
            self.max_output = snapshot.options.langchain_max_tokens

        def chat(self, messages, *, tools):
            system, first, *_ = messages
            assert "in the launch language (en)" in system["content"]
            assert first["content"].startswith(prompt + "\n\n")
            observed_outputs.append(self.max_output)
            body = first["content"]
            if "Plan and execute research" in system["content"]:
                return collect(messages, tools)
            if committee_acceptance and coverage_mode == "all":
                assert "Prefer answering on the first turn from the supplied evidence" in body
                if "Independent Risk Reviewer\n" in body:
                    assert "Give no proxy or hypothetical numbers for unmeasured metrics" in body
            if "## Debate\n" in body:
                if committee_acceptance and ", round 1" in body:
                    side = body.split("## Debate\n", 1)[1].partition(",")[0]
                    evidence, _ = json.JSONDecoder().raw_decode(body.split("## Evidence\n", 1)[1])
                    key = next(row["evidence_id"] for row in evidence["records"] if row["kind"] == "observation")
                    response = {"claims": [{
                        "claim_id": side, "text": "Reviewed a frozen observation.", "evidence_ids": [key],
                        "reversal_condition": "Reassess when evidence changes.",
                    }]}
                elif committee_acceptance:
                    sealed, _ = json.JSONDecoder().raw_decode(body.split("## Sealed opponent claims\n", 1)[1])
                    response = {"rebuttals": [{
                        "target_claim_id": item["claim_id"], "stance": "challenge",
                        "text": "Further evidence would strengthen the claim.", "evidence_ids": item["evidence_ids"],
                    } for item in sealed]}
                else:
                    response = {"claims": []} if ", round 1" in body else {"rebuttals": []}
            else:
                port_list = body.split("## Output ports\n", 1)[1].split("\n", 1)[0]
                response = {"outputs": {
                    name: {"text": "The frozen evidence was reviewed.", "evidence_ids": []}
                    for name in re.findall(r"(\w+) \(", port_list)
                }}
            return LLMResponse(content=json.dumps(response), usage_metadata=usage)

        def close(self):
            pass

    monkeypatch.setattr(model_client, "ChatLLM", DeskTransport)
    run_desk = live.run_desk
    clients = []

    def observe_launch(*args, **kwargs):
        clients.append(kwargs["model_client"])
        kwargs["registry"].register(GetFundamentalsTool())
        return run_desk(*args, **kwargs)

    monkeypatch.setattr(live, "run_desk", observe_launch)
    experiment = live.LiveExperiment(tmp_path, {"desk": 3_000_000})
    state = {
        "status": "running", "usage": [], "identity": experiment.identity,
        "wave_limits": {str(case["wave"]): 3_000_000},
    }
    meter = UsageMeter(tmp_path / "state.json", state, f"{case['id']}/desk", case["wave"])
    markdown = experiment.run_arm(
        "desk", snapshot, prompt, meter, actual_token_limit=600_000 if committee_acceptance else None,
    )
    assert "The frozen evidence was reviewed." in markdown
    assert state["usage"][0]["tokens"] == len(observed_outputs) * usage["total_tokens"]
    client, = clients
    report_limit = client._call_budgets["report"].output_tokens
    assert client._output_limit(report_limit) in observed_outputs
    cutoff = datetime.fromisoformat(case["cutoff"])

    def pages(name, args, paging_key):
        offset = 0
        while offset is not None:
            page = json.loads(client._execute_replay(cutoff, name, {**args, "offset": offset}))
            yield page
            next_offset = page[paging_key]["next_offset"]
            assert next_offset is None or next_offset > offset
            offset = next_offset

    assert not unchecked
    (run,) = experiment.store.list_runs()
    run_dir = experiment.store.run_dir(run.id)
    budget = json.loads((run_dir / "desk/budget.summary.json").read_text())
    assert budget["actual_token_limit"] == 600_000
    ledger = json.loads((run_dir / "desk/ledger.json").read_text())
    collect_result = json.loads((run_dir / "desk/nodes/collect.json").read_text())["result"]
    excluded = {item.need_id for item in client.frozen_replay.exclusions}
    assert {gap["need_id"] for gap in collect_result["gaps"] if gap["declared"]} == excluded
    for need in excluded:
        assert f"Unavailable in the frozen pack as of {cutoff.isoformat()} for {need}" in markdown
    if coverage_mode == "all" and not book["filings"]:
        assert len(collection_rounds) == 1
        assert any(row["source"] == "get_fundamentals" and row["kind"] == "failure"
                   and "not authorized" in row["value"]["error"] for row in ledger["snapshots"][0]["records"])
    else:
        assert len(collection_rounds) > 1
        assert any(row["tool"] == "get_fundamentals" and "not authorized" in row["error"] for row in seen_feedback)
    if coverage_mode == "one_row":
        assert run.status.value == "failed" and run.report_is_partial
        assert "Frozen coverage missing for" in markdown
        assert "Status: incomplete**" in markdown
        assert collect_result["status"] == "partial"
        assert any(not gap["declared"] and gap["need_id"] == (
            "crypto.price_history" if case["family"] == "crypto_research" else "security.price_history"
        ) for gap in collect_result["gaps"])
        (price_page,) = [row["value"] for row in ledger["snapshots"][0]["records"]
                        if row["kind"] == "observation" and row["source"] == "get_market_data"]
        assert price_page["_paging"]["returned"] == price_page["_paging"]["total"] == 1
        return
    assert collect_result["status"] == "complete"
    if committee_acceptance:
        assert run.status.value == "completed" and not run.report_is_partial
        assert "Status: complete**" in markdown
    collected = [row for row in ledger["snapshots"][0]["records"] if row["kind"] == "observation"]
    price_pages = sorted(
        (row for row in collected if row["source"] == "get_market_data"),
        key=lambda row: row["value"]["_paging"]["offset"],
    )
    sec_pages = sorted(
        (row["value"] for row in collected if row["source"] == "get_sec_filings"),
        key=lambda value: value["paging"]["offset"],
    )
    for row in collected:
        payload = row["value"]
        if row["source"] == "get_market_data":
            availability = [bar["available_at"] for symbol in book["prices"] for bar in payload.get(symbol, ())]
        else:
            data = payload["data"]
            availability = [entry["available_at"] for entry in data.get("filings", [data.get("filing")])]
        assert datetime.fromisoformat(row["available_at"]) == max(map(datetime.fromisoformat, availability))
        assert datetime.fromisoformat(row["available_at"]) <= cutoff < datetime.fromisoformat(row["retrieved_at"])
    for symbol, intervals in book["prices"].items():
        assert {interval: len(entry["rows"]) for interval, entry in intervals.items()} == (
            {"1D": 365, "1H": 720} if case["family"] == "crypto_research" else {"1D": 251}
        )
        for interval, entry in intervals.items():
            assert [
                bar for page in price_pages
                if parse_qs(urlsplit(page["locator"]).query)["interval"] == [interval]
                for bar in page["value"].get(symbol, ())
            ] == entry["rows"]
            args = {"codes": [symbol], "interval": interval, "max_rows": 0,
                    "start_date": entry["start_date"], "end_date": entry["end_date"]}
            assert [row for page in pages("get_market_data", args, "_paging") for row in page[symbol]] == entry["rows"]
    for symbol, forms in book["filings"].items():
        assert sum(len(entry["documents"]) for entry in forms.values()) == 5
        for entry in forms.values():
            index = [filing for page in sec_pages for filing in page["data"].get("filings", ())]
            assert [row for row in index if row["form"] == entry["rows"][0]["form"]] == entry["rows"]
            for accession, document in entry["documents"].items():
                assert [
                    excerpt for page in sec_pages if page["data"].get("filing", {}).get("accession_number") == accession
                    for excerpt in page["data"]["excerpts"]
                ] == redact_payload([row for key in sorted(document["sections"])
                                     for row in document["sections"][key]], sink=RESULT_SINK)
                for item, excerpts in document["sections"].items():
                    args = {"ticker": symbol, "accession_number": accession, **({"item": item} if item else {})}
                    assert [excerpt for page in pages("get_sec_filings", args, "paging")
                            for excerpt in page["data"]["excerpts"]] == excerpts


@pytest.fixture
def expanded_crypto(tmp_path):
    """Collect one full UTC crypto pack using the repository's frozen schema."""
    import yaml

    from evals.desk_ab.pack import _collect
    from evals.desk_ab.snapshot import TASKS_PATH

    case = next(case for case in load_plan()[0] if case["family"] == "crypto_research")
    settings = yaml.safe_load(TASKS_PATH.read_text())["pack"]

    def hourly(**args):
        assert args["interval"] == "1H" and args["source"] == "okx"
        symbol, = args["codes"]
        first = datetime.fromisoformat(args["start_date"])
        last = datetime.fromisoformat(args["end_date"])
        hours = ((last - first).days + 1) * 24
        return {
            symbol: [
                {"trade_date": (first + timedelta(hours=index)).isoformat(),
                 "open": 100, "high": 150, "low": 90, "close": 100 + index % 24, "volume": 2}
                for index in range(hours)
            ],
            "_provenance": {symbol: {"source": "okx", "adjustment": "na"}},
        }

    evidence = _collect(
        case, settings, hourly, lambda **args: pytest.fail("Unexpected SEC index call"),
        lambda *args: pytest.fail("Unexpected SEC document call"),
    )
    envelope = freeze(tmp_path, case, lambda _: evidence)
    return case, envelope


def test_full_price_pack_clips_and_pages_same_bytes_in_both_arm_registries(expanded_crypto, monkeypatch):
    from evals.desk_ab.live import _desk_registries, _replay_tools
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.swarm.node import FrozenTools, _frozen_registry
    from src.tools.market_data_tool import MarketDataTool

    case, envelope = expanded_crypto
    policy = ToolPolicy.from_config(get_env_config())
    replay = _replay_tools(envelope, policy)
    capabilities, desk = _desk_registries(replay, policy)
    classic = _frozen_registry(capabilities, FrozenTools(replay, {}, "common input"), "task-onchain")
    assert {"get_sec_filings", "get_stock_news"}.isdisjoint(classic.tool_names)
    monkeypatch.setattr(MarketDataTool, "execute", lambda *a, **kw: pytest.fail("live bars must never execute"))
    assert len(envelope["evidence"]["prices"]["BTC-USDT"]["1D"]["rows"]) == 365
    assert len(envelope["evidence"]["prices"]["BTC-USDT"]["1H"]["rows"]) == 720

    args = {"codes": ["BTC-USDT"], "start_date": case["day"], "end_date": "2027-01-01",
            "interval": "1h", "adjustment": "raw", "max_rows": 5}
    frozen_bytes = classic.execute("get_market_data", args).encode("utf-8")
    assert frozen_bytes == desk.execute("get_market_data", args).encode("utf-8")
    page = json.loads(frozen_bytes)
    assert page["_coverage"]["BTC-USDT"]["end_date"] == case["day"]
    assert page["_paging"]["total"] == 24
    assert len(page["BTC-USDT"]) == 5
    following = tool_result(envelope, "get_market_data", {**args, "offset": page["_paging"]["next_offset"]})
    assert following["BTC-USDT"][0]["trade_date"] == case["day"] + "T05:00:00+00:00"

    daily = tool_result(envelope, "get_market_data", {**args, "interval": "1D"})
    bar, = daily["BTC-USDT"]
    assert (bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"]) == ("100", "150", "90", "123", "48")
    assert datetime.fromisoformat(bar["available_at"]) == datetime.fromisoformat(case["cutoff"])


@pytest.mark.parametrize("outside", [
    {"codes": ["SOL-USDT"]}, {"codes": ["BTC-USDT", "SOL-USDT"]}, {"interval": "5m"},
    {"start_date": "2025-01-01", "end_date": "2025-01-02"},
    {"start_date": "2026-12-01", "end_date": "2026-12-02"},
    {"source": "ccxt"}, {"export_csv": True},
])
def test_full_pack_rejects_outside_requests(expanded_crypto, outside):
    case, envelope = expanded_crypto
    args = {"codes": ["BTC-USDT"], "start_date": case["previous"], "end_date": case["day"], **outside}
    with pytest.raises(KeyError, match="包外"):
        tool_result(envelope, "get_market_data", args)


def test_filings_filter_publication_before_limit_and_slice_the_frozen_index():
    from evals.desk_ab.pack import _index
    from evals.desk_ab.snapshot import PACK_ACQUISITION

    def filing(number, stamp, **extra):
        return {"filing_date": stamp, "accession_number": str(number), "form": "10-Q",
                "document_url": "https://example.invalid/filing", **extra}

    pages = [
        [filing(4, "2026-10-12"), filing(3, None),
         filing(2, "2026-10-06", accepted_at="2026-10-07T02:00:00Z")],
        [filing(1, "2026-08-01"), filing(0, "2026-04-01")],
    ]
    offsets = []

    def read(**args):
        page = args["offset"]
        offsets.append(page)
        return {"ok": True, "source": "sec_edgar", "data": {
            "ticker": args["ticker"], "cik": "1", "filings": pages[page],
        }, "paging": {"next_offset": 1 if page == 0 else None}}

    entry = _index("AAPL.US", "10-Q", 2, datetime.fromisoformat("2026-10-07T00:00:00Z"), read)
    assert offsets == [0, 1]
    assert [row["accession_number"] for row in entry["rows"]] == ["1", "0"]
    envelope = {"evidence": {"acquisition": PACK_ACQUISITION, "filings": {"AAPL.US": {"10-Q": entry}}}}
    args = {"ticker": "aapl", "form": "10-q", "offset": 1, "limit": 1}
    result = tool_result(envelope, "get_sec_filings", args)
    assert result["data"]["filings"][0]["accession_number"] == "0"
    assert result["paging"]["total"] == 2
    with pytest.raises(KeyError, match="包外"):
        tool_result(envelope, "get_sec_filings", {**args, "ticker": "SPY"})


def test_frozen_sec_acquisition_preserves_intraday_acceptance_and_respects_recent_limit(monkeypatch):
    from evals.desk_ab.pack import _index
    from src.tools import sec_filings_tool

    accessions = [f"0000320193-26-{number:06}" for number in range(1, 42)]
    recent = {
        "form": ["10-Q"] * 41,
        "accessionNumber": accessions,
        "filingDate": ["2026-01-30"] * 4 + ["2026-07-31"] * 36 + ["2025-11-01"],
        "acceptanceDateTime": [
            "2026-01-30T11:10:00-05:00", "2026-01-30T20:00:01Z", "2026-01-30T11:10:00", "invalid",
            *([None] * 36), "2025-11-01T16:00:00Z",
        ],
        "primaryDocument": ["filing.htm"] * 41,
    }
    monkeypatch.setattr(sec_filings_tool, "cik_for", lambda ticker: "0000320193")
    monkeypatch.setattr(sec_filings_tool, "get_submissions", lambda cik: {"filings": {"recent": recent}})
    tool = sec_filings_tool.SecFilingsTool()
    offsets = []

    def read(**arguments):
        offsets.append(arguments["offset"])
        return json.loads(tool.execute(**arguments))

    entry = _index("AAPL.US", "10-Q", 2, datetime.fromisoformat("2026-01-30T20:00:00Z"), read)
    row, = entry["rows"]
    assert row["accession_number"] == accessions[0]
    assert row["accepted_at"] == row["available_at"] == "2026-01-30T11:10:00-05:00"
    assert offsets == [0, 20]
    first_page = read(ticker="AAPL", form="10-Q", offset=0)
    assert first_page["paging"]["total"] == 40
    assert all("accepted_at" not in row for row in first_page["data"]["filings"][2:4])
    assert read(ticker="AAPL", form="10-Q", offset=40)["data"]["filings"] == []


@pytest.fixture
def expanded_equity():
    """Collect an equity pack with an ETF benchmark and SEC primary text."""
    from evals.desk_ab.pack import _collect, _primary_text
    from evals.desk_ab.snapshot import _pack_settings
    from src.data_gateway.calendars import schedule

    case = load_plan()[0][0]
    filings = {
        "10-Q": ["2026-10-08", "2026-07-31", "2026-05-01", "2026-01-30", "2025-08-01"],
        "10-K": ["2026-10-09", "2025-10-31"],
    }

    def daily(codes, source, interval, start_date, end_date, **kwargs):
        assert source == "sina" and interval == "1D" and kwargs["adjustment"] == "raw"
        symbol, = codes
        return {
            symbol: [
                {"trade_date": day, "open": 100, "high": 110, "low": 90, "close": 105, "volume": 2}
                for day in schedule("us_equity", start_date, end_date)[2].index.strftime("%Y-%m-%d")
            ],
            "_provenance": {symbol: {"source": "sina", "adjustment": "raw", "quote_currency": "USD"}},
        }

    def index(ticker, form, offset):
        assert ticker == "AAPL" and offset == 0
        return {
            "ok": True, "source": "sec_edgar", "paging": {"next_offset": None},
            "data": {"ticker": ticker, "cik": "0000320193", "filings": [
                {"form": form, "filing_date": day, "accession_number": f"0000320193-26-0000{number:02}",
                 "document_url": f"https://example.invalid/{day}.htm"}
                for number, day in enumerate(filings[form], start=1 if form == "10-Q" else 11)
            ]},
        }

    def collect(read_html, *, selected_case=case):
        return _collect(
            selected_case, _pack_settings(), daily, index,
            lambda row, items: _primary_text(row, items, lambda url: read_html(row, items)),
        )

    return case, collect


def _sample_filing(row, items):
    assert row["filing_date"] < "2026-10-07"
    return "".join(
        f"<h2>Item {item}. Primary disclosure</h2>"
        + "".join(f"<p>Item {item} passage number {number}.</p>" for number in range(6))
        for item in (*items, "9")
    )


@pytest.mark.parametrize(("family", "task_id", "desk_id", "seat_mode"), [
    ("equity_research", "task-stock", "stock", None),
    ("investment_committee", "task-bull", "bull_bear_debate", "bull"),
    ("investment_committee", "task-bear", "bull_bear_debate", "bear"),
])
def test_equity_documents_and_news_replay_same_bytes_without_live_tools(
    expanded_equity, tmp_path, monkeypatch, family, task_id, desk_id, seat_mode,
):
    """Replay the same scoped passages and news denial from both registries."""
    from evals.desk_ab.live import _classic_replay_grants, _desk_registries, _replay_tools
    from src.config.accessor import get_env_config
    from src.config.limits import TOOL_RESULT_LIMIT
    from src.desk.definitions import load_definition, load_role_card
    from src.desk.nodes import model_tools
    from src.product.tool_policy import ToolPolicy
    from src.swarm.node import FrozenTools, _frozen_registry
    from src.swarm.presets import build_run_from_preset
    from src.tools.sec_filings_tool import SecFilingsTool
    from src.tools.stock_news_tool import StockNewsTool

    _, collect = expanded_equity
    case = next(case for case in load_plan()[0] if case["family"] == family)
    evidence = collect(_sample_filing, selected_case=case)
    envelope = freeze(tmp_path, case, lambda _: evidence)
    assert set(evidence["prices"]) == {"AAPL.US", "SPY.US"}
    assert set(evidence["filings"]) == {"AAPL.US"}
    assert evidence["coverage"]["missing"] == []
    limitations = evidence["coverage"]["limitations"]
    assert limitations[0]["tool"] == "get_sec_filings" and "40" in limitations[0]["reason"]
    assert "get_financial_statements" in {row["tool"] for row in evidence["coverage"]["excluded"]}

    policy = ToolPolicy.from_config(get_env_config())
    replay = _replay_tools(envelope, policy)
    capabilities, desk = _desk_registries(replay, policy)
    preset = build_run_from_preset(case["preset"], case["variables"], validate_variables=True)
    grants = _classic_replay_grants(case, preset, replay)
    classic = _frozen_registry(capabilities, FrozenTools(replay, {}, "same question", replay_grants=grants), task_id)
    desk_node = next(node for node in load_definition(f"builtin/{case['preset']}").nodes if node.node_id == desk_id)
    role = load_role_card(desk_node.role_ref.role_id)
    mode = next(mode for mode in role.modes if mode.name == (seat_mode or desk_node.mode))
    matched_tools = {"get_sec_filings", "get_stock_news"}
    assert set(classic.tool_names) & matched_tools == model_tools(desk_node, role, mode, capabilities) & matched_tools

    def forbidden(*args, **kwargs):
        pytest.fail("A live research tool reached execution")

    monkeypatch.setattr(SecFilingsTool, "execute", forbidden)
    monkeypatch.setattr(StockNewsTool, "execute", forbidden)

    def both(name, args):
        result = classic.execute(name, args)
        assert result.encode() == desk.execute(name, args).encode()
        assert len(result) <= TOOL_RESULT_LIMIT
        return json.loads(result)

    index = both("get_sec_filings", {"ticker": "aapl", "form": "10-k"})
    row, = index["data"]["filings"]
    assert row["filing_date"] == "2025-10-31"
    args = {"ticker": "AAPL.US", "accession_number": row["accession_number"]}
    unscoped = both("get_sec_filings", args)
    assert unscoped["data"]["retained_items"] == ["7", "8"]
    assert unscoped["paging"]["total"] == 12
    assert unscoped["paging"]["returned"] == 4
    page = both("get_sec_filings", {**args, "item": "Item 8", "offset": 3, "limit": 2})
    assert page["data"]["filing"]["document_url"] == row["document_url"]
    assert [passage["text"] for passage in page["data"]["excerpts"]] == [
        "Item 8 passage number 3.", "Item 8 passage number 4.",
    ]
    assert page["paging"]["next_offset"] == 5
    with pytest.raises(KeyError, match="包外"):
        tool_result(envelope, "get_sec_filings", {**args, "item": "9"})
    with pytest.raises(KeyError, match="包外"):
        tool_result(envelope, "get_sec_filings", {**args, "accession_number": "0000320193-26-000011"})
    if family == "investment_committee":
        news = both("get_stock_news", {"code": "AAPL.US"})
        assert news == {"ok": False, "status": "error", "error": "本实验不提供新闻（无可证明的历史窗口）"}
    else:
        assert "get_stock_news" not in classic.tool_names


def test_equity_pack_refuses_unreadable_or_omitted_primary_text(expanded_equity, tmp_path):
    """Fail publication even when the affected filing's index row is present."""
    case, collect = expanded_equity

    def missing_statements(row, items):
        return "<p>Index points to an unreadable primary document.</p>" if row["form"] == "10-K" else _sample_filing(row, items)

    incomplete = collect(missing_statements)
    notice, = incomplete["coverage"]["missing"]
    assert notice["selection"] == "10-K primary text"
    assert "Could not locate Item 7" in notice["reason"]
    assert len(incomplete["filings"]["AAPL.US"]["10-K"]["rows"]) == 1
    with pytest.raises(ValueError, match="incomplete pack coverage"):
        freeze(tmp_path / "incomplete", case, lambda _: incomplete)
    incomplete["coverage"]["missing"].clear()
    with pytest.raises(ValueError, match="missing required SEC primary documents"):
        freeze(tmp_path / "incomplete", case, lambda _: incomplete)


def test_failed_replacement_keeps_original_then_verified_pack_backs_it_up(expanded_crypto, tmp_path):
    from copy import deepcopy

    from evals.desk_ab.snapshot import ONLINE_ACQUISITION, _publish_pack

    case, expanded = expanded_crypto
    thin = tmp_path / "ab-20261211"
    backup = thin.with_name("ab-20261211.thin_backup")
    original = freeze(thin, case, lambda case: {**_fixture_evidence(case), "acquisition": ONLINE_ACQUISITION})
    staged = {case["id"]: deepcopy(expanded["evidence"])}
    staged[case["id"]]["coverage"]["missing"].append({"reason": "required observations missing"})
    with pytest.raises(ValueError, match="incomplete pack coverage"):
        _publish_pack(thin, [case], staged)
    assert not backup.exists()
    assert read_snapshot(thin, case) == original
    _publish_pack(thin, [case], {case["id"]: expanded["evidence"]})
    assert read_snapshot(backup, case) == original
    assert read_snapshot(thin, case) == expanded
