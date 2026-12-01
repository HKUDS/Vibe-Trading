"""Hand-calculated A-share paper ledger examples for the pt-v1.5 fee contract."""

import pytest

from src.tools.paper_trade.reconcile import reconcile_document
from tests.test_paper_trade_cancellation import _cancel, _payload, _run


@pytest.mark.parametrize(
    "schedule, fees, cash, shares",
    [
        ([], [5, 0], 0, 200),
        ([_cancel("09:40")], [5], 1000, 100),
        ([_cancel("09:35")], [], 2005, 0),
    ],
)
def test_order_minimum_and_cash_at_each_cancellation_boundary(
    schedule, fees, cash, shares
):
    payload = _payload(
        commission_basis="per_order",
        account_state={"cash": 2005, "positions": []},
        cancel_schedule=schedule,
    )
    payload["orders"][0]["qty"] = 200
    document, _ = _run(payload)
    assert [fill["fee"] for fill in document["fills"]] == fees
    assert document["end_state"]["cash"] == cash
    assert sum(p["qty"] for p in document["end_state"]["positions"]) == shares
    assert document["order_states"][0]["filled"] == shares
    assert document["schema_version"] == "pt-v1.5"
    assert document["commission_basis"] == "per_order"
    assert reconcile_document(payload["account_state"], document)["reconciled"]
