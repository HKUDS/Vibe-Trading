"""Deterministic imitation and temporal leakage tests."""

import numpy as np
import pandas as pd
import pytest

from src.paper.calendar import session
from src.personal.learner import evaluate, fit
from src.personal.study import reconstruct
from src.personal.validation import learn


def world(random=False):
    rng = np.random.default_rng(27)
    dates = pd.DatetimeIndex([d for d in pd.bdate_range("2021-01-04", "2025-12-31") if session("us",d.date())])
    frames = {}
    records = []
    for symbol in ["AAPL.US","AMD.US","NVDA.US","MSFT.US","INTC.US","TSLA.US","META.US","AMZN.US","SPY.US"]:
        returns = rng.normal(0, 0.012, len(dates))
        close = 40 * (1+returns).cumprod()
        prices = np.roll(close, 1)
        frames[symbol] = pd.DataFrame(dict(open=prices, close=close, high=np.maximum(prices,close),
                                           low=np.minimum(prices,close), volume=rng.integers(1000,3000,len(dates))),
                                      index=dates)
        if symbol=="SPY.US":
            continue
        entry = None
        for i in range(265,len(dates)):
            if entry is not None:
                if i-entry < 4:
                    continue
                side,entry = "sell",None
            elif i == 265 or (rng.random()<0.05 if random else returns[i-1] < -0.02):
                side,entry = "buy",i
            else:
                continue
            records.append(dict(symbol=symbol,when=dates[i].isoformat(),side=side,qty=100,price=prices[i],fee=1))
    return sorted(records,key=lambda r:r["when"]),frames


@pytest.fixture(scope="module")
def study():
    return reconstruct(*world(),100000)


def test_two_splits_and_filled_frequency(study):
    result = learn(study)
    assert result["accepted"], result["quarters"]
    assert result["model"]["hold"] == 4
    assert all(q["actual"] >= 15 and q["p"] < 0.01 for q in result["quarters"])


def test_no_signal_no_model():
    result = learn(reconstruct(*world(True), 100000))
    assert not result["accepted"] and result["model"] is None


def test_held_out_prices_cannot_change_parameters(study):
    model, start = fit(study,len(study.dates))
    records, frames = world()
    frames["AAPL.US"].loc[study.dates[start]:,"close"] *= 2
    other = reconstruct(records,frames,100000)
    assert fit(other,len(other.dates))[0] == model


def test_saturated_pool_cannot_pass():
    actual = [(i, c) for i in range(8) for c in ("A","B")]
    buckets = [(i, ["A","B"], ["A","B"]) for i in range(8)]
    result = evaluate(actual,buckets)
    assert result["p"] == 1 and result["matched"] == 16 and not result["passed"]


def test_canonical_backtest_binds_and_does_not_change_original(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run
    from src.paper.personal import SOURCE

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    report = experiment(model, study.frames, first, study.dates[-1].date().isoformat(), 100000, robustness=True)
    assert "total_return" in report["metrics"]
    assert len(report["variants"]) == 2
    assert load_run(report["run_id"]).source == SOURCE
    assert load_run(report["run_id"]).config["signal_parameters"]["model"] == model


def test_explicit_transfer_to_hk_uses_local_sessions_and_preserves_model(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    end = study.dates[-1].date().isoformat()
    idx = pd.DatetimeIndex([d for d in pd.bdate_range("2022-01-01",end) if session("hk",d.date())])
    frames = {}
    for c,s in zip(["00700.HK","00005.HK","02800.HK"],["AAPL.US","MSFT.US","SPY.US"]):
        frames[c] = study.frames[s].iloc[-len(idx):].copy().set_axis(idx)
    report = experiment(model,frames,first,end,1000000,target=["00700.HK","00005.HK"])
    assert report["derived"] and report["market"] == "hk"
    assert report["sessions"] == len(idx[idx>=first])
    assert model["benchmark"] == "SPY.US"
    assert load_run(report["run_id"]).config["benchmark"] == "02800.HK"
    assert (tmp_path/"runs"/report["run_id"]/"artifacts/fills.jsonl").read_text().strip()
    with pytest.raises(ValueError,match="single_market"):
        experiment(model,frames,first,end,1000000,target=["00700.HK","MSFT.US"])
