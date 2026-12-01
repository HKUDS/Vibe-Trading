"""Hand-calculated A-share paper ledger examples for the pt-v1.5 fee contract."""

import copy
from pathlib import Path

import pytest

from src.tools.paper_trade import schema, wire
from src.tools.paper_trade.reconcile import reconcile_document
from tests.test_paper_trade_5m_partial_fills import _DAY, _SYM, _intraday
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


def test_sell_commission_crosses_the_floor_and_keeps_tax_and_transfer_per_fill():
    payload = _payload(
        commission_basis="per_order",
        account_state={
            "cash": 0,
            "positions": [{"symbol": _SYM, "qty": 300, "avg_cost": 10}],
        },
    )
    payload["orders"][0]["side"] = "sell"
    payload["fee_model"].update(commission_rate=0.0025025, transfer_fee=0.00001)
    five = _intraday(_DAY, ((10, 10.2, 9.8, 10, 1000),) * 3)
    document, _ = _run(payload, five=five)
    # At 1k, 2k, 3k notional the rounded cumulative commissions are 5, 5.01,
    # 7.51. Each sale also pays 0.50 stamp tax and 0.01 transfer fee.
    assert [f["fee"] for f in document["fills"]] == [5.51, 0.52, 3.01]
    assert document["end_state"] == {"cash": 2990.96, "positions": []}
    assert reconcile_document(payload["account_state"], document)["reconciled"]
    document["fills"][1]["fee"] = 5.51
    audit = reconcile_document(payload["account_state"], document)
    assert any(
        i["code"] == "fee_mismatch" and i["expected"] == 0.52 for i in audit["issues"]
    )


def test_two_interleaved_orders_on_one_symbol_have_separate_minimums_and_ids():
    payload = _payload(commission_basis="per_order")
    order = payload["orders"][0]
    del order["order_id"]
    order["qty"] = 200
    payload["orders"].append(dict(order))
    document, _ = _run(payload)
    assert [(f["order_id"], f["fee"]) for f in document["fills"]] == [
        ("pt-0", 5),
        ("pt-1", 5),
        ("pt-0", 0),
        ("pt-1", 0),
    ]
    assert document["end_state"]["cash"] == 95990
    assert reconcile_document(payload["account_state"], document)["reconciled"]
    document["fills"][2]["order_id"] = "pt-1"
    audit = reconcile_document(payload["account_state"], document)
    assert any(i["code"] == "order_fill_qty_mismatch" for i in audit["issues"])


@pytest.mark.parametrize("caller_id", [True, False])
def test_old_bytes_and_new_contract_fingerprints(caller_id):
    payload = _payload()
    if not caller_id:
        del payload["orders"][0]["order_id"]
    old, _ = _run(payload)
    assert old["schema_version"] == ("pt-v1.4" if caller_id else "pt-v1.3")
    for default in (None, "per_fill"):
        explicit, _ = _run({**payload, "commission_basis": default})
        assert wire.dumps_payload(explicit) == wire.dumps_payload(old)
    payload["commission_basis"] = "per_order"
    selected, _ = _run(payload)
    again, _ = _run(copy.deepcopy(payload))
    assert wire.dumps_payload(again) == wire.dumps_payload(selected)
    assert selected["engine_fingerprint"] != old["engine_fingerprint"]
    assert selected["received_state_hash"] != old["received_state_hash"]
    assert selected["received_state_hash"] == wire.received_state_hash_from_payload(
        payload
    )
    contract = schema.load_contract_schema(version="pt-v1.5")
    assert schema.validate_payload(selected, contract) == []
    del selected["commission_basis"]
    assert schema.validate_payload(selected, contract)
    with pytest.raises(ValueError, match="commission_basis"):
        reconcile_document(payload["account_state"], selected)


def test_order_commission_contract_ships_the_published_copy():
    root = Path(__file__).resolve().parents[2]
    name = "paper_trade_step-v1.5.json"
    assert (root / "schema/tool_contracts" / name).read_bytes() == (
        root / "agent/src/tools/paper_trade" / name
    ).read_bytes()


@pytest.mark.parametrize(
    "changes",
    [
        {"commission_basis": "unknown"},
        {"commission_basis": False},
        {"fill_model": "all_or_none", "order_volume_ratio": None},
        {"market": "us"},
        {"interval": "1d"},
        {"orders": None, "strategy_path": "strategy.py"},
        {"fee_model": {"commission_min": -1}},
    ],
)
def test_unsupported_policy_fails_before_data_access(changes):
    payload = _payload(commission_basis="per_order")
    document, loader = _run({**payload, **changes})
    assert document["code"] == "INVALID_REQUEST"
    assert loader.calls == []
