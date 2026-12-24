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
from src.paper.matching.limits_cn_a import heuristic_limit_prices
from src.paper.orders import cancel, submit
from src.paper.prices import Bar, Instrument, InstrumentError, Prices
from src.paper.settle import settle


def _date(text):
    return date.fromisoformat(text)


def _time(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _instrument(symbol, market, _deadline):
    return Instrument(
        symbol,
        market,
        {"cn_a": "CNY", "hk": "HKD", "us": "USD"}[market],
        _date("2010-01-04"),
        symbol in {"510300.SH", "02800.HK", "SPY.US"},
    )


def _bar(day, values, source="tencent"):
    return Bar(_date(day), *map(Decimal, (*values, "5000")), source)


def _prices(ledger, series):
    def fetch(**kwargs):
        output = {"_provenance": {}}
        assert kwargs["adjustment"] == "raw" and kwargs["as_frames"] and kwargs["include_provenance"]
        for symbol in kwargs["codes"]:
            rows = [
                dict(date=day, open=o, high=h, low=low, close=c, volume=1000)
                for day, (o, h, low, c) in series.get(symbol, {}).items()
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
    rate = calculate(
        snapshot("engine", market, {}), market, _date("2026-08-12"), "sell", 1000, Decimal("23.45")
    )
    assert abs(rate.total - Decimal(str(engine.calc_commission(1000, 23.45, 1, False)))) <= Decimal("0.01")


def test_historical_fees_and_etf_exemptions():
    """Session dates select tax terms, and overrides cannot tax an exempt fund."""
    params = snapshot("engine", "cn_a", {})
    assert calculate(params, "cn_a", _date("2020-08-20"), "sell", 10000, Decimal(10)).total == Decimal("127")
    assert calculate(params, "cn_a", _date("2023-08-28"), "sell", 10000, Decimal(10)).total == Decimal("76")
    override = snapshot("engine", "cn_a", {"stamp_tax": "0.003"})
    assert calculate(
        override, "cn_a", _date("2023-08-28"), "sell", 10000, Decimal(10), is_etf=True
    ).total == Decimal(25)
    hk = snapshot("legacy_v1", "hk", {})
    assert calculate(hk, "hk", _date("2022-02-15"), "buy", 100, Decimal(35)).breakdown["stamp_tax"] == 5
    assert (
        calculate(hk, "hk", _date("2022-02-15"), "buy", 100, Decimal(35), is_etf=True).breakdown["stamp_tax"]
        == 0
    )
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


@pytest.mark.parametrize("symbol", ["301269.SZ", "302132.SZ"])
def test_chinext_saved_account(symbol: str) -> None:
    inst = _instrument(symbol, "cn_a", None)
    prior = _bar("2020-08-20", ("10",) * 4)
    before = _bar("2020-08-21", ("11.5",) * 4)
    after = _bar("2020-08-24", ("11.5",) * 4)
    assert decide(inst, "buy", "open", None, before, prior).reason == "limit_up"
    assert decide(inst, "buy", "open", None, after, prior).price == Decimal("11.5")


@pytest.mark.parametrize(
    "symbol,day,is_etf,upper",
    [
        ("600519.SH", "2026-07-03", False, 11),
        ("302132.SZ", "2020-08-21", False, 11),
        ("302132.SZ", "2020-08-24", False, 12),
        ("688001.SH", "2020-08-21", False, 12),
        ("510300.SH", "2020-08-24", True, 11),
        ("588000.SH", "2020-08-20", True, 11),
        ("588000.SH", "2020-08-21", True, 12),
        ("589000.SH", "2026-12-24", True, 12),
        ("159781.SZ", "2020-08-21", True, 11),
        ("159781.SZ", "2026-12-24", True, 12),
        ("159915.SZ", "2020-08-21", True, 11),
        ("159915.SZ", "2020-08-24", True, 12),
    ],
)
def test_ordinary_limits_across_execution_paths(symbol: str, day: str, is_etf: bool, upper: int) -> None:
    inst = Instrument(symbol, "cn_a", "CNY", None, is_etf)
    engine = ChinaAEngine({"slippage": 0})
    assert heuristic_limit_prices(symbol, 10, False, day) == (upper, 20 - upper)
    for price, allowed in [(upper - 0.01, True), (upper, False)]:
        bar = pd.Series({"trade_date": day, "open": price, "close": price, "pre_close": 10})
        assert engine.can_execute(symbol, 1, bar) == allowed
        result = decide(inst, "buy", "open", None, _bar(day, (str(price),) * 4), None, reference_close=Decimal(10))
        assert result.reason == (None if allowed else "limit_up")
        assert result.price == (Decimal(str(price)) if allowed else None)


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
    assert decide(etf, "buy", "open", None, _bar("2020-09-30", ("1.380",) * 4), ref_etf).price == Decimal(
        "1.380"
    )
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
        buy = submit(
            ledger,
            prices,
            account,
            symbol="600001.SH",
            side="buy",
            qty=100,
            client_order_id="b",
            metadata=_instrument,
            as_of=submitted,
        )
        assert buy.status == "open"
        assert cancel(ledger, account, buy.order_id, _time("2026-12-01T01:26")).status == "cancel_pending"
        assert settle(ledger, prices, account, _time("2026-12-01T06:00")).reason == "not_ready"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 0
        assert settle(ledger, prices, account, _time("2026-12-01T07:31")).status == "settled"
        again = submit(
            ledger,
            prices,
            account,
            symbol="600001.SH",
            side="buy",
            qty=100,
            client_order_id="b",
            metadata=_instrument,
            as_of=_time("2026-12-01T07:32"),
        )
        assert again.duplicate and again.status == "filled"
        filled = ledger.connection.execute("SELECT price,fill_instant FROM fills").fetchone()
        assert Decimal(filled["price"]) == 10
        assert datetime.fromisoformat(filled["fill_instant"]) == _time("2026-12-01T01:30")
        # Use a second account state at D's logical fill time to exercise
        # admission before the cursor reaches the close boundary.
        with ledger.transaction() as db:
            db.execute(
                "UPDATE accounts SET cursor_utc=? WHERE id=?",
                (_time("2026-12-01T01:30").isoformat(timespec="microseconds"), account),
            )
        early = submit(
            ledger,
            prices,
            account,
            symbol="600001.SH",
            side="sell",
            qty=100,
            client_order_id="s",
            metadata=_instrument,
            as_of=_time("2026-12-01T06:00"),
        )
        assert early.reason == "t_plus_1"
        late = submit(
            ledger,
            prices,
            account,
            symbol="600001.SH",
            side="sell",
            qty=100,
            client_order_id="s",
            metadata=_instrument,
            as_of=_time("2026-12-01T07:40"),
        )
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
        request = dict(
            symbol="600001.SH",
            side="buy",
            qty=100,
            client_order_id="try",
            as_of=now,
            order_type="limit",
            limit_price="10",
        )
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
        buy = submit(
            ledger,
            prices,
            account,
            symbol="600001.SH",
            side="buy",
            qty=100,
            client_order_id="b",
            metadata=_instrument,
            as_of=submitted,
        )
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
            ledger.connection.execute(
                "INSERT INTO fx_rates VALUES('CNY','2026-11-29','7'),('CNY','2026-12-04','7')"
            )
        for symbol, qty in (("600001.SH", 100), ("AAPL.US", 1)):
            result = submit(
                ledger,
                prices,
                account,
                symbol=symbol,
                side="buy",
                qty=qty,
                client_order_id=symbol,
                metadata=_instrument,
                as_of=submitted,
            )
            assert result.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-01T23:00")).market == "cn_a"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 0
        assert settle(ledger, prices, account, _time("2026-12-09T23:00")).status == "settled"
        rows = ledger.connection.execute(
            "SELECT symbol,status,reason_code FROM orders ORDER BY symbol"
        ).fetchall()
        assert list(map(tuple, rows)) == [("600001.SH", "expired", "no_data"), ("AAPL.US", "filled", None)]


def test_held_only_missing_price_revalues_using_original_snapshot():
    """Late equity data updates NAV without changing the captured cash or quantities."""
    series = {"2026-11-30": (20,) * 4, "2026-12-01": (21,) * 4, "2026-12-03": (25,) * 4}
    probes = {**series, "2026-12-02": (23,) * 4}
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"AAPL.US": series, "SPY.US": probes})
        submitted = _time("2026-12-01T00:00")
        account = ledger.create("A", "USD", 1000, submitted, request_id="create")
        buy = submit(
            ledger,
            prices,
            account,
            symbol="AAPL.US",
            side="buy",
            qty=1,
            client_order_id="b",
            metadata=_instrument,
            as_of=submitted,
        )
        assert buy.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-02T23:00")).status == "settled"
        query = "SELECT nav_base,provisional FROM nav WHERE date='2026-12-02'"
        assert tuple(ledger.connection.execute(query).fetchone()) == ("1000.00", 1)
        sell = submit(
            ledger,
            prices,
            account,
            symbol="AAPL.US",
            side="sell",
            qty=1,
            client_order_id="s",
            metadata=_instrument,
            as_of=_time("2026-12-03T00:00"),
        )
        assert sell.status == "open"
        assert settle(ledger, prices, account, _time("2026-12-03T23:00")).status == "settled"
        series["2026-12-02"] = (23,) * 4
        assert settle(ledger, prices, account, _time("2026-12-04T00:00")).status == "settled"
        assert tuple(ledger.connection.execute(query).fetchone()) == ("1002.00", 0)


def test_fx_reserves_until_next_eligible_bar_and_freezes_cash_mark():
    from src.paper import fx
    from src.paper.service import PaperAction
    from src.paper.settle import _capture_nav, _write_nav

    with Ledger.open(":memory:") as ledger:
        start = _time("2026-01-05T10:00:00")
        aid = ledger.create("FX", "USD", 1000, start, request_id="create")
        account = ledger.account(aid)
        req = PaperAction(
            action="fx", account_id=aid, from_ccy="USD", to_ccy="HKD", cash=500, request_id="fx1"
        )
        one = fx.submit(ledger, account, req, start)
        assert fx.submit(ledger, account, req, start) == one
        assert fx.spendable(ledger, aid, "USD") == 500
        with pytest.raises(ValueError, match="insufficient_cash"):
            fx.submit(
                ledger, account, req.model_copy(update={"cash": Decimal(501), "request_id": "fx2"}), start
            )
        with ledger.transaction() as db:
            db.executemany(
                "INSERT INTO fx_rates VALUES('HKD',?,?)",
                [("2026-01-04", "7.7"), ("2026-01-05", "7.8"), ("2026-01-06", "7.9")],
            )
            assert not fx.apply_due(ledger, aid, _time("2026-01-06T23:59:00"))
            mark = _time("2026-01-07T12:00:00")
            assert fx.apply_due(ledger, aid, mark)
            assert not fx.apply_due(ledger, aid, mark)
            assert ledger.cash(aid, "HKD") == 3900
            assert _capture_nav(ledger, account, mark.date(), mark)
            _write_nav(ledger, account, {}, _time("2026-01-08T00:00:00"))
            row = db.execute("SELECT * FROM nav").fetchone()
            assert Decimal(row["nav_base"]) == 1000 and "2026-01-05" in row["fx"]


def test_split_dividend_and_fractional_cash_only_once_at_close():
    from src.paper import corporate
    from src.paper.settle import _process
    from src.paper.calendar import MARKETS, PROBES

    day = _date("2026-01-05")
    current = session("us", day)
    with Ledger.open(":memory:") as ledger:
        aid = ledger.create("stock", "USD", 100, _time("2026-01-03T10:00:00"), request_id="c")
        account = ledger.account(aid)
        with ledger.transaction() as db:
            db.execute("INSERT INTO symbols VALUES('AAPL.US','us','USD',NULL,0)")
            db.execute(
                """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                          VALUES(?,'AAPL.US','us','USD',5,'20',5)""",
                (aid,),
            )
            db.execute("INSERT INTO corporate_events VALUES('AAPL.US',?,'0.5','1','fixture','')", (str(day),))
            db.execute("INSERT INTO dividend_dates VALUES('AAPL.US',?,?)", (str(day), str(day)))
            series = {day: _bar(str(day), ("38", "42", "37", "40"))}
            data = {"AAPL.US": series, PROBES["us"]: series}
            when = _time("2026-01-05T23:00:00")
            timeline = [
                (current.opens, MARKETS.index("us"), "open", current),
                (current.closes, MARKETS.index("us"), "close", current),
            ]
            assert (
                _process(ledger, account, ["us"], timeline, data, current.opens, when, False, None, {}).status
                == "settled"
            )
            assert not corporate.apply(ledger, account, current, "us", data)
            assert ledger.cash(aid, "USD") == 125
            assert db.execute("SELECT qty FROM positions").fetchone()[0] == 2
            assert Decimal(db.execute("SELECT nav_base FROM nav").fetchone()[0]) == 205
            from collections import defaultdict
            from src.personal.comparison import _corporate_cash, _inventory_close

            splits = defaultdict(dict)
            assert _corporate_cash(db, aid, "us", "2026-01-02", str(day), splits=splits) == (5, 20)
            units = {"AAPL.US": 5}
            marks = db.execute("SELECT marks FROM nav_holdings WHERE account_id=?", (aid,)).fetchone()[0]
            _inventory_close(units, "us", splits[str(day)], {}, [], marks, Decimal(80))
            assert units == {"AAPL.US": 2}
            assert _corporate_cash(db, aid, "us", str(day), "2026-01-06") == (0, 0)
            assert _corporate_cash(db, aid, "us", "2026-01-01", "2026-01-02") == (0, 0)


def test_native_history_reverses_subsequent_splits(monkeypatch):
    from src.paper.corporate import yahoo_history
    from backtest.loaders import yahoo_client

    def chart(symbol, *, meta_out, **kwargs):
        first = _time("2026-01-05T14:30:00").timestamp()
        second = _time("2026-01-06T14:30:00").timestamp()
        meta_out.update(
            symbol="AAPL",
            events={
                "splits": {"s": {"numerator": 4, "denominator": 1, "date": second}},
                "dividends": {"c": {"date": first, "amount": 0.25}},
            },
        )
        return [dict(trade_date=first, open=10, close=11, low=9, high=12, volume=1000)], "USD"

    monkeypatch.setattr(yahoo_client, "get_chart", chart)
    day = _date("2026-01-05")
    bars, events = yahoo_history("AAPL.US", "us", day, day, _time("2026-01-07T12:00:00"))
    assert bars[day].close == 44 and bars[day].volume == 250 and events[day] == (1, 1)


def test_partial_hk_chart_recovers_missing_session_without_replacing_valid_quotes(tmp_path, monkeypatch):
    """An interior gap on the benchmark cannot silently shorten a test."""
    symbol = "02800.HK"
    dates = [_date(d) for d in ("2025-10-23", "2025-10-24", "2025-10-27")]
    native = {d: _bar(str(d), ("26", "27", "26", "27"), "yahoo_native") for d in dates[::2]}
    monkeypatch.setattr("src.paper.corporate.yahoo_history", lambda *args: (native, {}))
    with Ledger.open(tmp_path / "paper.db") as ledger:
        fallback = _prices(ledger, {symbol: {str(d): ("26", "27", "26", "26.8") for d in dates}})
        monkeypatch.setattr("src.paper.prices.fetch_market_data", fallback.fetch)
        bars = fallback.read(
            {symbol: "hk"}, dates[0], dates[-1], _time("2025-11-01T00:00"), required={symbol: set(dates)}
        )[symbol]
        assert [bars[d].source for d in dates] == ["yahoo_native", "tencent", "yahoo_native"]


def test_portfolio_uses_cash_at_capture_not_current_balances(tmp_path, monkeypatch):
    import json
    from src.paper import fx
    from src.paper.service import PaperAction
    from src.paper.settle import _capture_nav, _write_nav
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    (tmp_path / "paper").mkdir()
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        mark = _time("2026-01-07T12:00:00")
        aid = ledger.create("Private", "HKD", 780, mark, request_id="cash")
        account = ledger.account(aid)
        with ledger.transaction() as db:
            ledger.set_cash(aid, "USD", Decimal(100))
            db.execute("INSERT INTO fx_rates VALUES('HKD','2026-01-05','7.8')")
        fx.submit(ledger, account, PaperAction(action="fx", account_id=aid, from_ccy="USD",
                  to_ccy="HKD", cash=20, request_id="reserve"), mark)
        with ledger.transaction() as db:
            assert _capture_nav(ledger, account, mark.date(), mark)
            ledger.set_cash(aid, "USD", Decimal(250))
            db.execute("UPDATE fx_rates SET rate='8'")
            assert not _capture_nav(ledger, account, mark.date(), mark)
            _write_nav(ledger, account, {}, _time("2026-01-08T00:00:00"))
        row, = account_overview(None, anonymize=True)["accounts"]
        assert row["label"] == "account_1" and row["cash"] == 1560
        assert row["history"][0]["cash_by_currency"] == {"USD": 100, "HKD": 780}
        assert row["cash_breakdown"] == {
            "basis": "ledger", "rate_date": "2026-01-05", "legs": [
                dict(currency="HKD", amount=780, value=780, rate=1, reserved_fx=0),
                dict(currency="USD", amount=100, value=780, rate=7.8, reserved_fx=20),
            ],
        }
        frozen = json.loads(db.execute("SELECT fx FROM nav").fetchone()[0])
        assert frozen["cash"]["USD"] == "100.00"
        from src.paper.service import read

        for changes in (
            {"cash": {**frozen["cash"], "USD": "101"}},
            {"cash": {"HKD": "780.001", "USD": "100"}},
            {"cash": {}},
            {"reserved_fx": {"USD": "101"}},
            {"reserved_fx": {"USD": "-1"}},
            {"reserved_fx": {"USD": "0.001"}},
            {"reserved_fx": {"CNY": "1"}},
            {"rates": {**frozen["rates"], "USD": "NaN"}},
            {"day": "2026-01-06"},
            {"day": "2025-12-25"},
            {"day": None},
        ):
            changed = {**frozen, **changes}
            with ledger.transaction():
                db.execute("UPDATE nav SET fx=?", (json.dumps(changed),))
            broken, = account_overview(None)["accounts"]
            assert broken["cash_breakdown"] is None
            assert broken["status"] == "error" and broken["nav"] is broken["cash"] is None
            assert broken["history"] == [{"at": "2026-01-07", "nav": None, "invalid": True}]
            assert read("show", aid)["report"]["gap"] == {"date": "2026-01-07", "reason": "invalid"}
        for legacy in ("{}", "bad json", "null"):
            with ledger.transaction():
                db.execute("UPDATE nav SET fx=?", (legacy,))
            row, = account_overview(None)["accounts"]
            assert row["cash_breakdown"] is None and row["cash"] == 1560
            assert "cash_by_currency" not in row["history"][0]


def test_shadow_report_waits_for_transfer_day_close(tmp_path, monkeypatch):
    import json

    from src.paper.service import read
    from src.paper.settle import _write_nav
    from src.tools.paper_account_tool import PaperAccountTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("Transfers", "USD", 100, datetime(2026, 12, 1, tzinfo=UTC), request_id="flow")
        with ledger.transaction() as db:
            for day, cash in [(7, "100"), (9, "200")]:
                db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                              VALUES(?,?,?,?,'0','{}',0,0)""", (aid, f"2026-12-{day:02}", cash, cash))
            db.execute("INSERT INTO nav_pending VALUES(?,'2026-12-08','2026-12-09','200','[]')", (aid,))
            db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08','100',1)", (aid,))
        detail = read("show", aid)
        assert detail["report"]["total_return"] is None
        assert detail["report"]["max_drawdown"] is None
        assert detail["report"]["gap"] == {"date": "2026-12-08", "reason": "pending"}
        assert detail["nav"][1]["nav_base"] is None
        assert json.loads(PaperAccountTool().execute(action="show", account_id=aid))["report"] == detail["report"]
        with ledger.transaction():
            assert _write_nav(ledger, ledger.account(aid), {}, datetime(2026, 12, 10, tzinfo=UTC))
        confirmed = read("show", aid)["report"]
        recovered, = read("history", aid, offset=1, limit=1)
        assert recovered["date"] == "2026-12-08" and Decimal(recovered["nav_base"]) == 200
        assert "gap" not in recovered
        assert confirmed == {"return_periods": 2, "total_return": 0, "max_drawdown": 0}
        with ledger.transaction() as db:
            db.execute("UPDATE nav SET cash_base='199.99' WHERE account_id=? AND date='2026-12-08'", (aid,))
        broken = read("show", aid)
        assert broken["report"]["gap"] == {"date": "2026-12-08", "reason": "invalid"}
        assert broken["report"]["total_return"] is None
        assert broken["nav"][1]["nav_base"] is None


@pytest.mark.parametrize("pay_date", ["2026-01-07", None])
def test_dividend_accrual_is_not_cash_and_survives_sale_and_restart(tmp_path, pay_date):
    from src.paper.calendar import MARKETS, PROBES
    from src.paper.corporate import receivables
    from src.paper.ledger import closing_balance
    from src.paper.settle import _process

    path = tmp_path / "entitlement.db"
    ex = _date("2026-01-05")
    current = session("us", ex)
    start = _time("2026-01-03T10:00:00")
    with Ledger.open(path) as ledger:
        aid = ledger.create("stock", "USD", 100, start, request_id="c")
        with ledger.transaction() as db:
            db.execute("INSERT INTO symbols VALUES('AAPL.US','us','USD',NULL,0)")
            db.execute("""INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                          VALUES(?,'AAPL.US','us','USD',5,'20',5)""", (aid,))
            db.execute("INSERT INTO corporate_events VALUES('AAPL.US',?,'1','1','fixture','')", (str(ex),))
            if pay_date:
                db.execute("INSERT INTO dividend_dates VALUES('AAPL.US',?,?)", (str(ex), pay_date))
            series = {ex: _bar(str(ex), ("19", "20", "18", "19"))}
            data = {"AAPL.US": series, PROBES["us"]: series}
            timeline = [(time, MARKETS.index("us"), phase, current)
                        for time, phase in ((current.opens, "open"), (current.closes, "close"))]
            _process(ledger, ledger.account(aid), ["us"], timeline, data, start,
                     _time("2026-01-05T23:00:00"), False, None, {})
            assert ledger.cash(aid, "USD") == 100
            assert receivables(db, aid) == {"USD": 5}
            assert closing_balance(db.execute("SELECT * FROM nav").fetchone()) == (200, 100, 95)
            db.execute("DELETE FROM positions WHERE account_id=?", (aid,))
    with Ledger.open(path) as ledger:
        from src.paper import corporate
        with ledger.transaction() as db:
            for d in ("2026-01-06", "2026-01-07", "2026-01-07"):
                corporate.apply(ledger, ledger.account(aid), session("us", _date(d)), "us", {})
                assert ledger.cash(aid, "USD") == (105 if pay_date and d >= pay_date else 100)
            assert db.execute("SELECT count(*) FROM events WHERE code='dividend_paid'").fetchone()[0] == int(bool(pay_date))


@pytest.mark.parametrize("high,touched", [(12, True), (11, False)])
def test_daily_touch_cannot_fund_an_earlier_open(high, touched):
    """Only the later sell may change when the high changes."""
    days = {
        "2024-04-02": (10, 10, 10, 10),
        "2024-04-03": (10, 10, 10, 10),
        "2024-04-04": (10, high, 10, 10),
    }
    other = {**days, "2024-04-04": (15, 15, 15, 15)}
    with Ledger.open(":memory:") as ledger:
        prices = _prices(ledger, {"GOOG.US": days, "NVDA.US": other, "SPY.US": days})
        aid = ledger.create("Limit", "USD", 21, _time("2024-04-03T10:00"), request_id="test")

        def order(symbol, day, side, **kwargs):
            result = submit(ledger, prices, aid, symbol=symbol, qty=1, side=side,
                            client_order_id=symbol + side, as_of=_time(day + "T11:00"),
                            metadata=_instrument, **kwargs)
            assert result.status == "open"

        order("GOOG.US", "2024-04-03", "buy")
        assert settle(ledger, prices, aid, _time("2024-04-03T23:00")).status == "settled"
        order("GOOG.US", "2024-04-04", "sell", order_type="limit", limit_price="12")
        order("NVDA.US", "2024-04-04", "buy")
        assert settle(ledger, prices, aid, _time("2024-04-04T23:00")).status == "settled"
        fills = ledger.connection.execute(
            "SELECT symbol,fill_instant,price FROM fills f JOIN orders o ON f.order_id=o.id "
            "WHERE f.session_date='2024-04-04'"
        ).fetchall()
        assert len(fills) == int(touched)
        if touched:
            symbol, stamp, price = fills[0]
            assert symbol == "GOOG.US" and Decimal(price) == 12
            assert datetime.fromisoformat(stamp) == session("us", _date("2024-04-04")).closes


def test_zero_volume_blocks_both_sides_and_effective_actions_require_evidence():
    from dataclasses import replace
    from src.paper.corporate import require_actions

    inst = _instrument("NVDA.US", "us", None)
    bar = _bar("2024-06-10", ("120",) * 4)
    for side in ("buy", "sell"):
        assert decide(inst, side, "open", None, bar, None).price == 120
        assert decide(inst, side, "open", None, replace(bar, volume=Decimal(0)), None).reason == "suspended"
    cfg = {"corporate_actions": [dict(symbol=inst.symbol, day="2024-06-10", ratio="10", cash="0", delist=False)]}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        require_actions(db, cfg, _date("2024-06-07"))
        with pytest.raises(ValueError, match="corporate_action_mismatch"):
            require_actions(db, cfg, bar.day)
        db.execute("INSERT INTO corporate_events VALUES('NVDA.US','2024-06-10','2','0','test','2024-06-10')")
        with pytest.raises(ValueError, match="corporate_action_mismatch"):
            require_actions(db, cfg, bar.day)
        db.execute("UPDATE corporate_events SET ratio='10.0'")
        require_actions(db, cfg, bar.day)


def test_foreign_holding_must_reconcile_to_frozen_rate_and_invested_amount():
    import json
    from src.paper.service import _closing_series
    from src.paper.settle import _capture_nav, _write_nav

    with Ledger.open(":memory:") as ledger:
        aid = ledger.create("Foreign", "USD", 100, _time("2026-01-05T10:00:00"), request_id="create")
        account = ledger.account(aid)
        instant = _time("2026-01-07T08:00:00")
        with ledger.transaction() as db:
            db.execute("INSERT INTO symbols VALUES('00700.HK','hk','HKD',NULL,0)")
            db.execute("""INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                          VALUES(?,'00700.HK','hk','HKD',2,'39',2)""", (aid,))
            db.execute("INSERT INTO fx_rates VALUES('HKD','2026-01-05','7.8')")
            assert _capture_nav(ledger, account, instant.date(), instant)
            bar = _bar("2026-01-07", (39, 39, 39, 39))
            _write_nav(ledger, account, {"00700.HK": {instant.date(): bar}}, _time("2026-01-08T12:00:00"))

            def close():
                row, = _closing_series(db, aid, {}, "USD")
                assert "closing_marks" not in row
                return row

            original = close()
            assert Decimal(original["nav_base"]) == 110
            lot, = json.loads(db.execute("SELECT marks FROM nav_holdings").fetchone()[0])
            for patch in ({"close": "40"}, {"currency": "USD"}, {"qty": -2, "close": "-39"},
                          {"close": "50", "conversion": "0.1"}, {"value": "11"}):
                db.execute("UPDATE nav_holdings SET marks=?", (json.dumps([{**lot, **patch}]),))
                assert close()["gap"] == "invalid" and close()["nav_base"] is None
            db.execute("UPDATE nav_holdings SET marks='[]'")
            assert close()["gap"] == "invalid"
            db.execute("DROP TABLE nav_holdings")
            assert close() == original
