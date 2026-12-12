"""Offline checks for the Desk entry points and market result delivery."""

import asyncio
import csv
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

import mcp_server
from cli.commands import swarm
from src.config.limits import TOOL_RESULT_LIMIT
from src.data_gateway.bar_summary import summarize_bars
from src.desk.identity import _run_identity
from src.product.result_artifacts import persist_calculation_result
from src.tools.market_data_tool import MarketDataTool
from src.tools.path_utils import FileRoots
from src.tools.swarm_tool import RunDeskTool, SwarmTool


@pytest.fixture
def launches(monkeypatch):
    plays = []

    def start(playbook, **bindings):
        plays.append((playbook, bindings))
        return "offline-run"

    monkeypatch.setattr("src.desk.lead.start_desk_run", start)
    return plays


@pytest.mark.parametrize("tool", [SwarmTool, RunDeskTool])
def test_model_prompt_and_variables_can_never_seed_identity(launches, tmp_path, tool):
    response = json.loads(tool(session_id="trusted-host-session").execute(
        prompt="Research MSFT.US", preset_name="equity_research_team",
        variables={"market": "US", "goal": "Compare TSLA.US"},
        user_authored=True, origin_session="model-injected-session",
        identity_snapshot={"identity_required": True, "records": [{"symbol": "MSFT.US"}]},
    ))
    assert response["status"] == "pending"
    (playbook, bindings), = launches
    assert "MSFT.US" in playbook.goal and "TSLA.US" in playbook.goal
    assert bindings["origin_session"] == "trusted-host-session"
    assert bindings["identity_snapshot"] is None
    assert playbook.identity_request == ""
    assert _run_identity(tmp_path, playbook.identity_request) is None


def test_cli_user_prompt_builds_identity(launches, tmp_path, capsys):
    assert swarm.dispatch("run Write an equity research report on AAPL.US") == 0
    assert "/desk/runs/offline-run" in capsys.readouterr().out
    (playbook, _), = launches
    state = _run_identity(tmp_path, playbook.identity_request)
    assert {item["symbol"] for item in state["records"]} == {"AAPL.US"}


@pytest.mark.parametrize("entry", ["run_desk", "run_swarm"])
def test_mcp_user_prompt_and_variables_build_identity(launches, tmp_path, entry):
    endpoint = getattr(mcp_server, entry)
    endpoint = getattr(endpoint, "fn", None) or getattr(endpoint, "__wrapped__", endpoint)
    args = {"preset_name": "equity_research_team",
            "variables": {"market": "US", "goal": "Compare NVDA.US"}}
    expected = {"NVDA.US"}
    if entry == "run_desk":
        args["prompt"] = "Research AAPL.US"
        expected.add("AAPL.US")
    response = json.loads(asyncio.run(endpoint(**args)))
    assert response["run_id"] == "offline-run"
    (playbook, _), = launches
    state = _run_identity(tmp_path, playbook.identity_request)
    assert {item["symbol"] for item in state["records"]} == expected


@pytest.fixture
def permitted_roots(tmp_path):
    from src.config.accessor import get_env_config

    return replace(FileRoots.from_config(get_env_config().api), runs=str(tmp_path))


def _market_result(tmp_path, permitted_roots, codes, max_rows, *, count=1000):
    dates = pd.date_range("2024-01-01", periods=count, freq="D", name="trade_date")
    prices = list(range(1, count + 1))
    frame = pd.DataFrame({"open": prices, "high": prices, "low": prices,
                          "close": prices, "volume": prices}, index=dates)

    class Loader:
        def fetch(self, codes, start, end, interval="1D"):
            return {code: frame for code in codes}

    raw = MarketDataTool(roots=permitted_roots).execute(
        codes=codes, start_date="2024-01-01", end_date="2027-01-01",
        interval="1D", max_rows=max_rows, source="yfinance",
        run_dir=str(tmp_path), export_csv=False, loader_resolver=lambda source: Loader,
    )
    assert len(raw) <= TOOL_RESULT_LIMIT
    receipt = json.loads(raw)
    saved = json.loads(Path(receipt["_result_file"]["path"]).read_text())
    return receipt, saved


@pytest.mark.parametrize("max_rows", [0, 4])
def test_real_market_summary_delivers_source_ending_bars(tmp_path, permitted_roots, max_rows):
    receipt, saved = _market_result(tmp_path, permitted_roots, ["AAA.US"], max_rows)
    assert "_summary_omitted" not in receipt
    summary = receipt["_summary"]["AAA.US"]
    assert summary == saved["_summary"]["AAA.US"]
    assert [row["close"] for row in summary["last_rows"]] == [999, 1000]
    assert summary["last_row"] == summary["last_rows"][-1]
    assert summary["last_row"]["trade_date"].startswith("2026-09-26")
    assert set(summary["last_row"]) >= {"open", "high", "low", "close", "volume", "trade_date"}
    assert summary["sampled"] is bool(max_rows)
    assert ("first_row" in summary) is (max_rows == 0)
    assert ("statistics" in summary) is (max_rows == 0)
    if max_rows:
        assert saved["AAA.US"]["data"][-2]["close"] == 751


def test_sampled_market_summary_retains_source_rows_10_and_11(tmp_path, permitted_roots):
    _, saved = _market_result(tmp_path, permitted_roots, ["AAA.US"], 4, count=12)
    symbol = saved["AAA.US"]
    summary = saved["_summary"]["AAA.US"]
    assert [row["close"] - 1 for row in symbol["data"]] == [0, 3, 6, 9, 11]
    assert [row["close"] - 1 for row in summary["last_rows"]] == [10, 11]
    assert summary["last_rows"] == symbol["last_rows"]
    assert summary["returned_rows"] == symbol["returned"] == 5
    assert summary["source_rows"] == symbol["rows"] == 12
    assert "sequence" not in summary


def test_gateway_sampled_market_tail_does_not_add_csv_rows(tmp_path, permitted_roots, monkeypatch):
    from backtest.loaders import registry
    from src import data_gateway
    from src.data_gateway.config import Config
    from src.data_gateway.service import MarketDataGateway

    class Loader:
        def is_available(self):
            return True

        def fetch(self, codes, start, end, interval="1D"):
            dates = pd.date_range("2026-01-01", periods=12, name="trade_date")
            return {code: pd.DataFrame({"close": range(12)}, index=dates) for code in codes}

    monkeypatch.setattr(registry, "_ensure_registered", lambda: None)
    monkeypatch.setattr(registry, "LOADER_REGISTRY", {"yahoo": Loader})
    gateway = MarketDataGateway(Config(cache_dir=tmp_path / "gateway"))
    monkeypatch.setattr(data_gateway, "_instance", gateway)
    try:
        receipt = json.loads(MarketDataTool(roots=permitted_roots).execute(
            codes=["AAPL.US"], start_date="2026-01-01", end_date="2026-01-12",
            source="yahoo", max_rows=4, run_dir=str(tmp_path), export_csv=True,
        ))
    finally:
        gateway.close()
    summary = receipt["_summary"]["AAPL.US"]
    assert [row["close"] for row in summary["last_rows"]] == [10, 11]
    assert summary["coverage"]["sampled"] and summary["coverage"]["status"] == "unverified"
    assert summary["returned_rows"] == receipt["_csv_file"]["rows"] == 5
    with Path(receipt["_csv_file"]["path"]).open(newline="") as handle:
        assert [int(row["close"]) for row in csv.DictReader(handle)] == [0, 3, 6, 9, 11]


@pytest.mark.parametrize("max_rows", [0, 4])
def test_real_market_shape_receipt_truncates_by_symbol(tmp_path, permitted_roots, max_rows):
    codes = [f"S{i:03}.US" for i in range(128)]
    receipt, saved = _market_result(tmp_path, permitted_roots, codes, max_rows)
    assert "_summary_omitted" in receipt
    assert receipt["_preview"]["type"] == "object"
    shown = receipt["_summary"]
    assert 1 < len(shown) < len(codes)
    assert list(shown) == list(saved["_summary"])[:len(shown)]
    assert receipt["_last_rows_omitted"] == len(codes) - len(shown)
    for symbol, item in shown.items():
        assert item == {"last_rows": saved["_summary"][symbol]["last_rows"]}
        assert [row["close"] for row in item["last_rows"]] == [999, 1000]
    assert set(saved["_summary"]) == set(codes)


def test_shape_receipt_keeps_all_tails_when_they_fit(tmp_path, permitted_roots):
    codes = ["AAPL.US", "MSFT.US", "NVDA.US"]
    payload = {code: [{"trade_date": (datetime(2025, 1, 1) + timedelta(days=i)).isoformat(),
                       "close": i} for i in range(200)] for code in codes}
    payload["_provenance"] = {code: {"description": "offline fixture " * 220} for code in codes}
    payload["_summary"] = summarize_bars(payload, "1D")
    raw = persist_calculation_result(json.dumps(payload), tmp_path, roots=permitted_roots)
    assert len(raw) <= TOOL_RESULT_LIMIT
    receipt = json.loads(raw)
    assert "_summary_omitted" in receipt and "_last_rows_omitted" not in receipt
    assert receipt["_summary"] == {code: {"last_rows": payload[code][-2:]} for code in codes}
    assert json.loads(Path(receipt["_result_file"]["path"]).read_text()) == payload


def test_single_observation_never_duplicates_its_last_row():
    row = {"time": "2025-01-01", "close": 4}
    summary = summarize_bars({"AAPL.US": [row]}, "1D")["AAPL.US"]
    assert summary["last_rows"] == [row]
    assert summary["last_row"] == row
