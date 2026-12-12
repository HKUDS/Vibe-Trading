"""Paper v2 daily-bar rules and SQLite lifecycle regressions."""

from datetime import UTC, date, datetime
from decimal import Decimal
import sqlite3

import pandas as pd
import pytest

from backtest.engines.china_a import ChinaAEngine
from backtest.engines.global_equity import GlobalEquityEngine
from src.paper.calendar import execution_time, probe_status, session
from src.paper.fees import calculate, snapshot
from src.paper.fill import decide, size_allowed
from src.paper.ledger import Ledger
from src.paper.orders import cancel, submit
from src.paper.prices import Bar, Instrument, InstrumentError, Prices
from src.paper.settle import settle


def _date(text):
    return date.fromisoformat(text)


def _time(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _instrument(symbol, market, _deadline):
    return Instrument(symbol, market, {"cn_a": "CNY", "hk": "HKD", "us": "USD"}[market],
                      _date("2010-01-04"), symbol in {"510300.SH", "02800.HK", "SPY.US"})


def _bar(day, values, source="tencent"):
    return Bar(_date(day), *map(Decimal, (*values, "5000")), source)


def _prices(ledger, series):
    def fetch(**kwargs):
        output = {"_provenance": {}}
        assert kwargs["adjustment"] == "raw" and kwargs["as_frames"] and kwargs["include_provenance"]
        for symbol in kwargs["codes"]:
            rows = [
                dict(date=day, open=o, high=h, low=l, close=c, volume=1000)
                for day, (o, h, l, c) in series.get(symbol, {}).items()
                if kwargs["start_date"] <= day <= kwargs["end_date"]
            ]
            if rows:
                output[symbol] = pd.DataFrame(rows)
                output[symbol].attrs["adjustment"] = "raw"
                output["_provenance"][symbol] = {"source": "tencent"}
        return output
    return Prices(ledger, fetch)


def test_storage_injection_and_idempotent_opening(tmp_path):
    """Independent stores share no account state and failed writes roll back."""
    with Ledger.open(tmp_path / "first.db") as first, Ledger.open(tmp_path / "second.db") as second:
        now = _time("2026-12-04T00:00")
        account = first.create("main", "CNY", "99.995", now, request_id="create")
        assert first.create("main", "CNY", 100, now, request_id="create") == account
        assert first.cash(account, "CNY") == Decimal("100.00")
        with pytest.raises(KeyError):
            second.account(account)
        with pytest.raises(RuntimeError), first.transaction():
            first.set_cash(account, "CNY", Decimal("-10"))
            raise RuntimeError("abort")
        assert first.cash(account, "CNY") == Decimal("100.00")
        assert first.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert first.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    with sqlite3.connect(tmp_path / "first.db") as connection:
        assert connection.execute("SELECT amount FROM cash_balances").fetchone()[0] == "100.00"


@pytest.mark.parametrize("market", ["cn_a", "hk", "us"])
def test_engine_baseline_fee_matches_backtest(market):
    """Current stock fees match the corresponding engine to one cent."""
    engine = ChinaAEngine({}) if market == "cn_a" else GlobalEquityEngine({}, market=market)
    rate = calculate(snapshot("engine", market, {}), market, _date("2026-08-12"), "sell", 1000, Decimal("23.45"))
    assert abs(rate.total - Decimal(str(engine.calc_commission(1000, 23.45, 1, False)))) <= Decimal("0.01")


def test_historical_fees_and_etf_exemptions():
    """Session dates select tax terms, and overrides cannot tax an exempt fund."""
    params = snapshot("engine", "cn_a", {})
    assert calculate(params, "cn_a", _date("2020-08-20"), "sell", 10000, Decimal(10)).total == Decimal("127")
    assert calculate(params, "cn_a", _date("2023-08-28"), "sell", 10000, Decimal(10)).total == Decimal("76")
    override = snapshot("engine", "cn_a", {"stamp_tax": "0.003"})
    assert calculate(override, "cn_a", _date("2023-08-28"), "sell", 10000, Decimal(10),
                     is_etf=True).total == Decimal(25)
    hk = snapshot("legacy_v1", "hk", {})
    assert calculate(hk, "hk", _date("2022-02-15"), "buy", 100, Decimal(35)).breakdown["stamp_tax"] == 5
    assert calculate(hk, "hk", _date("2022-02-15"), "buy", 100, Decimal(35),
                     is_etf=True).breakdown["stamp_tax"] == 0
    us = snapshot("legacy_v1", "us", {})
    assert calculate(us, "us", _date("2026-01-02"), "sell", 100, Decimal(35)).total == Decimal("0.99")


def test_open_commitment_half_days_and_2027_holidays():
    """08:30 is strict, and closing cutoffs track real early closes."""
    assert execution_time("cn_a", _time("2027-01-04T00:29")).phase == "open"
    assert execution_time("cn_a", _time("2027-01-04T00:30")).phase == "close"
    assert execution_time("cn_a", _time("2027-01-04T06:57")).session.day == _date("2027-01-05")
    assert execution_time("cn_a", _time("2027-01-01T00:00")).instant == _time("2027-01-04T01:30")
    assert session("cn_a", _date("2027-02-14")) is None
    assert execution_time("us", _time("2025-11-28T17:49")).instant == _time("2025-11-28T18:00")
    assert execution_time("us", _time("2025-11-28T17:50")).instant == _time("2025-12-01T14:30")


def test_probe_needs_later_completed_evidence():
    """A missing out-of-range day stays unresolved until later evidence is usable."""
    missing = session("cn_a", _date("2028-01-03"))
    probe = {_date("2028-01-04")}
    assert probe_status("cn_a", missing, probe, _time("2028-01-04T07:29")) == "not_ready"
    assert probe_status("cn_a", missing, probe, _time("2028-01-04T07:30")) == "closed"


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_three_limit_paths_and_no_close_order_lookahead(side):
    """Better opens fill, intraday touches use the limit, and close ignores extremes."""
    inst = _instrument("AAPL.US", "us", None)
    bar = _bar("2026-09-01", ("10", "16", "5", "12"))
    better = Decimal(11 if side == "buy" else 9)
    touched = Decimal(8 if side == "buy" else 14)
    assert decide(inst, side, "open", better, bar, None).price == Decimal(10)
    assert decide(inst, side, "open", touched, bar, None).price == touched
    assert decide(inst, side, "close", touched, bar, None).reason == "limit_not_reached"
    assert decide(inst, side, "close", Decimal(12), bar, None).price == Decimal(12)


def test_historical_limit_decimal_tie_and_ipo_sessions():
    """Price checks require a prior raw close and obey date-effective board rules."""
    inst = _instrument("600001.SH", "cn_a", None)
    reference = _bar("2020-08-19", ("1.15",) * 4)
    edge = _bar("2020-08-20", ("1.27",) * 4)
    below = _bar("2020-08-20", ("1.26",) * 4)
    assert decide(inst, "buy", "open", None, edge, None).reason == "not_ready"
    assert decide(inst, "buy", "open", None, edge, reference).reason == "limit_up"
    assert decide(inst, "buy", "open", None, below, reference).price == Decimal("1.26")
    chinext = _instrument("300001.SZ", "cn_a", None)
    older = _bar("2019-08-20", ("11",) * 4)
    prior = _bar("2019-08-19", ("10",) * 4)
    assert decide(chinext, "buy", "open", None, older, prior).reason == "limit_up"
    newer = _bar("2020-08-24", ("11",) * 4)
    assert decide(chinext, "buy", "open", None, newer, prior).price == Decimal(11)
    old_ipo = Instrument("601000.SH", "cn_a", "CNY", _date("2015-02-12"), False)
    assert decide(old_ipo, "buy", "open", None, _bar("2015-02-12", ("11",) * 4), None).reason == "limit_up"
    star = Instrument("688001.SH", "cn_a", "CNY", _date("2019-07-22"), False)
    assert decide(star, "buy", "open", None, _bar("2019-07-22", ("19",) * 4), None).price == Decimal(19)
    assert decide(star, "buy", "open", None, _bar("2019-07-29", ("12",) * 4), prior).reason == "limit_up"
    etf = Instrument("588000.SH", "cn_a", "CNY", _date("2020-09-28"), True)
    ref_etf = _bar("2020-09-29", ("1.151",) * 4)
    assert decide(etf, "buy", "open", None, _bar("2020-09-30", ("1.380",) * 4), ref_etf).price == Decimal("1.380")
    assert decide(etf, "buy", "open", None, _bar("2020-09-30", ("1.381",) * 4), ref_etf).reason == "limit_up"


def test_odd_lots_and_star_minimum():
    """Odd lots can be sold and STAR accepts integer increments above 200."""
    hk = _instrument("00700.HK", "hk", None)
    star = _instrument("688001.SH", "cn_a", None)
    assert size_allowed(hk, "sell", 15, 115)
    assert size_allowed(hk, "sell", 115, 115)
    assert not size_allowed(hk, "buy", 15, 115)
    assert not size_allowed(star, "buy", 199, 0)
    assert size_allowed(star, "buy", 201, 0)


def test_manual_t_plus_one_consumed_id_and_cancel_pending():
    """Late cancellation cannot erase a committed fill, and T+1 is checked by fill day."""
    dates = {
        "2026-11-30": (10, 10, 10, 10),
        "2026-12-01": (10, 10.2, 9.9, 10.1),
        "2026-12-02": (10.1, 10.3, 10, 10.2),
    }
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"600001.SH": dates, "000300.SH": dates})
        submitted = _time("2026-12-01T00:00")
        account = ledger.create("A", "CNY", 5000, submitted, request_id="create")
        buy = submit(ledger, prices, account, symbol="600001.SH", side="buy", qty=100, client_order_id="b",
                     metadata=_instrument, as_of=submitted)
        assert buy.status == "open"
        assert cancel(ledger, account, buy.order_id, _time("2026-12-01T01:26")).status == "cancel_pending"
        assert settle(ledger, prices, account, _time("2026-12-01T06:00")).reason == "not_ready"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 0
        assert settle(ledger, prices, account, _time("2026-12-01T07:31")).status == "settled"
        again = submit(ledger, prices, account, symbol="600001.SH", side="buy", qty=100, client_order_id="b",
                       metadata=_instrument, as_of=_time("2026-12-01T07:32"))
        assert again.duplicate and again.status == "filled"
        filled = ledger.connection.execute("SELECT price,fill_instant FROM fills").fetchone()
        assert Decimal(filled["price"]) == 10
        assert datetime.fromisoformat(filled["fill_instant"]) == _time("2026-12-01T01:30")
        # Use a second account state at D's logical fill time to exercise
        # admission before the cursor reaches the close boundary.
        with ledger.transaction() as db:
            db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?",
                       (_time("2026-12-01T01:30").isoformat(timespec="microseconds"), account))
        early = submit(ledger, prices, account, symbol="600001.SH", side="sell", qty=100, client_order_id="s",
                       metadata=_instrument, as_of=_time("2026-12-01T06:00"))
        assert early.reason == "t_plus_1"
        late = submit(ledger, prices, account, symbol="600001.SH", side="sell", qty=100, client_order_id="s",
                      metadata=_instrument, as_of=_time("2026-12-01T07:40"))
        assert late.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-02T07:30")).status == "settled"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 2


def test_rejected_unavailable_metadata_leaves_id_reusable():
    """A transport failure records an event but cannot allocate an order ID."""
    def unavailable(*_):
        raise InstrumentError("data_unavailable")

    with Ledger.open(":memory:") as ledger:
        now = _time("2026-12-01T00:00")
        account = ledger.create("A", "CNY", 5000, now, request_id="create")
        prices = _prices(ledger, {})
        request = dict(symbol="600001.SH", side="buy", qty=100, client_order_id="try", as_of=now,
                       order_type="limit", limit_price="10")
        assert submit(ledger, prices, account, metadata=unavailable, **request).reason == "data_unavailable"
        assert submit(ledger, prices, account, metadata=_instrument, **request).status == "open"


@pytest.mark.parametrize("late", [False, True])
def test_reclassified_closure_uses_new_commitment(late):
    """A late cancellation is reconsidered against the replacement session cutoff."""
    series = {
        "2027-12-31": (10,) * 4,
        "2028-01-04": (10,) * 4,
    }
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"600001.SH": series, "000300.SH": series})
        submitted = _time("2028-01-03T00:00")
        account = ledger.create("A", "CNY", 5000, submitted, request_id="create")
        buy = submit(ledger, prices, account, symbol="600001.SH", side="buy", qty=100, client_order_id="b",
                     metadata=_instrument, as_of=submitted)
        assert buy.status == "open"
        cancel_at = _time("2028-01-04T00:30" if late else "2028-01-03T00:30")
        assert cancel(ledger, account, buy.order_id, cancel_at).status == "cancel_pending"
        assert settle(ledger, prices, account, _time("2028-01-04T07:30")).status == "settled"
        actual = ledger.connection.execute("SELECT status, session_date FROM orders").fetchone()
        assert actual["session_date"] == "2028-01-04"
        assert actual["status"] == ("filled" if late else "cancelled")


def test_earlier_market_blocks_then_expires_before_later_market():
    """An unreachable market blocks a later order until the sixth completed session."""
    base = {"2026-11-30": (10,) * 4}
    us = {"2026-11-30": (20,) * 4, "2026-12-01": (21,) * 4}
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"600001.SH": base, "000300.SH": {}, "AAPL.US": us, "SPY.US": us})
        submitted = _time("2026-12-01T00:00")
        account = ledger.create("A", "CNY", 5000, submitted, request_id="create")
        with ledger.transaction():
            ledger.set_cash(account, "USD", Decimal(1000))
        for symbol, qty in (("600001.SH", 100), ("AAPL.US", 1)):
            result = submit(ledger, prices, account, symbol=symbol, side="buy", qty=qty, client_order_id=symbol,
                            metadata=_instrument, as_of=submitted)
            assert result.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-01T23:00")).market == "cn_a"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 0
        assert settle(ledger, prices, account, _time("2026-12-09T23:00")).status == "settled"
        rows = ledger.connection.execute("SELECT symbol,status,reason_code FROM orders ORDER BY symbol").fetchall()
        assert list(map(tuple, rows)) == [("600001.SH", "expired", "no_data"), ("AAPL.US", "filled", None)]


def test_held_only_missing_price_revalues_using_original_snapshot():
    """Late equity data updates NAV without changing the captured cash or quantities."""
    series = {"2026-11-30": (20,) * 4, "2026-12-01": (21,) * 4, "2026-12-03": (25,) * 4}
    probes = {**series, "2026-12-02": (23,) * 4}
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"AAPL.US": series, "SPY.US": probes})
        submitted = _time("2026-12-01T00:00")
        account = ledger.create("A", "USD", 1000, submitted, request_id="create")
        buy = submit(ledger, prices, account, symbol="AAPL.US", side="buy", qty=1, client_order_id="b",
                     metadata=_instrument, as_of=submitted)
        assert buy.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-02T23:00")).status == "settled"
        query = "SELECT nav_base,provisional FROM nav WHERE date='2026-12-02'"
        assert tuple(ledger.connection.execute(query).fetchone()) == ("1000.00", 1)
        sell = submit(ledger, prices, account, symbol="AAPL.US", side="sell", qty=1, client_order_id="s",
                      metadata=_instrument, as_of=_time("2026-12-03T00:00"))
        assert sell.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-03T23:00")).status == "settled"
        series["2026-12-02"] = (23,) * 4
        assert settle(ledger, prices, account, _time("2026-12-04T00:00")).status == "settled"
        assert tuple(ledger.connection.execute(query).fetchone()) == ("1002.00", 0)
