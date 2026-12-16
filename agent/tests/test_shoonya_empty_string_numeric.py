"""Shoonya blank numbers must never crash a read or stand in for observed zero."""

from __future__ import annotations

import pytest

from src.trading.connectors.shoonya import sdk as sh


@pytest.mark.parametrize("value", ["", None])
def test_optional_unreported_numbers(value):
    assert sh._optional({"n": value}, "n") is None
    assert sh._optional({"n": value}, "n", whole=True) is None


def test_optional_numbers_keep_zero_and_reject_bad_data():
    assert sh._optional({"n": "0"}, "n") == 0
    assert sh._optional({"n": "123.45"}, "n") == 123.45
    assert sh._optional({"n": "100.00"}, "n", whole=True) == 100
    for value in ("abc", "nan", "inf", True):
        with pytest.raises(ValueError):
            sh._optional({"n": value}, "n")


class _FakeShoonyaApi:
    """Minimal stub returning canned payloads with empty-string numerics."""

    def __init__(self, *, positions=None, quote=None, bars=None, orders=None):
        self._positions = positions
        self._quote = quote
        self._bars = bars
        self._orders = orders

    def get_positions(self):
        return self._positions

    def get_quotes(self, exchange, token):
        return self._quote

    def get_daily_price_series(self, **kw):
        return self._bars

    def get_time_price_series(self, **kw):
        return self._bars

    def get_order_book(self):
        return self._orders


def _patch_login(monkeypatch, fake):
    monkeypatch.setattr(sh, "_login", lambda cfg: fake)


def test_get_positions_tolerates_empty_string_numerics(monkeypatch) -> None:
    """Shoonya returns ``""`` for unset position fields — must not crash."""
    fake = _FakeShoonyaApi(positions=[{
        "tsym": "RELIANCE",
        "exch": "NSE",
        "prd": "CNC",
        "netqty": "",
        "netavgprc": "",
        "lp": "",
        "urmtom": "",
        "rpnl": "",
        "daybuyqty": "",
        "daysellqty": "",
    }])
    _patch_login(monkeypatch, fake)
    cfg = sh.ShoonyaConfig(profile="paper")
    result = sh.get_positions(cfg)
    assert result["status"] == "error" and "positions" not in result


def test_get_quote_tolerates_empty_string_numerics(monkeypatch) -> None:
    """Shoonya returns ``""`` for unset quote fields — must not crash."""
    fake = _FakeShoonyaApi(quote={
        "lp": "", "o": "", "h": "", "l": "", "c": "",
        "v": "", "bp1": "", "sp1": "",
    })
    _patch_login(monkeypatch, fake)
    cfg = sh.ShoonyaConfig(profile="paper")
    result = sh.get_quote("RELIANCE", config=cfg)
    assert result["status"] == "error" and "quote" not in result


def test_get_historical_bars_tolerates_empty_string_numerics(monkeypatch) -> None:
    """Shoonya returns ``""`` for unset OHLCV fields — must not crash."""
    fake = _FakeShoonyaApi(bars=[{
        "time": "2026-01-01",
        "into": "", "inth": "", "intl": "", "intc": "", "intv": "",
    }])
    _patch_login(monkeypatch, fake)
    cfg = sh.ShoonyaConfig(profile="paper")
    result = sh.get_historical_bars("RELIANCE", config=cfg, period="1d")
    assert result["status"] == "error" and "bars" not in result


def test_order_to_dict_tolerates_empty_string_numerics() -> None:
    """``_order_to_dict`` must not crash on empty-string qty/prc fields."""
    row = sh._order_to_dict({
        "norenordno": "ORD1",
        "tsym": "RELIANCE",
        "exch": "NSE",
        "trantype": "B",
        "prctyp": "LMT",
        "qty": "",
        "fillshares": "",
        "prc": "",
        "status": "PENDING",
        "prd": "CNC",
    })
    assert row["quantity"] is row["filled_qty"] is row["price"] is None


def test_positions_mixed_empty_and_valid_values(monkeypatch) -> None:
    """A mix of empty and valid fields must parse correctly."""
    fake = _FakeShoonyaApi(positions=[
        {"tsym": "A", "exch": "NSE", "prd": "CNC", "netqty": "100", "netavgprc": "200.5",
         "lp": "210", "urmtom": "950", "rpnl": "", "daybuyqty": "100", "daysellqty": ""},
        {"tsym": "B", "exch": "NSE", "prd": "CNC", "netqty": "0", "netavgprc": "",
         "lp": "", "urmtom": "", "rpnl": "500", "daybuyqty": "", "daysellqty": ""},
    ])
    _patch_login(monkeypatch, fake)
    cfg = sh.ShoonyaConfig(profile="paper")
    result = sh.get_positions(cfg)
    assert result["status"] == "ok"
    r0, r1 = result["positions"]
    assert r0["quantity"] == 100 and r0["average_cost"] == 200.5
    assert r0["ltp"] == 210.0 and r0["unrealized_pnl"] == 950.0
    assert r0["realized_pnl"] is None
    assert r1["quantity"] == 0 and r1["average_cost"] is None
    assert r1["realized_pnl"] == 500.0  # valid value preserved
