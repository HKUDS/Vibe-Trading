"""Verified history travels from compressed storage through the real backtest process."""

import json

import pandas as pd
import pytest

from src.config.accessor import get_env_config
from src.data_gateway.history_backtest import freeze_history
from src.data_gateway.history_router import _normalize
from src.data_gateway.history_store import HistoryStore
from src.tools.backtest_tool import run_backtest
from src.tools.path_utils import FileRoots


@pytest.fixture
def history_run(tmp_path, monkeypatch):
    def fetch(symbol, start, end, interval):
        times = pd.date_range(start, pd.Timestamp(end) + pd.Timedelta(days=1), inclusive="left", freq="h", tz="UTC")
        rows = [
            dict(
                trade_date=t.isoformat(),
                open=100,
                high=102,
                low=98,
                close=101,
                volume=50,
                execution_open=100,
                mark_open=101,
                mark_high=103,
                mark_low=99,
                mark_close=102,
                funding_rate=0.0002 if t.hour % 8 == 0 else 0.0,
                funding_settlement_time=t.isoformat() if t.hour % 8 == 0 else "NaT",
            )
            for t in times
        ]
        return _normalize(
            rows,
            symbol,
            start,
            end,
            interval,
            dict(source="binance", timezone="UTC", timestamp_basis="bar_open"),
            "crypto",
        )

    store = HistoryStore(tmp_path / "store", fetcher=fetch)
    monkeypatch.setattr("src.data_gateway.history_backtest.get_history_store", lambda: store)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    run = tmp_path / "run"
    (run / "code").mkdir(parents=True)
    spec = dict(
        codes=["BTC-USDT-PERP"], source="binance", interval="1H", start_date="2026-01-31", end_date="2026-02-01"
    )
    job = store.create(**spec)["id"]
    assert store.run(job)["state"] == "complete"
    try:
        yield run, dict(**spec, history_job_id=job), store
    finally:
        store.close()


def test_history_tool_runs_offline(history_run):
    run, config, _ = history_run
    (run / "config.json").write_text(json.dumps(config))
    (run / "code/signal_engine.py").write_text(
        "class SignalEngine:\n"
        "    def generate(self, data_map):\n"
        "        return {code: (frame['mark_close'] - frame['execution_open']) * 0 "
        "for code, frame in data_map.items()}\n"
    )
    result = json.loads(run_backtest(str(run), roots=FileRoots.from_config(get_env_config().api)))
    assert result["status"] == "ok", str(result)[:1800]
    assert (run / "artifacts/metrics.csv").is_file()
    assert result["history_job_id"] == config["history_job_id"]
    manifest = run / result["history_manifest"]
    assert json.loads(manifest.read_text())["history_job_id"] == config["history_job_id"]
    data = pd.read_csv(manifest.with_name("0.csv"))
    assert data.funding_settlement_time.notna().sum() == 6
    assert len(data) == 48 and data.funding_rate.max() == 0.0002


def test_history_refuses_mismatch_or_corruption(history_run):
    run, config, store = history_run
    for change in (
        dict(codes=["BTC-USDT"]),
        dict(interval="4H"),
        dict(source="ccxt"),
        dict(history_job_id=None),
        dict(start_date="2025-12-31"),
        dict(benchmark="SPY.US"),
    ):
        with pytest.raises(ValueError):
            freeze_history({**config, **change}, run)
    job = config["history_job_id"]
    last = store.status(job)["chunks"][-1]["idx"]
    path = store._path(job, last)
    assert path.is_file()
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="integrity"):
        freeze_history(config, run)


@pytest.mark.parametrize("fault", ["mark_close", "funding_settlement_time", "time", "volume"])
def test_bad_bar_never_publishes_a_snapshot(history_run, monkeypatch, fault):
    run, config, store = history_run
    read = store.read

    def damaged(*args):
        page = read(*args)
        page["rows"][0][fault] = None
        return page

    monkeypatch.setattr(store, "read", damaged)
    with pytest.raises(ValueError):
        freeze_history(config, run)
    assert not list(run.glob("history-*"))


def test_full_report_window_crosses_read_pages(history_run):
    run, config, store = history_run
    spec = {**config, "start_date": "2026-01-01", "end_date": "2026-12-22"}
    del spec["history_job_id"]
    job = store.create(**spec)["id"]
    assert store.run(job)["rows"] == 8544
    manifest = freeze_history(dict(**spec, history_job_id=job), run)
    data = pd.read_csv(manifest.with_name("0.csv"))
    assert len(data) == 8544 and data.funding_settlement_time.notna().sum() == 1068
    assert data.trade_date.is_unique


@pytest.mark.parametrize("job", ["", "selected-job"])
def test_unprepared_history_never_falls_back_to_network(job):
    from backtest.runner import fetch_data_map

    roots = FileRoots.from_config(get_env_config().api)
    with pytest.raises(ValueError, match="prepare the selected history"):
        fetch_data_map({"history_job_id": job}, roots=roots)
