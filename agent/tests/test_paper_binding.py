"""End-to-end daily strategy snapshots and simulated fills."""

from datetime import date, datetime, UTC
from decimal import Decimal
import json

import pandas as pd
import pytest

from src.paper.binding import prepare
from src.paper.ledger import Ledger
from src.paper.prices import Instrument, Prices
from src.paper.settle import settle
from src.paper.strategy import load_run


SOURCE = """
class SignalEngine:
    def __init__(self, fraction=1.0):
        self.fraction = fraction

    def generate(self, data_map):
        return {code: (frame["close"] > 10).astype(float) * self.fraction for code, frame in data_map.items()}
"""
START = datetime(2026, 12, 4, 22, tzinfo=UTC)
END = datetime(2026, 12, 8, 22, tzinfo=UTC)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "runs" / "test"
    (path / "code").mkdir(parents=True)
    (path / "code/signal_engine.py").write_text(SOURCE)
    (path / "config.json").write_text(
        json.dumps(
            {
                "start_date": "2026-11-01",
                "end_date": "2026-12-04",
                "codes": ["AAPL"],
                "signal_parameters": {"fraction": 0.5},
            }
        )
    )
    return path


def _fetch(**kwargs):
    response = {"_provenance": {}}
    for code in kwargs["codes"]:
        df = pd.DataFrame(
            [
                dict(
                    date=day,
                    open=price,
                    high=max(price, close),
                    low=min(price, close),
                    close=close,
                    volume=10000,
                )
                for day, price, close in [
                    ("2026-12-04", 11, 12),
                    ("2026-12-07", 10, 8),
                    ("2026-12-08", 9, 12),
                ]
                if kwargs["start_date"] <= day <= kwargs["end_date"]
            ]
        )
        df.attrs["adjustment"] = "raw"
        response[code] = df
        response["_provenance"][code] = {"source": "yfinance"}
    return response


def _metadata(symbol, market, deadline):
    return Instrument(symbol, market, "USD", date(1990, 1, 1), False)


def test_frozen_parameters_next_open_and_restart(run, tmp_path):
    path = tmp_path / "paper.db"
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        assert opening.targets == {"AAPL.US": 0.5}
        with pytest.raises(ValueError, match="currency_mismatch"):
            ledger.create("Error", "HKD", 1000, START, request_id="bad", opening=opening)
        assert not ledger.connection.execute("SELECT * FROM accounts").fetchall()
        aid = ledger.create("Strategy", "USD", 1000, START, request_id="create", opening=opening)
        (run / "code/signal_engine.py").write_text("raise RuntimeError()")
        (run / "config.json").write_text("{}")
        first = settle(ledger, prices, aid, END)
        assert first.status == "settled"
        assert ledger.cash(aid, "USD") == Decimal("950.00")
    with Ledger.open(path) as ledger:
        settle(ledger, Prices(ledger, _fetch), aid, END)
        fills = ledger.connection.execute("SELECT session_date,qty,price FROM fills ORDER BY session_date")
        assert [tuple(row) for row in fills] == [("2026-12-07", 50, "10"), ("2026-12-08", 50, "9")]
        assert ledger.connection.execute("SELECT count(*) FROM nav").fetchone()[0] == 2


def test_outside_and_unsupported_run(run, tmp_path):
    with pytest.raises(ValueError, match="outside_run_roots"):
        load_run(tmp_path)
    config = json.loads((run / "config.json").read_text())
    for codes in [["AAPL", "AAPL.US"], ["AAPL", "600000.SH"]]:
        (run / "config.json").write_text(json.dumps({**config, "codes": codes}))
        with pytest.raises(ValueError, match="single_market"):
            load_run(run)
    (run / "config.json").write_text(json.dumps(config))
    (run / "code/signal_engine.py").write_text("import src.trading.service\n" + SOURCE)
    with pytest.raises(ValueError):
        load_run(run)


def test_intraday_binding_waits_for_completed_close(run):
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        instant = datetime(2026, 12, 7, 16, tzinfo=UTC)
        op = prepare(prices, run, instant, metadata=_metadata)
        aid = ledger.create("No stale target", "USD", 1000, instant, request_id="one", opening=op)
        db = ledger.connection
        assert not db.execute("SELECT * FROM strategy_targets").fetchall()
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        target = db.execute("SELECT * FROM strategy_targets").fetchone()
        assert target["session_date"] == "2026-12-08"
        assert json.loads(target["targets"])["weights"] == {"AAPL.US": 0}
        settle(ledger, prices, aid, END)
        assert not db.execute("SELECT * FROM fills").fetchall()


def test_gross_normalization_and_cash_fit(run):
    cfg = json.loads((run / "config.json").read_text())
    cfg.update(codes=["AAPL", "MSFT"], signal_parameters={"fraction": 0.8})
    (run / "config.json").write_text(json.dumps(cfg))
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        assert opening.targets == {"AAPL.US": 0.5, "MSFT.US": 0.5}
        assert opening.differences["whole_shares"]
        assert opening.differences["backtest_slippage"] == 0.0005
        aid = ledger.create(
            "Basket", "USD", 1000, START, request_id="basket", opening=opening, fee_schedule="legacy_v1"
        )
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        assert [r["qty"] for r in ledger.connection.execute("SELECT qty FROM positions")] == [49, 49]
        assert ledger.cash(aid, "USD") == Decimal("18.02")


def test_agent_and_mcp_share_the_simulation(tmp_path, monkeypatch):
    import asyncio
    from fastmcp import Client
    import mcp_server
    from src.tools.paper_account_tool import PaperAccountTool, PaperTradeTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    writer = PaperTradeTool()
    assert not writer.is_readonly
    aid = json.loads(
        writer.execute(
            run_dir=str(tmp_path / "runs" / "agent"),
            action="create",
            request_id="agent-test",
            label="Agent",
            base_currency="USD",
            cash=1500,
        )
    )["id"]

    assert json.loads(PaperAccountTool().execute(action="list", run_dir="irrelevant"))[0]["id"] == aid

    async def exercise():
        async with Client(mcp_server.mcp) as client:
            tools = {t.name: t for t in await client.list_tools()}
            assert tools["paper_trade"].annotations.readOnlyHint is False
            assert tools["paper_account"].annotations.readOnlyHint is True
            result = await client.call_tool("paper_account", {"action": "show", "account_id": aid})
            assert json.loads(result.content[0].text)["cash"] == {"USD": "1500.00"}
            await client.call_tool(
                "paper_trade", {"action": "hide", "params": {"account_id": aid, "hidden": True}}
            )

    asyncio.run(exercise())
    assert json.loads(PaperAccountTool().execute(action="list")) == []


def test_legacy_orders_use_previous_inventory_and_declared_spelling(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "strategies" / "old.py"
    path.parent.mkdir()
    path.write_text("""UNIVERSE = ["AAPL"]
class SignalEngine:
    def generate_signals(self,ctx,trade_date):
        symbol=ctx.symbols[0]
        if symbol!="AAPL" or ctx.trade_date!=trade_date or ctx.history(symbol).empty:
            return []
        if any(p.symbol==symbol for p in ctx.account_state.positions):
            return []
        return [{"symbol":symbol,"side":"buy","qty":3}]
""")
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, "old.py", START, metadata=_metadata)
        aid = ledger.create("old", "USD", 1000, START, request_id="old", opening=opening)
        assert settle(ledger, prices, aid, END).status == "pending_settlement"
        assert settle(ledger, prices, aid, END).status == "settled"
        rows = ledger.connection.execute("SELECT symbol,qty FROM positions").fetchall()
        assert list(map(tuple, rows)) == [("AAPL.US", 3)]
