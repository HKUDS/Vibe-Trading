"""Observed files remain usable by shell-free computation and downstream roles."""

from src.tools.path_utils import FileRoots


from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtest.options_payoff import OptionLeg, expiry_payoff, scenario_grid
from src.product.result_artifacts import persist_calculation_result
from src.quantlib.risk import fit_gpd_tail
from src.data_gateway.bar_artifact import export_bars_csv
from src.tools.data_refs import resolve_data_refs
from src.tools.options_payoff_tool import OptionsPayoffTool
from src.tools.quantlib_tool import QuantlibCallTool


@pytest.fixture(autouse=True)
def readable(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))


def reference(path, **kwargs):
    return {"__data_ref__": {"path": str(path), **kwargs}}


def test_full_market_file_to_real_gpd_and_missing_bar_returns(tmp_path):
    rng = np.random.default_rng(42)
    prices = 100 * np.cumprod(1 + rng.normal(0, .02, 600))
    rows = [{"trade_date": str(d.date()), "close": float(p)}
            for d, p in zip(pd.bdate_range("2024-01-01", periods=600), prices)]
    rows[50]["close"] = None
    response = json.loads(persist_calculation_result(json.dumps({"NVDA.US": rows}), tmp_path, roots=FileRoots.from_config(get_env_config().api)))
    path = response["_result_file"]["path"]
    result = json.loads(QuantlibCallTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        action="call", module="risk", function="fit_gpd_tail", run_dir=str(tmp_path),
        kwargs={"returns": reference(path, pointer="/NVDA.US", column="close",
                                     index="trade_date", transform="pct_change")}))
    expected = fit_gpd_tail(pd.Series([r["close"] for r in rows]).pct_change(fill_method=None).dropna())
    assert result["result"] == expected
    assert result["input_sources"][0]["input_rows"] == 600
    assert result["input_sources"][0]["output_rows"] == 597
    assert result["input_sources"][0]["missing_returns"] == 2
    assert Path(result["_result_file"]["path"]).is_file()


@pytest.mark.parametrize("pointer", ["/X", "/X/data"])
def test_sampled_rows_are_not_reinterpreted_as_consecutive_prices(tmp_path, pointer):
    path = tmp_path / "sampled.json"
    path.write_text(json.dumps({"X": {"truncated": True, "data": [{"close": 10}, {"close": 11}]}}))
    with pytest.raises(ValueError, match="max_rows=0"):
        resolve_data_refs(reference(path, pointer=pointer, column="close", transform="pct_change"), str(tmp_path), [], roots=FileRoots.from_config(get_env_config().api))


def _bars(closes):
    return [{"trade_date": f"2026-11-{16 + i}", "open": c, "high": c, "low": c, "close": c, "volume": 1}
            for i, c in enumerate(closes)]


def test_a_sampled_csv_export_is_not_reinterpreted_as_consecutive_prices(tmp_path):
    """#2537: 100,60,100,90,100 sampled to 100,100,100 must not become a zero VaR."""
    roots = FileRoots.from_config(get_env_config().api)
    sampled_dir, full_dir = tmp_path / "sampled", tmp_path / "full"
    sampled_dir.mkdir()
    full_dir.mkdir()
    sampled = export_bars_csv({"X.US": {"rows": 5, "returned": 3, "truncated": True,
                                        "data": _bars([100, 100, 100])}}, sampled_dir, tmp_path.resolve())
    full = export_bars_csv({"X.US": {"rows": 5, "returned": 5, "truncated": False,
                                     "data": _bars([100, 60, 100, 90, 100])}}, full_dir, tmp_path.resolve())
    returns = dict(column="close", index="trade_date", transform="pct_change")
    tool = QuantlibCallTool(roots=roots)
    refused = json.loads(tool.execute(action="call", module="risk", function="historical_var",
                                      run_dir=str(tmp_path), kwargs={"returns": reference(sampled["path"], **returns)}))
    assert refused["ok"] is False and "max_rows=0" in refused["error"]
    for pointer in ("/0", "/2/close"):
        with pytest.raises(ValueError, match="max_rows=0"):
            resolve_data_refs(reference(sampled["path"], pointer=pointer, transform="pct_change"),
                              str(tmp_path), [], roots=roots)
    complete = json.loads(tool.execute(action="call", module="risk", function="historical_var",
                                       run_dir=str(tmp_path), kwargs={"returns": reference(full["path"], **returns)}))
    assert complete["ok"] is True and complete["result"] > 0
    assert complete["input_sources"][0]["sampled"] is False
    sources = []
    assert resolve_data_refs(reference(sampled["path"], column="close", index="trade_date", select="last"),
                             str(tmp_path), sources, roots=roots) == 100
    assert sources[0]["sampled"] is True


def test_csv_column_preserves_gaps_and_date_coverage(tmp_path: Path) -> None:
    path = tmp_path / "prices.csv"
    path.write_text(
        "date,close\n2024-01-01,100\n2024-01-02,90\n2024-01-03,\n2024-01-04,110\n"
    )
    roots = FileRoots.from_config(get_env_config().api)
    sources: list[dict] = []
    returns = resolve_data_refs(
        reference(path, column="close", index="date", transform="pct_change"),
        str(tmp_path),
        sources,
        roots=roots,
    )
    assert returns.tolist() == pytest.approx([-0.1])
    assert list(returns.index) == [pd.Timestamp("2024-01-02", tz="UTC")]
    assert sources[0]["input_rows"] == 4
    assert sources[0]["missing_returns"] == 2
    assert sources[0]["output_rows"] == 1
    assert sources[0]["sampled"] is False


def test_csv_sampling_depends_on_the_selected_rows(tmp_path: Path) -> None:
    path = tmp_path / "mixed.csv"
    path.write_text("close,sampled\n100,false\n110, True \n")
    roots = FileRoots.from_config(get_env_config().api)
    with pytest.raises(ValueError, match="Sampled rows"):
        resolve_data_refs(
            reference(path, column="close", transform="pct_change"),
            str(tmp_path),
            [],
            roots=roots,
        )
    sources: list[dict] = []
    for row in (0, 1):
        resolve_data_refs(
            reference(path, pointer=f"/{row}/close"),
            str(tmp_path),
            sources,
            roots=roots,
        )
    assert [source["sampled"] for source in sources] == [False, True]


def test_data_boundaries_hashes_csv_and_pointer_escaping(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    outside = tmp_path / "other.json"
    outside.write_text('{"x": 42}')
    (root / "escape.json").symlink_to(outside)
    for path in (outside, root / "escape.json"):
        with pytest.raises(ValueError, match="escapes"):
            resolve_data_refs(reference(path), str(root), [], roots=FileRoots.from_config(get_env_config().api))
    file = root / "prices.csv"
    file.write_text("date,close\n2026-11-11,173.73\n2026-11-12,166.19\n")
    sources = []
    assert resolve_data_refs(reference(file, column="close", index="date", select="last"), str(root), sources, roots=FileRoots.from_config(get_env_config().api)) == 166.19
    assert "2026-11-12" in sources[0]["selected_index"]
    with pytest.raises(ValueError, match="changed"):
        resolve_data_refs(reference(file, sha256="0" * 64), str(root), [], roots=FileRoots.from_config(get_env_config().api))
    file = root / "quote.json"
    file.write_text('{"BRK/B~USD": {"close": 450}}')
    assert resolve_data_refs(reference(file, pointer="/BRK~1B~0USD/close"), str(root), [], roots=FileRoots.from_config(get_env_config().api)) == 450


def test_large_quantlib_output_is_saved_before_presentation_limits(tmp_path):
    receipt = json.loads(QuantlibCallTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        action="call", module="risk", function="drawdown_series", run_dir=str(tmp_path),
        kwargs={"equity": list(np.linspace(100, 200, 6000))}))
    saved = json.loads(Path(receipt["_result_file"]["path"]).read_text())
    assert len(saved["result"]["__series__"]["values"]) == 6000
    assert len(saved["result"]["__series__"]["index"]) == 6000
    assert "truncated" not in saved
    assert len(json.dumps(receipt)) < 10000


@pytest.mark.parametrize("spot", [173.73, 166.19])
def test_covered_collar_uses_joint_pnl_fees_and_explicit_basis(spot):
    legs = [OptionLeg("put", 150, 1, 7.2), OptionLeg("call", 200, -1, 4.35)]
    grid = np.array([0, 149, 150, 173, 200, 10000.])
    net_cost = 7.2 - 4.35 + .001 * (7.2 + 4.35)
    report = expiry_payoff(legs, grid, entry_spot=spot, time_to_expiry=0,
                           underlying_qty=1, multiplier=100)
    expected = (np.clip(grid, 150, 200) - spot - net_cost) * 100
    np.testing.assert_allclose(report.payoff, expected, atol=1e-9)
    np.testing.assert_allclose(scenario_grid(legs, grid, np.array([.3]), entry_spot=spot,
                               time_to_expiry=0, underlying_qty=1, multiplier=100)[0], expected)
    assert not report.loss_unbounded and not report.profit_unbounded
    assert report.breakevens == pytest.approx([spot + net_cost])
    result = json.loads(OptionsPayoffTool().execute(
        legs=[{"option_type": "put", "strike": 150, "qty": 1, "premium": 7.2},
              {"option_type": "call", "strike": 200, "qty": -1, "premium": 4.35}],
        entry_spot=spot, expiry_days=63, underlying_qty=1, price_as_of="2026-11-12"))
    basis = result["calculation_basis"]
    assert basis["max_loss_return"] == pytest.approx((150 - spot - net_cost) / spot)
    assert basis["max_profit_return"] == pytest.approx((200 - spot - net_cost) / spot)
    assert basis["price_as_of"] == "2026-11-12"


def test_short_stock_keeps_unbounded_loss_and_default_keeps_naked_call():
    legs = [OptionLeg("call", 200, -1, 4.35)]
    for qty in (0, -1):
        result = expiry_payoff(legs, np.array([100., 200.]), entry_spot=166.19,
                               time_to_expiry=.1, underlying_qty=qty)
        assert result.loss_unbounded


def test_large_payoff_keeps_basis_visible_and_paths_workspace_relative(tmp_path):
    from src.product.result_artifacts import deliver_tool_result
    from src.agent.tools import ToolRegistry
    from src.tools.read_file_tool import ReadFileTool
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(ReadFileTool(roots=FileRoots.from_config(get_env_config().api)))
    raw = OptionsPayoffTool().execute(
        legs=[{"option_type": "call", "strike": 180, "qty": -1, "premium": 3.55}],
        underlying_qty=1, entry_spot=166.19, expiry_days=7, spot_points=501,
        price_as_of="2026-11-12")
    receipt = json.loads(deliver_tool_result(raw, tmp_path, registry))
    assert receipt["calculation_basis"] == json.loads(raw)["calculation_basis"]
    assert receipt["summary"] == json.loads(raw)["summary"]
    ref = receipt["_result_file"]
    assert (tmp_path / ref["relative_path"]).read_text() == raw
    page = json.loads(ReadFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(path=ref["parts_relative_dir"] + "/1.txt", run_dir=str(tmp_path)))
    assert page["status"] == "ok"
