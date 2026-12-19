"""Run attribution should reproduce the benchmark recorded by a real backtest."""

import json

import numpy as np
import pandas as pd
import pytest

from backtest import runner
from backtest.loaders import local_loader
from src.api.attribution_core import _build_attribution_payload


_CASH = 10_000


def _run_backtest(tmp_path, monkeypatch, benchmark, warmup, opening_return):
    """Run a real local backtest whose reference opens away from its first close.

    Returns:
        The run directory and its bar dates.
    """
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    dates = pd.bdate_range("2026-01-05", periods=70)
    closes = 100 * np.cumprod(1 + (np.arange(len(dates)) % 7 - 3) / 500)
    opens = np.r_[closes[0], closes[:-1]]
    opens[warmup] = closes[warmup] / (1 + opening_return)
    prices = tmp_path / "prices.csv"
    pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": np.maximum(opens, closes),
            "low": np.minimum(opens, closes),
            "close": closes,
            "volume": 1_000_000,
        }
    ).to_csv(prices, index=False)
    source = tmp_path / "bridge.json"
    source.write_text(
        json.dumps(
            {
                "sources": [
                    {"symbol": symbol, "type": "csv", "path": str(prices)}
                    for symbol in ("ASSET.US", "REF.US")
                ]
            }
        )
    )
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", source)
    root = tmp_path / "baseline"
    (root / "code").mkdir(parents=True)
    (root / "code/signal_engine.py").write_text(
        "class SignalEngine:\n    def generate(self, data_map):\n"
        "        return {symbol: frame.close * 0 + 0.5 for symbol, frame in data_map.items()}\n"
    )
    (root / "config.json").write_text(
        json.dumps(
            {
                "codes": ["local:ASSET.US"],
                "source": "local",
                "benchmark": benchmark,
                "start_date": str(dates[0].date()),
                "end_date": str(dates[-1].date()),
                "warmup_bars": warmup,
                "initial_cash": _CASH,
                "slippage": 0,
                "slippage_us": 0,
            }
        )
    )
    runner.main(root)
    return root, dates


@pytest.mark.parametrize(
    ("benchmark", "warmup", "opening_return"),
    [("REF.US", 0, 0.2), ("REF.US", 3, -0.2), (None, 0, 0.2)],
    ids=["external", "external-after-warmup", "equal-weight"],
)
def test_factor_attribution_uses_the_saved_opening_benchmark_return(
    tmp_path, monkeypatch, benchmark, warmup, opening_return
):
    cash = _CASH
    root, dates = _run_backtest(tmp_path, monkeypatch, benchmark, warmup, opening_return)

    saved = pd.read_csv(root / "artifacts/equity.csv")
    assert saved["timestamp"].iloc[0] == str(dates[warmup].date())
    expected = saved["benchmark_equity"].to_numpy() / cash - 1
    assert expected[0] == pytest.approx(opening_return)
    assert saved["ret"].iloc[0] - saved["active_ret"].iloc[0] == pytest.approx(
        opening_return
    )
    payload = _build_attribution_payload(root)
    assert payload["benchmark"]["ticker"] == benchmark
    factor = payload["factor"]
    assert factor is not None
    assert factor["n_obs"] == len(saved)
    np.testing.assert_allclose(
        [row["benchmark"] for row in factor["cumulative"]], expected, rtol=0, atol=1e-12
    )

    wealth = np.r_[cash, saved["benchmark_equity"].to_numpy()]
    returns = wealth[1:] / wealth[:-1] - 1
    design = np.c_[returns, np.ones(len(saved))]
    portfolio_returns = saved["ret"].to_numpy()
    beta, alpha = np.linalg.lstsq(design, portfolio_returns, rcond=None)[0]
    assert factor["beta"] == pytest.approx(beta)
    assert factor["alpha_per_period"] == pytest.approx(alpha, abs=1e-12)
    rolling, *_ = np.linalg.lstsq(design[:60], portfolio_returns[:60], rcond=None)
    assert factor["rolling"][0]["beta"] == pytest.approx(rolling[0])


@pytest.mark.parametrize("active_return", [None, np.nan], ids=["missing", "invalid"])
def test_legacy_attribution_without_an_opening_return_keeps_the_first_close(
    tmp_path, active_return
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    frame = pd.DataFrame(
        {
            "timestamp": pd.bdate_range("2026-01-05", periods=12),
            "ret": np.zeros(12),
            "benchmark_equity": np.linspace(110, 121, 12),
        }
    )
    if active_return is not None:
        frame["active_ret"] = [active_return, *([0.0] * 11)]
    frame.to_csv(artifacts / "equity.csv", index=False)

    points = _build_attribution_payload(tmp_path)["factor"]["cumulative"]
    assert points[0]["benchmark"] == 0.0
    assert points[-1]["benchmark"] == pytest.approx(121 / 110 - 1)


@pytest.mark.parametrize(
    ("warmup", "opening_return"), [(0, 0.2), (3, -0.2)], ids=["external", "external-after-warmup"]
)
def test_brinson_benchmark_return_includes_the_opening_bar(
    tmp_path, monkeypatch, warmup, opening_return
):
    """#2547: the saved benchmark equity starts at the first close, so last /
    first drops the reference's move from its first open to that close."""
    root, _ = _run_backtest(tmp_path, monkeypatch, "REF.US", warmup, opening_return)

    saved = pd.read_csv(root / "artifacts/equity.csv")
    reported = pd.read_csv(root / "artifacts/metrics.csv")["benchmark_return"].iloc[0]
    expected = saved["benchmark_equity"].iloc[-1] / _CASH - 1
    assert reported == pytest.approx(expected, abs=1e-6)
    brinson = _build_attribution_payload(root)["brinson"]
    assert brinson is not None
    assert brinson["mode"] == "asset_class"
    assert brinson["benchmark_return"] == pytest.approx(expected, abs=1e-12)
    assert brinson["active_return"] == pytest.approx(
        brinson["portfolio_return"] - expected, abs=1e-12
    )


@pytest.mark.parametrize("warmup,last,active", [(100, 100, 0), (10, 100, 0), (10, 110, 0.025)])
def test_brinson_uses_only_evaluated_bars(tmp_path, warmup, last, active):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    times = pd.date_range("2026-01-05 09:30", periods=5, freq="5min", tz="Asia/Shanghai")
    pd.DataFrame({"timestamp": times[1:4], "ret": 0}).to_csv(artifacts / "equity.csv", index=False)
    pd.DataFrame({"timestamp": times[1:4], "AAA": .75, "BBB": .25}).to_csv(
        artifacts / "positions.csv", index=False
    )
    for symbol, prices in (("AAA", [warmup, 100, 100, last, last]), ("BBB", [100] * 5)):
        pd.DataFrame({"trade_date": times, "close": prices}).to_csv(
            artifacts / f"ohlcv_{symbol}.csv", index=False
        )
    result = _build_attribution_payload(tmp_path)
    assert result["brinson"]["active_return"] == pytest.approx(active)
