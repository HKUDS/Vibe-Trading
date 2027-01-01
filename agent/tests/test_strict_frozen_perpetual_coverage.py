"""Sealed strict perpetual inputs must retain every selected UTC bar open."""

import hashlib
import json

import pandas as pd
import pytest

from backtest import runner
from src.tools.path_utils import FileRoots

CODE = "BTC-USDT-PERP"
BRACKETS = (
    '[{"bracket_tier":1,"notional_cap":100000000,'
    '"maintenance_rate":0.004,"cumulative_maintenance_amount":0}]'
)


def _fixture(dates):
    """Synthetic bars with one nonzero funding event, never live data."""
    return pd.DataFrame(
        {
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 1000,
            "execution_open": 100.0,
            "mark_open": 102.0,
            "mark_high": 103.0,
            "mark_low": 101.0,
            "mark_close": 102.0,
            "funding_rate": [0.001 if i == 8 else 0.0 for i in range(len(dates))],
            "funding_settlement_time": [
                ts if i % 8 == 0 else pd.NaT for i, ts in enumerate(dates)
            ],
            "maintenance_brackets": BRACKETS,
            "maintenance_bracket_version": "synthetic-fixture-v1",
        },
        index=dates,
    )


def _snapshot(tmp_path, frame, *, code=CODE, interval="1H"):
    csv = tmp_path / "bars.csv"
    frame.to_csv(csv, index_label="timestamp")
    entry = {"path": csv.name, "sha256": hashlib.sha256(csv.read_bytes()).hexdigest()}
    if frame.index.tz is not None:
        entry["timezone"] = str(frame.index.tz)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "interval": interval,
                "sources": ["binance"],
                "frames": {code: entry},
            }
        ),
        encoding="utf-8",
    )
    return path


def _read(tmp_path, monkeypatch, frame, *, code=CODE, interval="1H", **overrides):
    path = _snapshot(tmp_path, frame, code=code, interval=interval)
    config = {
        "codes": [code],
        "source": "binance",
        "interval": interval,
        "start_date": "2026-12-01",
        "end_date": "2026-12-01",
        "perpetual_strict": True,
        "funding_mode": "data",
        "margin_mode": "isolated",
        "frozen_data_manifest": str(path),
        **overrides,
    }
    roots = FileRoots("", "", str(tmp_path), tmp_path, tmp_path, tmp_path, tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("Frozen input attempted source fetch")

    monkeypatch.setattr(runner, "_fetch_source_data_map", forbidden)
    return runner.fetch_data_map(config, roots=roots).data_map[code]


@pytest.mark.parametrize(
    "interval, freq",
    [
        ("1m", "min"),
        ("5m", "5min"),
        ("15m", "15min"),
        ("30m", "30min"),
        ("1H", "h"),
        ("4H", "4h"),
    ],
)
def test_complete_continuous_grid_keeps_bar_fields(
    tmp_path, monkeypatch, interval, freq
):
    dates = pd.date_range(
        "2026-12-01", "2026-12-02", freq=freq, tz="UTC", inclusive="left"
    )
    frame = _fixture(dates)
    actual = _read(tmp_path, monkeypatch, frame, interval=interval)
    pd.testing.assert_index_equal(actual.index, dates, check_names=False)
    assert actual["funding_rate"].tolist() == frame["funding_rate"].tolist()
    assert actual["mark_open"].tolist() == frame["mark_open"].tolist()


@pytest.mark.parametrize("dropped", [0, 8, 23], ids=["leading", "funding", "trailing"])
def test_missing_bar_rejected_even_when_csv_hash_is_valid(
    tmp_path, monkeypatch, dropped
):
    dates = pd.date_range("2026-12-01", periods=24, freq="h", tz="UTC")
    frame = _fixture(dates).drop(dates[dropped])
    with pytest.raises(
        ValueError,
        match=r"incomplete strict perpetual frozen data coverage.*got 23",
    ):
        _read(tmp_path, monkeypatch, frame)


@pytest.mark.parametrize("shift_all", [False, True])
def test_off_grid_bar_rejected_without_changing_count(tmp_path, monkeypatch, shift_all):
    dates = pd.date_range("2026-12-01", periods=24, freq="h", tz="UTC")
    frame = _fixture(dates)
    frame.index = (
        dates + pd.Timedelta(minutes=30)
        if shift_all
        else dates.where(dates != dates[8], dates + pd.Timedelta(minutes=30))
    )
    with pytest.raises(ValueError, match="coverage"):
        _read(tmp_path, monkeypatch, frame)


@pytest.mark.parametrize("zone", [None, "UTC", "America/New_York"])
def test_exact_timed_window_can_slice_wider_snapshot(tmp_path, monkeypatch, zone):
    dates = pd.date_range("2026-12-01", periods=48, freq="h", tz="UTC")
    if zone is None:
        dates = dates.tz_localize(None)
        start, end = "2026-12-01T06:20:00", "2026-12-01T12:10:00"
    else:
        dates = dates.tz_convert(zone)
        start, end = "2026-12-01T03:20:00-03:00", "2026-12-01T10:10:00-02:00"
    frame = _fixture(dates).drop(dates[0])  # missing bar outside requested window
    actual = _read(tmp_path, monkeypatch, frame, start_date=start, end_date=end)
    assert actual.index.tolist() == dates[7:13].tolist()


@pytest.mark.parametrize("day, count", [("2026-03-08", 23), ("2026-11-01", 25)])
def test_date_only_bounds_follow_source_calendar_across_dst(
    tmp_path, monkeypatch, day, count
):
    start = pd.Timestamp(day, tz="America/New_York")
    next_day = pd.Timestamp(day) + pd.Timedelta(days=1)
    end = next_day.tz_localize("America/New_York")
    dates = pd.date_range(start, end, freq="h", inclusive="left")
    actual = _read(tmp_path, monkeypatch, _fixture(dates), start_date=day, end_date=day)
    assert len(actual) == count
    assert actual.index.tolist() == dates.tolist()


@pytest.mark.parametrize(
    "code, interval, strict",
    [
        (CODE, "1H", False),
        ("AAPL.US", "1H", True),
        ("BTC-USDT", "1H", True),
        (CODE, "1D", True),
    ],
)
def test_other_frozen_calendar_contracts_are_unchanged(
    tmp_path, monkeypatch, code, interval, strict
):
    dates = pd.date_range("2026-12-01", periods=3, freq="h", tz="UTC")
    frame = _fixture(dates).drop(dates[1])
    actual = _read(
        tmp_path,
        monkeypatch,
        frame,
        code=code,
        interval=interval,
        perpetual_strict=strict,
    )
    assert len(actual) == 2


@pytest.mark.parametrize("drop", [False, True])
def test_partial_hour_string_preserves_existing_calendar_selection(
    tmp_path, monkeypatch, drop
):
    dates = pd.date_range("2026-12-01", periods=24, freq="5min", tz="UTC")
    frame = _fixture(dates)
    if drop:
        frame = frame.loc[:"2026-12-01 01:00:00"]
        with pytest.raises(ValueError, match="coverage"):
            _read(
                tmp_path,
                monkeypatch,
                frame,
                interval="5m",
                start_date="2026-12-01T00:00",
                end_date="2026-12-01 01",
            )
    else:
        actual = _read(
            tmp_path,
            monkeypatch,
            frame,
            interval="5m",
            start_date="2026-12-01T00:00",
            end_date="2026-12-01 01",
        )
        assert len(actual) == 24


def test_date_before_skipped_midnight(tmp_path, monkeypatch):
    dates = pd.date_range("2026-09-05", periods=24, freq="h", tz="America/Santiago")
    actual = _read(
        tmp_path,
        monkeypatch,
        _fixture(dates),
        start_date="2026-09-05",
        end_date="2026-09-05",
    )
    assert len(actual) == 24


def test_exact_single_bar_window(tmp_path, monkeypatch):
    dates = pd.date_range("2026-12-01 08:00", periods=1, freq="h", tz="UTC")
    actual = _read(
        tmp_path,
        monkeypatch,
        _fixture(dates),
        start_date="2026-12-01T08:00:00Z",
        end_date="2026-12-01T08:00:00Z",
    )
    assert actual.index.tolist() == dates.tolist()


def test_runner_does_not_publish_a_run_with_missing_funding_hour(tmp_path, monkeypatch):
    """Exercise the actual backtest entry point, not only the reader."""
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    dates = pd.date_range("2026-12-01", periods=24, freq="h", tz="UTC")
    frame = _fixture(dates)

    def forbidden(*args, **kwargs):
        pytest.fail("Frozen input attempted source fetch")

    monkeypatch.setattr(runner, "_fetch_source_data_map", forbidden)
    for name, data in (("complete", frame), ("funding-gap", frame.drop(dates[8]))):
        run = tmp_path / name
        (run / "code").mkdir(parents=True)
        manifest = _snapshot(run, data)
        (run / "config.json").write_text(
            json.dumps(
                {
                    "codes": [CODE],
                    "source": "binance",
                    "interval": "1H",
                    "start_date": "2026-12-01",
                    "end_date": "2026-12-01",
                    "initial_cash": 10000,
                    "leverage": 2.0,
                    "perpetual_strict": True,
                    "funding_mode": "data",
                    "margin_mode": "isolated",
                    "frozen_data_manifest": str(manifest),
                }
            ),
            encoding="utf-8",
        )
        (run / "code" / "signal_engine.py").write_text(
            "import pandas as pd\nclass SignalEngine:\n"
            "    def generate(self, data_map):\n"
            "        return {code: pd.Series(0.5, index=frame.index) for code, frame in data_map.items()}\n",
            encoding="utf-8",
        )
        if name == "complete":
            runner.main(run)
            summary = json.loads(
                (run / "artifacts" / "perpetual_summary.json").read_text()
            )
            assert summary["total_funding_pnl"] < 0
            assert (run / "run_card.json").is_file()
        else:
            with pytest.raises(ValueError, match="coverage"):
                runner.main(run)
            assert not (run / "run_card.json").exists()
            assert not (run / "artifacts" / "perpetual_summary.json").exists()
