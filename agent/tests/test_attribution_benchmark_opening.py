"""Run attribution should reproduce the benchmark recorded by a real backtest."""

import json

import numpy as np
import pandas as pd
import pytest

from backtest import runner
from backtest.loaders import local_loader
from src.api.attribution_core import _build_attribution_payload


@pytest.mark.parametrize(
    ("benchmark", "warmup", "opening_return"),
    [("REF.US", 0, 0.2), ("REF.US", 3, -0.2), (None, 0, 0.2)],
    ids=["external", "external-after-warmup", "equal-weight"],
)
def test_factor_attribution_uses_the_saved_opening_benchmark_return(
    tmp_path, monkeypatch, benchmark, warmup, opening_return
):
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
    cash = 10_000
    (root / "config.json").write_text(
        json.dumps(
            {
                "codes": ["local:ASSET.US"],
                "source": "local",
                "benchmark": benchmark,
                "start_date": str(dates[0].date()),
                "end_date": str(dates[-1].date()),
                "warmup_bars": warmup,
                "initial_cash": cash,
                "slippage": 0,
                "slippage_us": 0,
            }
        )
    )
    runner.main(root)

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
