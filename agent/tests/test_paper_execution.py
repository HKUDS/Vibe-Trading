"""Conformance between persisted and snapshot paper execution."""

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from src.paper import fees, service
from src.paper.calendar import PROBES
from src.paper.ledger import Ledger
from src.paper.matching.rules import MarketRules
from src.paper.matching.strategy_api import StrategyExecutor
from src.paper.orders import submit
from src.paper.service import PaperAction
from src.paper.settle import settle
from tests.test_paper_trade_5m_partial_fills import _DAY, _PREV, _SYM, _FakeLoader, _intraday, _outcome
from tests.test_paper_v2_m1 import _instrument, _prices, _time


@pytest.mark.parametrize("market", ["cn_a", "hk", "us"])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_snapshot_matches_equivalent_schedule(market, side):
    rules = MarketRules(market)
    for qty, price in [(100, "10.05"), (1000, "10.50"), (2000, "123.456")]:
        dated = fees.calculate(fees.snapshot("legacy_v1", market, {}), market, date(2026, 12, 4),
                               side, qty, Decimal(price))
        assert dated.total == rules.fee(side, qty, Decimal(price))


@pytest.mark.parametrize("side,qty", [("buy", 200), ("sell", 100)])
def test_same_bars_yield_identical_fills_and_balance(side, qty, tmp_path, monkeypatch):
    start = _time(_DAY + "T00:00")
    close = _time(_DAY + "T08:00")
    bars = {_SYM: _intraday(_DAY, ((10, 10.2, 9.8, 10, 100),) * 3)}
    positions = [{"symbol": _SYM, "qty": 200, "avg_cost": 9}]
    order = dict(symbol=_SYM, side=side, qty=qty)
    outcome = _outcome(orders=[dict(order, limit=10)], five=bars, cash=10000,
                       positions=tuple(positions), fee_model={})
    assert len(outcome.fills) == qty // 100
    monkeypatch.setattr(service, "lookup", _instrument)
    monkeypatch.setattr("backtest.loaders.tushare.DataLoader", lambda: _FakeLoader(bars))
    with Ledger.open(tmp_path / "paper.db") as ledger:
        account = service._apply(ledger, PaperAction(action="create", label="Parity", interval="5m",
                                 base_currency="CNY", request_id="open", cash=10000, positions=positions), start, None)
        series = {_PREV: [10] * 4, _DAY: [10, 10.2, 9.8, 10]}
        prices = _prices(ledger, {_SYM: series, PROBES["cn_a"]: series})
        aid = account["id"]
        placed = submit(ledger, prices, aid, **order, order_type="limit", limit_price=10, as_of=start,
                        client_order_id="one", metadata=_instrument)
        assert placed.order_id
        assert settle(ledger, prices, aid, close).status == "settled"
        result = service._detail(ledger, aid)
        assert Decimal(result["cash"]["CNY"]) == Decimal(str(outcome.end_state.cash))
        assert [(f["side"], f["qty"], float(f["price"]), float(f["fee"])) for f in reversed(result["fills"])] == [
            (f.side, f.qty, f.price, f.fee) for f in outcome.fills
        ]
        assert result["positions"][0]["qty"] == outcome.end_state.positions[0].qty
        assert Decimal(result["positions"][0]["avg_cost"]) == Decimal(str(outcome.end_state.positions[0].avg_cost))


@pytest.mark.parametrize("orders", [False, True])
def test_strategy_rejects_future_bars_before_calling_user_code(orders):
    class SignalEngine:
        def generate_signals(self, ctx, day):
            pytest.fail("future bars reached an order strategy")

        def generate(self, frames):
            pytest.fail("future bars reached a weight strategy")

    executor = StrategyExecutor(SignalEngine, orders=orders)
    frames = {_SYM: pd.DataFrame({"close": [10]}, index=pd.to_datetime([_DAY]))}
    with pytest.raises(ValueError, match="precede"):
        executor.execute(_DAY, frames)


@pytest.mark.parametrize("cash_first,expected", [(True, "insufficient_cash"), (False, "insufficient_position")])
def test_simultaneous_rejections_preserve_ledger_precedence(cash_first, expected):
    from src.paper.matching.execution import execute

    result = execute("sell", 100, Decimal("1"), Decimal(110), cash=Decimal(1), held=20,
                     available=0, basis=Decimal(5), cash_first=cash_first)
    assert result.rejection == expected
    assert (result.quantity, result.basis, result.cash, result.fee) == (20, 5, 1, 0)
