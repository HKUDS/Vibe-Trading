"""Regression: options signals must fill on the next bar, not the signal date.

The options engine priced and filled a signal dated T with T's own close and
IV, so a signal computed on T's close embeded the information it was computed
from -- a full day of underlying move times delta on every options backtest.
The equity engines in the same framework execute the next bar; this pins the
options engine to the same convention. ``same_day_fill: True`` restores the
legacy same-date fill for strategies that want it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from backtest.engines.options_portfolio import bs_price, run_options_backtest

_DATES = pd.bdate_range("2025-01-01", periods=4)
_CLOSES = [100.0, 110.0, 90.0, 120.0]
_BARS = pd.DataFrame(
    {
        "open": _CLOSES,
        "high": [c + 1.0 for c in _CLOSES],
        "low": [c - 1.0 for c in _CLOSES],
        "close": _CLOSES,
        "volume": [1000, 1000, 1000, 1000],
    },
    index=_DATES,
)

_EXPIRY = "2025-02-21"
_STRIKE = 100.0
_QTY = 10


class _FlatLoader:
    name = "yfinance"

    def fetch(self, codes, start_date, end_date):  # noqa: ANN001
        return {"SPY": _BARS.copy()}


def _signal(date: str, expiry: str = _EXPIRY):
    class _Engine:
        def generate(self, data_map):  # noqa: ANN001
            return [
                {
                    "date": date,
                    "action": "open",
                    "underlying": "SPY",
                    "legs": [{"type": "call", "strike": _STRIKE, "expiry": expiry, "qty": _QTY}],
                }
            ]

    return _Engine()


def _fill_price(day: pd.Timestamp, iv: float) -> float:
    t = max((pd.Timestamp(_EXPIRY) - day).days / 365.0, 0.001)
    return bs_price(_BARS.at[day, "close"], _STRIKE, t, 0.0, iv, "call")


def _run(
    tmp_path: Path,
    *,
    date: str,
    same_day: bool = False,
    warmup_bars: int = 0,
    expiry: str = _EXPIRY,
):
    run_options_backtest(
        {
            "codes": ["SPY"],
            "start_date": "2025-01-01",
            "end_date": "2025-01-07",
            "source": "yfinance",
            "engine": "options",
            "initial_cash": 100_000.0,
            "commission": 0.0,
            **({"warmup_bars": warmup_bars} if warmup_bars else {}),
            "options_config": {
                "risk_free_rate": 0.0,
                "contract_multiplier": 1.0,
                **({"same_day_fill": True} if same_day else {}),
            },
        },
        _FlatLoader(),
        _signal(date, expiry=expiry),
        tmp_path,
    )
    return pd.read_csv(tmp_path / "artifacts" / "trades.csv")


def test_signal_dated_t_fills_on_the_next_bar(tmp_path: Path) -> None:
    trades = _run(tmp_path, date="2025-01-02")

    assert len(trades) == 1
    assert trades.iloc[0]["timestamp"] == "2025-01-03"
    assert trades.iloc[0]["price"] == pytest.approx(
        _fill_price(pd.Timestamp("2025-01-03"), 0.3), abs=1e-4
    )


def test_fill_price_uses_next_bar_spot_not_signal_date_spot(tmp_path: Path) -> None:
    """Pricing at 90 (2025-01-03) with an expiry 49 days out differs from 110."""
    trades = _run(tmp_path, date="2025-01-02")

    price_on_02 = bs_price(110.0, _STRIKE, max((pd.Timestamp(_EXPIRY) - pd.Timestamp("2025-01-02")).days / 365.0, 0.001), 0.0, 0.3, "call")
    assert trades.iloc[0]["price"] != pytest.approx(price_on_02)


def test_same_day_fill_flag_preserves_legacy_behavior(tmp_path: Path) -> None:
    trades = _run(tmp_path, date="2025-01-02", same_day=True)
    card = json.loads((tmp_path / "run_card.json").read_text())
    assert any("same_day_fill" in warning for warning in card["warnings"])

    assert len(trades) == 1
    assert trades.iloc[0]["timestamp"] == "2025-01-02"
    assert trades.iloc[0]["price"] == pytest.approx(
        _fill_price(pd.Timestamp("2025-01-02"), 0.3), abs=1e-4
    )


def test_signal_dated_before_first_bar_never_executes(tmp_path: Path) -> None:
    trades = _run(tmp_path, date="2024-12-31")
    assert len(trades) == 0


def test_signal_on_last_bar_has_no_next_bar_to_fill(tmp_path: Path) -> None:
    trades = _run(tmp_path, date="2025-01-06")
    assert len(trades) == 0


def test_last_warmup_bar_signal_fills_on_first_eval_bar(tmp_path: Path) -> None:
    """Equity parity: the warm-up cut applies after the signal shift, so a
    signal dated the last warm-up bar fills on the first evaluated bar."""
    trades = _run(tmp_path, date="2025-01-01", warmup_bars=1)

    assert len(trades) == 1
    assert trades.iloc[0]["timestamp"] == "2025-01-02"


def test_fill_on_expiry_bar_settles_same_bar_never_a_bar_late(tmp_path: Path) -> None:
    """Signal dated 2025-01-02 fills 2025-01-03 == expiry: settlement must
    happen on that bar (entry T floored at 0.001, intrinsic at expiry spot),
    not on the next bar at the next bar's spot."""
    trades = _run(tmp_path, date="2025-01-02", expiry="2025-01-03")

    assert list(trades["timestamp"]) == ["2025-01-03", "2025-01-03"]
    assert trades.iloc[0]["side"] == "buy"
    assert trades.iloc[1]["side"] == "expire"  # K=100 vs close 90: OTM
    assert trades.iloc[1]["price"] == pytest.approx(0.0)


# --- Fills on the underlying's own calendar (#2532) -------------------------
#
# The run walks the union of every underlying's bars. SPY trades 01-01 and
# 01-03; QQQ alone supplies 01-02. A SPY signal must neither decide nor fill
# on 01-02, where SPY has no close of its own.

_SPY_GAPPED = pd.DataFrame(
    {"open": [100.0, 90.0], "high": [100.0, 90.0], "low": [100.0, 90.0],
     "close": [100.0, 90.0], "volume": [1, 1]},
    index=pd.to_datetime(["2025-01-01", "2025-01-03"]),
)
_QQQ_DAILY = pd.DataFrame(
    {"open": [50.0] * 3, "high": [50.0] * 3, "low": [50.0] * 3,
     "close": [50.0] * 3, "volume": [1] * 3},
    index=pd.to_datetime(["2025-01-01", "2025-01-02", "2025-01-03"]),
)


class _GappedLoader:
    name = "local"

    def fetch(self, codes, start_date, end_date):  # noqa: ANN001
        return {"SPY": _SPY_GAPPED.copy(), "QQQ": _QQQ_DAILY.copy()}


def _run_gapped(tmp_path: Path, *, date: str, expiry: str = _EXPIRY, same_day: bool = False):
    run_options_backtest(
        {
            "codes": ["SPY", "QQQ"],
            "start_date": "2025-01-01",
            "end_date": "2025-01-03",
            "source": "local",
            "engine": "options",
            "initial_cash": 100_000.0,
            "commission": 0.0,
            "options_config": {
                "risk_free_rate": 0.0,
                "default_iv": 0.3,
                "contract_multiplier": 100,
                **({"same_day_fill": True} if same_day else {}),
            },
        },
        _GappedLoader(),
        _signal(date, expiry=expiry),
        tmp_path,
    )
    artifacts = tmp_path / "artifacts"
    return pd.read_csv(artifacts / "trades.csv"), pd.read_csv(artifacts / "equity.csv")


def test_fill_waits_for_the_underlyings_own_next_bar(tmp_path: Path) -> None:
    trades, equity = _run_gapped(tmp_path, date="2025-01-01")

    assert trades["side"].tolist() == ["buy"]
    assert trades.iloc[0]["timestamp"] == "2025-01-03"
    # 01-03 spot 90, 49 days to expiry, 30% vol: not 01-01's stale 100.
    expected = bs_price(90.0, _STRIKE, 49 / 365.0, 0.0, 0.3, "call")
    assert expected == pytest.approx(0.93872365, abs=1e-8)
    assert trades.iloc[0]["price"] == pytest.approx(expected, abs=1e-4)
    cash = equity.set_index("timestamp")["cash"]
    assert cash["2025-01-02"] == pytest.approx(100_000.0)
    assert cash["2025-01-03"] == pytest.approx(100_000.0 - expected * _QTY * 100, abs=1e-3)


def test_same_day_fill_uses_the_underlyings_decision_close(tmp_path: Path) -> None:
    trades, _ = _run_gapped(tmp_path, date="2025-01-01", same_day=True)

    assert trades["side"].tolist() == ["buy"]
    assert trades.iloc[0]["timestamp"] == "2025-01-01"
    assert trades.iloc[0]["price"] == pytest.approx(
        bs_price(100.0, _STRIKE, 51 / 365.0, 0.0, 0.3, "call"), abs=1e-4
    )


@pytest.mark.parametrize("same_day", [False, True])
def test_signal_dated_where_its_underlying_has_no_close_is_rejected(
    tmp_path: Path, same_day: bool
) -> None:
    """01-02 is on the run's calendar (QQQ) but SPY has no close there: the
    instruction is refused visibly on that bar, never filled or dropped."""
    trades, equity = _run_gapped(tmp_path, date="2025-01-02", same_day=same_day)

    assert trades["side"].tolist() == ["reject"]
    assert trades.iloc[0]["timestamp"] == "2025-01-02"
    assert trades.iloc[0]["code"] == "SPY"
    assert trades.iloc[0]["reason"] == "underlying has no bar on the signal date"
    assert equity["cash"].tolist() == pytest.approx([100_000.0] * 3)


def test_fill_delayed_past_expiry_is_rejected(tmp_path: Path) -> None:
    """Decided 01-01 for a 01-02 expiry; SPY's next close is 01-03, after it."""
    trades, equity = _run_gapped(tmp_path, date="2025-01-01", expiry="2025-01-02")

    assert trades["side"].tolist() == ["reject"]
    assert trades.iloc[0]["timestamp"] == "2025-01-03"
    assert trades.iloc[0]["reason"] == "option expired before the fill bar"
    assert equity["cash"].tolist() == pytest.approx([100_000.0] * 3)


@pytest.mark.parametrize(("action", "counted"), [("open", 1), ("close", 0)])
def test_unpriced_signal_counts_as_a_rejected_open_only_when_it_opens(
    tmp_path: Path, action: str, counted: int
) -> None:
    """A close refused for a missing underlying bar is a reject row, but
    ``options_rejected_opens`` counts refused opens only."""

    class _Engine:
        def generate(self, data_map):  # noqa: ANN001
            return [
                {
                    "date": "2025-01-02",
                    "action": action,
                    "underlying": "SPY",
                    "legs": [{"type": "call", "strike": _STRIKE, "expiry": _EXPIRY, "qty": _QTY}],
                }
            ]

    run_options_backtest(
        {
            "codes": ["SPY", "QQQ"],
            "start_date": "2025-01-01",
            "end_date": "2025-01-03",
            "source": "local",
            "engine": "options",
            "initial_cash": 100_000.0,
            "commission": 0.0,
            "options_config": {"risk_free_rate": 0.0, "default_iv": 0.3, "contract_multiplier": 100},
        },
        _GappedLoader(),
        _Engine(),
        tmp_path,
    )
    artifacts = tmp_path / "artifacts"
    trades = pd.read_csv(artifacts / "trades.csv")
    metrics = pd.read_csv(artifacts / "metrics.csv")

    assert trades["side"].tolist() == ["reject"]
    assert metrics.iloc[0]["options_rejected_opens"] == counted


def test_missing_expiry_close_cannot_settle_at_another_symbols_bar(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Missing valid expiry close for SPY on 2025-01-02"):
        _run_gapped(tmp_path, date="2025-01-01", expiry="2025-01-02", same_day=True)


def test_future_closes_cannot_rewrite_an_option_order(tmp_path: Path) -> None:
    class MeanEngine:
        def generate(self, data_map):
            frame = data_map["SPY"]
            orders = [
                _signal(str(day.date())).generate({})[0]
                for day in frame.index[frame.close > frame.close.mean()]
            ]
            # The execution price and subsequent calls must use the original data.
            frame["close"] = 1
            return orders

    class Loader:
        name = "local"

        def fetch(self, codes, start_date, end_date):
            return {"SPY": _BARS.loc[:end_date].copy()}

    for end in ("2025-01-03", "2025-01-06"):
        run_options_backtest(
            dict(codes=["SPY"], start_date="2025-01-01", end_date=end, engine="options",
                 source="local", options_config={"risk_free_rate": 0.0, "default_iv": 0.3}),
            Loader(), MeanEngine(), tmp_path / end,
        )
        trades = pd.read_csv(tmp_path / end / "artifacts/trades.csv")
        assert trades.timestamp.tolist() == ["2025-01-03"]
        assert trades.price.iloc[0] == pytest.approx(_fill_price(_DATES[2], 0.3), abs=0.0001)


def test_same_day_fill_string_cannot_enable_legacy_fill(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="same_day_fill must be a boolean"):
        run_options_backtest(
            {"codes": ["SPY"], "options_config": {"same_day_fill": "false"}},
            _FlatLoader(), _signal("2025-01-02"), tmp_path,
        )


def test_other_exchange_cannot_trigger_early_expiry_or_leak_prices(tmp_path: Path) -> None:
    ny = pd.DatetimeIndex(["2025-01-02 15:55", "2025-01-03 15:55", "2025-01-06 15:55"],
                          tz="America/New_York")
    hk = pd.DatetimeIndex(["2025-01-02 15:55", "2025-01-03 15:55", "2025-01-06 15:55"],
                          tz="Asia/Hong_Kong")

    class Loader:
        name = "local"

        def fetch(self, codes, start_date, end_date):
            return {
                "SPY": _BARS.iloc[[0, 1, 3]].set_axis(ny),
                "0700.HK": _QQQ_DAILY.set_axis(hk),
            }

    class Strategy:
        def generate(self, data_map):
            # When Hong Kong closes, the US close for that day is still unknown.
            if len(data_map["0700.HK"]) == 1 and data_map["SPY"].empty:
                return []
            if len(data_map["0700.HK"]) == len(data_map["SPY"]) == 1:
                return _signal("2025-01-02", expiry="2025-01-06").generate({})
            return []

    run_options_backtest(
        dict(codes=["SPY", "0700.HK"], interval="5m", engine="options", source="local",
             start_date="2025-01-02", end_date="2025-01-06"),
        Loader(), Strategy(), tmp_path, bars_per_year=None,
    )
    trades = pd.read_csv(tmp_path / "artifacts/trades.csv")
    assert trades.side.tolist() == ["buy", "exercise"]
    assert trades.timestamp.tolist() == [ny[1].isoformat(), ny[2].isoformat()]
    assert trades.price.iloc[-1] == 20.0


def test_missing_last_session_cannot_leave_expired_position_open(tmp_path: Path) -> None:
    # The loader stops on Jan 6 while the requested end and expiry are Jan 7.
    with pytest.raises(ValueError, match="Missing valid expiry close for SPY on 2025-01-07"):
        _run(tmp_path, date="2025-01-01", expiry="2025-01-07")
