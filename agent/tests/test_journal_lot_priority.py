"""One unchanged sell may consume a preferred lot then remaining FIFO lots."""

from copy import deepcopy

import pytest

from src.portfolio.service import PortfolioService


def request():
    # Shape and closes from the real 12/17–24 natural acceptance attempt.
    trades = [("17", "buy", 10, 328.73, "L1"), ("18", "buy", 10, 337.76, "L2"),
              ("21", "sell", 5, 342.01, "S1"), ("22", "sell", 8, 341.54, "S2"),
              ("23", "sell", 7, 342.43, "S3")]
    return dict(journal=dict(symbol="AAPL.US", currency="USD", source="Explicit unit test; not broker receipts",
                            start="2026-12-17", end="2026-12-24",
                            fills=[dict(at=f"2026-12-{day}T21:00Z", side=side, quantity=qty,
                                        price=price, fee=.99, lot_id=lot) for day, side, qty, price, lot in trades]))


def test_priority_spans_two_lots_without_splitting_or_retiming_a_sell():
    data = request()
    before = deepcopy(data)
    fifo = PortfolioService().review(data)["journal"]
    data["journal"]["lot_priority"] = ["L2"]
    priority = PortfolioService().review(data)["journal"]
    assert [(r["lot"], r["close_id"], r["quantity"]) for r in priority["rows"]] == [
        ("L2", "S1", 5), ("L2", "S2", 5), ("L1", "S2", 3), ("L1", "S3", 7)]
    assert [r["entry_adjusted"] for r in fifo["rows"]] != [r["entry_adjusted"] for r in priority["rows"]]
    for result in (fifo, priority):
        assert result["fills"] == 5 and result["open_lots"] == []
        assert sum(r["quantity"] for r in result["rows"]) == 20
        cost = result["cost_reconciliation"]
        assert cost["supplied_fees"] == pytest.approx(4.95)
        assert cost["closed_fees"] == pytest.approx(4.95) and cost["open_fees"] == 0
        assert cost["fee_residual"] == pytest.approx(0, abs=1e-12)
        assert cost["net_unrounded"] == pytest.approx(169.53)
        assert cost["reported_net"] - cost["net_unrounded"] == pytest.approx(cost["rounding"])
    assert priority["method"] == "priority+FIFO" and priority["lot_priority"] == ["L2"]
    assert data["journal"]["fills"] == before["journal"]["fills"]


def test_strict_one_lot_selection_still_refuses_insufficient_quantity():
    data = request()
    data["journal"]["lots"] = {"S1": "L2", "S2": "L2"}
    with pytest.raises(ValueError, match="specified_lot_unavailable"):
        PortfolioService().review(data)


@pytest.mark.parametrize("priority", [["L2", "L2"], ["missing"], ["S1"]])
def test_priority_rejects_duplicate_missing_and_sell_ids(priority):
    data = request()
    data["journal"]["lot_priority"] = priority
    with pytest.raises(ValueError, match="invalid_lot_priority"):
        PortfolioService().review(data)


def test_later_window_keeps_previously_consumed_pairings_and_open_fees():
    data = request()
    data["journal"].update(lot_priority=["L2"], end="2026-12-22")
    first = PortfolioService().review(data)["journal"]
    data["journal"]["start"] = "2026-12-22"
    later = PortfolioService().review(data)["journal"]
    assert later["prior"] == [dict(lot="L2", close_id="S1", quantity=5)]
    assert later["rows"] == [r for r in first["rows"] if r["close_id"] == "S2"]
    assert len(later["open_lots"]) == 1
    assert later["open_lots"][0]["lot"] == "L1" and later["open_lots"][0]["quantity"] == 7
    assert later["open_lots"][0]["fee"] == pytest.approx(.693)
    cost = later["cost_reconciliation"]
    assert cost["closed_fees"] + cost["open_fees"] == pytest.approx(cost["supplied_fees"])
