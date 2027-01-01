"""Execution economics on synthetic daily panels, including the public Alpha Zoo paths."""

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.factors.cost_replay import CostScenario, replay_leader

COSTS = {"capital": 10000, "borrow_rate": 0.0252, "adv_days": 1}
RANKED = [{"id": "signal"}]


def _panel(days=3):
    dates = pd.date_range("2024-01-01", periods=days, freq="B")
    close = pd.DataFrame(100.0, index=dates, columns=list("ABCDE"))
    return {"close": close, "volume": close * 100, "signal": close + np.arange(5)}


def _replay(panel, universe="sp500", **options):
    reg = SimpleNamespace(compute=lambda _, data: data["signal"])
    return replay_leader(reg, RANKED, panel, universe, CostScenario(**{**COSTS, **options}))


def test_cost_replay_trades_next_close_and_charges_both_legs():
    panel = _panel()
    panel["close"].iloc[1:, -1] = [200, 220]
    panel["signal"].iloc[1:] *= -1
    result = _replay(panel, slippage_bps=5, impact_coefficient=0)
    assert result["gross_return"] == pytest.approx(0.05)
    assert result["turnover"] == 1
    assert result["impact_and_spread"] == pytest.approx(5)
    assert result["borrow"] == pytest.approx(0.5)
    assert result["net_return"] == pytest.approx(0.04945)


def test_capacity_and_impact_use_lagged_local_value_and_actual_fills():
    panel = _panel()
    panel["amount"] = panel["close"] * 0.1
    panel["amount"].iloc[1:] *= 100
    result = _replay(panel, "csi300", slippage_bps=0)
    assert result["turnover"] == pytest.approx(0.2)
    assert result["unfilled_turnover"] == pytest.approx(0.8)
    assert result["capped_orders"] == 2
    assert result["impact_and_spread"] == pytest.approx(20)
    assert result["borrow"] == pytest.approx(0.1)


def test_partial_fills_carry_forward_and_unpriced_holdings_fail_closed():
    panel = _panel(4)
    panel["volume"][:] = 100
    result = _replay(panel, slippage_bps=0, impact_coefficient=0, borrow_rate=0)
    assert result["turnover"] == pytest.approx(0.4)
    assert result["unfilled_turnover"] == pytest.approx(1.4)
    panel["close"].iloc[-1, 0] = np.nan
    with pytest.raises(ValueError, match="held symbol"):
        _replay(panel)


@pytest.mark.parametrize("bad", [{"capital": False}, {"borrow_rate": -1}, {"slippage_bps": float("nan")},
                                 {"adv_days": 0}, {"max_participation": 1.1}, {"unknown": 1}])
def test_invalid_costs_are_refused(bad):
    with pytest.raises(ValueError):
        CostScenario.model_validate({**COSTS, **bad})


def test_real_alpha_through_bench_api_and_tool_report(monkeypatch, tmp_path, capsys):
    from cli.commands.dispatch import main
    from src.api import alpha_routes
    from src.factors import bench_runner, bench_runner_strict
    from src.factors.registry import Registry
    from src.tools import alpha_bench_tool

    data = _panel(35)
    close = data["close"]
    close.iloc[:] = 100 + np.arange(35)[:, None] * np.arange(5) / 100
    data.update(open=close - np.arange(5), high=close + 1, low=close - 5)
    for module in (bench_runner, alpha_bench_tool):
        monkeypatch.setattr(module, "_load_universe_panel", lambda *a, **kw: data)
    aid = "alpha101_101"
    args = dict(universe="sp500", period="2024-2024")
    plain = bench_runner.run_bench("alpha101", **args, only=[aid])
    priced = bench_runner.run_bench("alpha101", **args, only=[aid], costs=COSTS)
    assert priced["status"] == "ok", priced
    assert plain["rows"] == priced["rows"] and "cost_replay" not in plain["meta"]
    wire = alpha_routes._result_for_wire(priced)
    assert "n_skipped" not in wire and "skipped" in wire
    replay = wire["meta"]["cost_replay"]
    assert replay["net_return"] < replay["gross_return"]
    tool = alpha_bench_tool.run_alpha_bench(**args, alpha_id=aid, costs=COSTS, output_dir=tmp_path)
    assert tool["status"] == "ok", tool
    assert tool["meta"]["cost_replay"] == replay
    assert "Daily in-sample cost replay" in next(tmp_path.glob("*.html")).read_text()

    payload = alpha_routes.BenchRequest(zoo="alpha101", alpha_id=aid, costs=COSTS, **args)
    job = {"status": "queued", "progress": {}}
    monkeypatch.setitem(alpha_routes.ALPHA_BENCH_JOBS, "cost-test", job)
    alpha_routes._run_bench_blocking("cost-test", **payload.model_dump(exclude={"request_id"}))
    assert job["status"] == "done", job
    assert alpha_routes._result_for_wire(job["result"])["meta"]["cost_replay"] == replay

    monkeypatch.setattr(bench_runner_strict, "_load_universe_panel", lambda *a, **kw: data)
    monkeypatch.setattr(Registry, "list", lambda self, **kw: [aid])
    monkeypatch.setattr(alpha_bench_tool, "_default_output_dir", lambda: tmp_path)
    capsys.readouterr()
    assert main(["alpha", "bench", "--zoo", "alpha101", "--universe", "sp500",
                 "--period", args["period"], "--strict", "--costs", json.dumps(COSTS)]) == 0
    output = capsys.readouterr().out  # CLI prints the bench banner before its JSON.
    result = json.loads(output[output.index("{"):])
    assert result["strict"] and result["meta"]["cost_replay"] == replay

    for runner, extra in (
        (bench_runner.run_bench, {}),
        (bench_runner_strict.run_bench_strict, {"random_control": True}),
    ):
        failed = runner("alpha101", **args, **extra, costs={**COSTS, "borrow_rate": -1})
        assert failed["status"] == "error"
        assert failed["error"].startswith("Cost replay failed:")
        assert "cost_replay" not in failed.get("meta", {})


def test_daily_locates_precede_cost_and_capacity():
    first = dict(day="2024-01-02", symbol="A", available=30, rate=0.252)
    second = dict(day="2024-01-03", symbol="A", available=0, rate=0.05, recalled=True)
    result = _replay(_panel(4), capital=20000, locates=[first, second])
    a, b = result["locates"]
    assert a["requested"] == 100 and a["quantity"] == pytest.approx(30)
    assert a["fee"] == pytest.approx(3) and b["quantity"] == pytest.approx(0)
    assert result["borrow"] == pytest.approx(3)
    with pytest.raises(ValueError, match="Unknown borrow availability"):
        _replay(_panel(4), locates=[first])
