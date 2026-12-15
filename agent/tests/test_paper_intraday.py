"""Saved five-minute accounts and external snapshot regression tests."""

import pytest

from src.paper import service
from src.paper.calendar import PROBES
from src.paper.ledger import Ledger
from src.paper.orders import cancel, submit
from src.paper.service import PaperAction, read, write
from src.paper.settle import settle
from tests.test_paper_trade_5m_partial_fills import _FakeLoader, _intraday
from tests.test_paper_v2_m1 import _instrument, _prices, _time

SYMBOL = "600519.SH"
DAY = "2026-12-04"


@pytest.fixture
def snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "lookup", _instrument)
    return dict(
        action="create",
        label="Paper",
        base_currency="CNY",
        interval="5m",
        request_id="open",
        snapshot={"cash": 10000, "positions": [{"symbol": SYMBOL, "qty": 100, "avg_cost": 9}]},
    )


def test_snapshot_creates_once_and_never_overwrites(snapshot):
    account = write(PaperAction(**snapshot))
    assert account["interval"] == "5m" and account["positions"][0]["qty"] == 100
    assert write(PaperAction(**snapshot))["id"] == account["id"]
    for changes in (
        {"interval": "1D"},
        {"account_id": account["id"]},
        {"base_currency": "USD"},
        {"cash": 5},
        {"snapshot": {"cash": 7, "positions": []}},
    ):
        with pytest.raises(ValueError):
            write(PaperAction(**{**snapshot, **changes}))
    assert len(read("list")) == 1 and read("list")[0]["interval"] == "5m"
    assert read("show", account["id"])["cash"]["CNY"] == "10000.00"


@pytest.mark.parametrize("cancel_at,expected", [(None, 2), ("01:37", 1)])
def test_saved_session_replay_and_retry(snapshot, tmp_path, monkeypatch, cancel_at, expected):
    db = tmp_path / "paper.db"
    start = _time(DAY + "T00:00")
    close = _time(DAY + "T08:00")
    with Ledger.open(db) as ledger:
        req = PaperAction(**snapshot)
        account = service._apply(
            ledger, PaperAction(**{**snapshot, "snapshot": None, **req.snapshot.model_dump()}), start, None
        )
        aid = account["id"]
        series = {"2026-12-03": [10] * 4, DAY: [10, 10.2, 9.8, 10]}
        prices = _prices(ledger, {SYMBOL: series, PROBES["cn_a"]: series})
        order = submit(
            ledger,
            prices,
            aid,
            symbol=SYMBOL,
            side="buy",
            qty=200,
            order_type="limit",
            limit_price=10,
            as_of=start,
            client_order_id="one",
            metadata=_instrument,
        )
        assert order.order_id
        if cancel_at:
            cancel(ledger, aid, order.order_id, _time(DAY + "T" + cancel_at))
        frames = {}
        monkeypatch.setattr("backtest.loaders.tushare.DataLoader", lambda: _FakeLoader(frames))
        assert settle(ledger, prices, aid, close).reason == "missing_five_minute_data"
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        blocked = service._apply(
            ledger,
            PaperAction(
                action="order", account_id=aid, symbol=SYMBOL, side="buy", qty=100, limit_price=10, request_id="blocked"
            ),
            _time("2026-12-07T01:37"),
            None,
        )
        assert blocked["reason"] == "missing_five_minute_data"
        assert len(service._detail(ledger, aid)["orders"]) == 1
        assert not service._detail(ledger, aid)["fills"]
        frames[SYMBOL] = _intraday(DAY, ((10, 10.2, 9.8, 10, 100),) * 3)
        assert settle(ledger, prices, aid, close).status == "settled"
        result = service._detail(ledger, aid)
        assert len(result["fills"]) == expected
        assert all(row["qty"] == 100 for row in result["fills"])
        assert result["positions"][0]["available_qty"] == 100
        assert result["positions"][0]["qty"] == 100 + 100 * expected
        assert len(result["nav"]) == 1
        assert result["orders"][0]["status"] == ("cancelled" if cancel_at else "filled")
    with Ledger.open(db) as ledger:
        assert settle(ledger, _prices(ledger, {}), aid, close).status == "settled"
        assert service._detail(ledger, aid)["fills"] == result["fills"]


def test_upgrade_preserves_older_fill_rows(tmp_path, monkeypatch):
    from src.paper import ledger as module

    path = tmp_path / "old.db"
    day = _time(DAY + "T00:00")
    with monkeypatch.context() as patch:
        old = module._SCHEMA.replace(
            "order_id TEXT NOT NULL REFERENCES orders(id)", "order_id TEXT NOT NULL UNIQUE REFERENCES orders(id)"
        ).replace("CREATE INDEX IF NOT EXISTS fills_by_order ON fills(order_id);", "")
        patch.setattr(module, "_SCHEMA", old)
        patch.setattr(module, "_DDL_DIGEST", "legacy")
        with Ledger.open(path) as ledger:
            aid = ledger.create("daily", "CNY", 10000, day, request_id="old")
            series = {"2026-12-03": [10] * 4, DAY: [10] * 4}
            prices = _prices(ledger, {SYMBOL: series, PROBES["cn_a"]: series})
            submit(
                ledger,
                prices,
                aid,
                symbol=SYMBOL,
                side="buy",
                qty=100,
                as_of=day,
                client_order_id="legacy",
                metadata=_instrument,
            )
            settle(ledger, prices, aid, _time(DAY + "T08:00"))
            before = service._detail(ledger, aid)
            assert len(before["fills"]) == 1
    with Ledger.open(path) as upgraded:
        assert service._detail(upgraded, aid) == before
        assert not upgraded.connection.execute("PRAGMA foreign_key_check").fetchall()


def test_manual_order_only_uses_full_bars_after_submission(snapshot, tmp_path, monkeypatch):
    with Ledger.open(tmp_path / "paper.db") as ledger:
        req = PaperAction(**snapshot)
        opening = PaperAction(**{**snapshot, "snapshot": None, **req.snapshot.model_dump()})
        aid = service._apply(ledger, opening, _time(DAY + "T00:00"), None)["id"]
        series = {"2026-12-03": [10] * 4, DAY: [10, 10.2, 9.8, 10]}
        prices = _prices(ledger, {SYMBOL: series, PROBES["cn_a"]: series})
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        order = PaperAction(
            action="order", account_id=aid, symbol=SYMBOL, side="buy", qty=100, limit_price=10, request_id="late"
        )
        assert service._apply(ledger, order, _time(DAY + "T01:37"), None)["order_id"]
        frames = {SYMBOL: _intraday(DAY, ((10, 10.2, 9.8, 10, 100),) * 3)}
        monkeypatch.setattr("backtest.loaders.tushare.DataLoader", lambda: _FakeLoader(frames))
        assert settle(ledger, prices, aid, _time(DAY + "T08:00")).status == "settled"
        (fill,) = service._detail(ledger, aid)["fills"]
        assert "01:45" in fill["fill_instant"]


def test_saved_and_snapshot_share_one_bar_across_orders(tmp_path, monkeypatch):
    from functools import partial

    from src.paper.matching import simulation
    from tests import test_paper_trade_5m_partial_fills as t

    day, symbol = t._DAY, t._SYM
    five = {symbol: _intraday(day, ((10.10, 10.20, 9.90, 10.10, 100.0),))}
    monkeypatch.setattr(
        simulation,
        "simulate",
        partial(
            simulation.simulate,
            loader=_FakeLoader(five),
            ch_client=t._FakeChClient(),
            calendar_client=t._FakeCalendarClient(frozenset({day})),
            limits_client=None,
        ),
    )
    expected = [(100, 10, 5.01)]
    for extra in ({"fill_model": "volume_share"}, {}):
        result = write(
            PaperAction(
                action="simulate",
                simulation=dict(
                    market="cn_a",
                    interval="5m",
                    from_date=day,
                    to_date=day,
                    orders=[t._buy(10.0, 200)] * 2,
                    account_state=dict(cash=100000, positions=[]),
                    **extra,
                ),
            )
        )
        assert [(f["qty"], f["price"], f["fee"]) for f in result["fills"]] == expected

    start = _time(day + "T00:00")
    with Ledger.open(tmp_path / "test.db") as ledger:
        account = service._apply(
            ledger,
            PaperAction(
                action="create",
                base_currency="CNY",
                interval="5m",
                label="audit",
                cash=100000,
                request_id="abc",
                automatic=False,
            ),
            start,
            None,
        )
        series = {t._PREV: [10] * 4, day: [10.1, 10.2, 9.9, 10.2]}
        prices = _prices(ledger, {symbol: series, PROBES["cn_a"]: series})
        for i in range(2):
            assert submit(
                ledger,
                prices,
                account["id"],
                symbol=symbol,
                side="buy",
                qty=200,
                order_type="limit",
                limit_price=10,
                as_of=start,
                client_order_id=str(i),
                metadata=_instrument,
            ).order_id
        monkeypatch.setattr("backtest.loaders.tushare.DataLoader", lambda: _FakeLoader(five))
        assert settle(ledger, prices, account["id"], _time(day + "T08:00")).status == "settled"
        fills = service._detail(ledger, account["id"])["fills"]
        assert [(f["qty"], float(f["price"]), float(f["fee"])) for f in fills] == expected


def test_saved_market_order_cannot_reopen_after_price_limit(tmp_path, monkeypatch):
    start = _time(DAY + "T00:00")
    bars = ((11, 11, 11, 11, 100), (10, 10, 10, 10, 100))
    frames = {SYMBOL: _intraday(DAY, bars)}
    monkeypatch.setattr("backtest.loaders.tushare.DataLoader", lambda: _FakeLoader(frames))
    with Ledger.open(tmp_path / "blocked.db") as ledger:
        account = service._apply(
            ledger,
            PaperAction(
                action="create",
                base_currency="CNY",
                interval="5m",
                label="audit",
                cash=100000,
                request_id="blocked",
                automatic=False,
            ),
            start,
            None,
        )
        series = {"2026-12-03": [10] * 4, DAY: [11, 11, 10, 10]}
        prices = _prices(ledger, {SYMBOL: series, PROBES["cn_a"]: series})
        assert submit(
            ledger,
            prices,
            account["id"],
            symbol=SYMBOL,
            side="buy",
            qty=100,
            as_of=start,
            client_order_id="market",
            metadata=_instrument,
        ).order_id
        assert settle(ledger, prices, account["id"], _time(DAY + "T08:00")).status == "settled"
        detail = service._detail(ledger, account["id"])
        assert not detail["fills"]
        assert detail["orders"][0]["status"] == "expired"
        assert detail["orders"][0]["reason_code"] == "limit_up"
