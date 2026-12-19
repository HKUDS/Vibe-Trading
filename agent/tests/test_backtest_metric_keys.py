"""Scan real engine results and keep each selectable engine in the contract tests."""

import importlib
import inspect
import pkgutil

import pandas as pd
import pytest

from backtest import engines
from backtest.engines.base import BaseEngine
from backtest.engines.options_portfolio import run_options_backtest
from backtest.metric_keys import DAILY_METRIC_DEFAULTS, METRIC_KEY_CONDITIONS
from backtest.metrics import _empty_metrics
from backtest.runner import _AutoLoader, _select_market_engine


_CASES = [
    ("ChinaAEngine", ["600519.SH"], {}, set()),
    ("GlobalEquityEngine", ["AAPL.US"], {
        "position_adjustment": "rebalance", "rebalance_mask": "W-FRI",
        "validation": {"walk_forward": {"n_windows": 2}},
    }, {"execution_costs", "rebalance_mask", "validation"}),
    ("GlobalEquityEngine", ["00700.HK"], {}, {"lot_assumptions"}),
    ("CryptoEngine", ["BTC-USDT-PERP"], {}, {"crypto_funding_pnl", "crypto_maker_rate", "crypto_taker_rate"}),
    ("ForexEngine", ["EURUSD=X"], {"swap_enabled": False}, {"stop_outs"}),
    ("ChinaFuturesEngine", ["ZZ2506.SHFE"], {}, {"pricing_assumptions"}),
    ("GlobalFuturesEngine", ["KC=F"], {}, {"pricing_assumptions"}),
    ("IndiaEquityEngine", ["RELIANCE.NS"], {}, set()),
    ("KoreaEquityEngine", ["005930.KS"], {}, set()),
    ("TaiwanEquityEngine", ["2330.TW"], {}, set()),
    ("VietnamEquityEngine", ["FPT.VN"], {}, set()),
    ("BrazilEquityEngine", ["PETR4.SA"], {}, set()),
    ("ArgentinaEquityEngine", ["YPFD.BA"], {
        "ar_instruments": {"YPFD.BA": {"kind": "share"}}, "ar_tick_table": "2024-07-04",
    }, {"ar_net_pnl", "ar_unsettled_sale_receivable_at_end", "settlement_currency"}),
    ("CompositeEngine", ["AAPL.US", "EURUSD=X"], {"swap_enabled": False}, {"market_diagnostics", "stop_outs"}),
]


def _frames(codes):
    dates = pd.bdate_range("2025-01-06", periods=10)
    market = {}
    for code in codes:
        prices = [1.10, 1.10, 1.06, 1.04, 1.02, 1.01, 1.0, 0.99, 0.98, 0.97] if code == "EURUSD=X" else [
            100, 101, 105, 108, 107, 101, 96, 103, 107, 110,
        ]
        market[code] = pd.DataFrame(
            {"open": prices, "close": prices, "high": prices, "low": prices, "volume": 1_000_000}, index=dates,
        )
        if code.endswith(".BA"):
            market[code].attrs["quote_currency"] = "ARS"
    return market


def _config(codes, **kw):
    return {
        "codes": codes, "source": "local", "start_date": "2025-01-06",
        "end_date": "2025-01-17", "initial_cash": 1_000_000, **kw,
    }


class _LongSignal:
    def generate(self, data_map):
        return {code: pd.Series(1.0, index=frame.index) for code, frame in data_map.items()}


def test_daily_engine_matrix_covers_all_concrete_market_engines():
    actual = set()
    for module in pkgutil.iter_modules(engines.__path__, "backtest.engines."):
        for cls in vars(importlib.import_module(module.name)).values():
            if inspect.isclass(cls) and cls.__module__ == module.name and issubclass(cls, BaseEngine):
                if not inspect.isabstract(cls):
                    actual.add(cls.__name__)
    assert actual == {name for name, *_ in _CASES}


@pytest.mark.parametrize(("engine_name", "codes", "overrides", "extras"), _CASES)
def test_daily_engine_outputs_respect_the_metric_contract(engine_name, codes, overrides, extras, tmp_path):
    config = _config(codes, **overrides)
    engine = _select_market_engine(config, codes)
    assert type(engine).__name__ == engine_name
    output = engine.run_backtest(config, _AutoLoader(_frames(codes)), _LongSignal(), tmp_path)
    assert DAILY_METRIC_DEFAULTS.keys() | extras <= output.keys() <= METRIC_KEY_CONDITIONS.keys()
    assert all(METRIC_KEY_CONDITIONS[key] for key in output)


def test_strict_perpetual_contract_includes_metrics_written_during_artifact_emission(tmp_path):
    code = "BTC-USDT-PERP"
    config = _config(
        [code], interval="1H", leverage=10.0, perpetual_strict=True,
        funding_mode="data", margin_mode="isolated",
    )
    dates = pd.date_range("2025-01-06", periods=8, freq="h")
    bars = pd.DataFrame({
        "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
        "execution_open": 100.0, "mark_open": 100.0, "mark_high": 100.0,
        "mark_low": 100.0, "mark_close": 100.0,
        "funding_rate": 0.0, "funding_settlement_time": pd.NaT,
        "maintenance_brackets": '[{"bracket_tier":1,"notional_cap":100000000,'
                                '"maintenance_rate":0.004,"cumulative_maintenance_amount":0}]',
        "maintenance_bracket_version": "fixture-v1", "volume": 1_000_000,
    }, index=dates)
    engine = _select_market_engine(config, [code])
    output = engine.run_backtest(config, _AutoLoader({code: bars}), _LongSignal(), tmp_path)
    assert output.keys() <= METRIC_KEY_CONDITIONS.keys()
    assert set(pd.read_csv(tmp_path / "artifacts" / "metrics.csv")) <= METRIC_KEY_CONDITIONS.keys()
    assert {"perpetual_funding_settlements", "perpetual_liquidation_fees"} <= output.keys()


@pytest.mark.parametrize("margin_enabled", [False, True])
def test_options_engine_outputs_respect_the_metric_contract(margin_enabled, tmp_path):
    codes = ["AAPL.US"]

    class FlatOptions:
        def generate(self, data_map):
            return []

    output = run_options_backtest(
        _config(codes, options_config={"margin_enabled": margin_enabled}),
        _AutoLoader(_frames(codes)), FlatOptions(), tmp_path,
    )
    assert output.keys() <= METRIC_KEY_CONDITIONS.keys()
    assert "warnings" in output
    assert ("options_margin_hold" in output) is margin_enabled
    assert ("options_rejected_opens" in output) is margin_enabled


def test_undeclared_engine_output_fails_before_a_run_card_is_published(tmp_path, monkeypatch):
    codes = ["AAPL.US"]
    config = _config(codes)
    engine = _select_market_engine(config, codes)
    monkeypatch.setattr(engine, "_engine_diagnostics", lambda: {"new_undeclared_metric": 99})
    with pytest.raises(ValueError, match="Undeclared backtest metrics: new_undeclared_metric"):
        engine.run_backtest(config, _AutoLoader(_frames(codes)), _LongSignal(), tmp_path)
    assert not (tmp_path / "artifacts" / "metrics.csv").exists()
    assert not (tmp_path / "run_card.json").exists()


def test_empty_metrics_use_declared_daily_defaults():
    assert _empty_metrics(100).keys() == DAILY_METRIC_DEFAULTS.keys()
    assert DAILY_METRIC_DEFAULTS.keys() <= METRIC_KEY_CONDITIONS.keys()


def test_flat_cash_run_exports_blank_sortino(tmp_path):
    from src.api.run_artifacts import load_backtest_metrics

    class StayInCash:
        def generate(self, data_map):
            return {code: pd.Series(0.0, index=frame.index) for code, frame in data_map.items()}

    codes = ["AAPL.US"]
    config = _config(codes)
    engine = _select_market_engine(config, codes)
    result = engine.run_backtest(config, _AutoLoader(_frames(codes)), StayInCash(), tmp_path)
    assert result["sortino"] is None
    row = pd.read_csv(tmp_path / "artifacts" / "metrics.csv", keep_default_na=False).iloc[0]
    assert row["sortino"] == ""
    saved = load_backtest_metrics(tmp_path)
    assert saved is not None
    assert saved.model_dump().get("sortino") is None
    assert saved.total_return == 0.0
