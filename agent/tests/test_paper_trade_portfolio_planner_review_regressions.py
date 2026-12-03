"""Planner-layer review regressions for PR #2336 (warren618 threads B1-B5).

Each test pins one maintainer-reported defect at its public seam: the
orchestrator must discard the whole document on an inconsistent execution
outcome, and well-formed requests must never reach an INTERNAL stage fault.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from src.tools.paper_trade.portfolio import run_portfolio_step
from src.tools.paper_trade.portfolio.ledger import (
    BucketLedger,
    CashMovement,
    PortfolioLedger,
    PositionMovement,
)
from src.tools.paper_trade.portfolio.models import PortfolioBucket, PortfolioOrder
from src.tools.paper_trade.portfolio.numeric import parse_effective_fee_model
from src.tools.paper_trade.portfolio.order_plan import build_explicit_order_plan
from src.tools.paper_trade.portfolio.orchestrator import run_portfolio_orchestration
from src.tools.paper_trade.portfolio.schema import (
    PortfolioRequestError,
    load_portfolio_contract_schema,
)
from src.tools.paper_trade.rules import MarketRules
from tests.paper_trade_portfolio_orchestrator_helpers import (
    EXECUTION_FEES,
    EXECUTION_PRICES,
    AutoFillMatch,
    MutatingMatch,
    _adapters,
    _assert_outcome_abort,
    _explicit_request,
)
from tests.test_paper_trade_portfolio_golden import (
    OpenCalendar,
    _loaders,
    _payload,
    _target_payload,
)
from tests.test_paper_trade_portfolio_limits import (
    FakeCnALimitsClient,
    _loaders as _limits_loaders,
    _payload as _limits_payload,
    _st_client,
)
from tests.test_paper_trade_portfolio_planner import PLANNING_AT, TRADE_DATE, _mark


def test_empty_ledger_events_with_accepted_fills_discards_the_document() -> None:
    """The maintainer's exact probe: accepted fills but no ledger movements."""
    request = _explicit_request()
    happy_log: list[str] = []
    happy = run_portfolio_orchestration(
        request, adapters=_adapters(request, happy_log)
    )
    assert happy.complete
    us = next(b for b in happy.end_ledger.buckets if b.bucket_id == "us")
    assert us.cash == Decimal("24712.60")

    log: list[str] = []
    stages: list[str] = []
    base = AutoFillMatch(log, prices=EXECUTION_PRICES, fees=EXECUTION_FEES)
    execution = MutatingMatch(
        base, lambda outcome: replace(outcome, ledger_events=())
    )
    error = _assert_outcome_abort(
        request,
        log,
        stages,
        execution,
        reason="ledger_events_fill_mismatch",
    )
    assert error.path == "execution.ledger_events"


def test_extra_unrelated_cash_movement_discards_the_document() -> None:
    request = _explicit_request()
    log: list[str] = []
    stages: list[str] = []
    base = AutoFillMatch(log, prices=EXECUTION_PRICES, fees=EXECUTION_FEES)
    execution = MutatingMatch(
        base,
        lambda outcome: replace(
            outcome,
            ledger_events=outcome.ledger_events
            + (CashMovement(bucket_id="us", amount=Decimal("1.00")),),
        ),
    )
    _assert_outcome_abort(
        request,
        log,
        stages,
        execution,
        reason="ledger_events_fill_mismatch",
    )


def test_ledger_effects_for_a_rejected_order_discards_the_document() -> None:
    request = _explicit_request()
    log: list[str] = []
    stages: list[str] = []
    base = AutoFillMatch(
        log,
        prices=EXECUTION_PRICES,
        fees=EXECUTION_FEES,
        reject=("us-buy-1",),
    )
    execution = MutatingMatch(
        base,
        lambda outcome: replace(
            outcome,
            ledger_events=outcome.ledger_events
            + (
                CashMovement(bucket_id="us", amount=Decimal("-427.40")),
                PositionMovement(
                    bucket_id="us",
                    symbol="AAPL.US",
                    qty_delta=2,
                    avg_cost=Decimal("200.00"),
                ),
            ),
        ),
    )
    _assert_outcome_abort(
        request,
        log,
        stages,
        execution,
        reason="ledger_events_fill_mismatch",
    )


def test_ledger_effects_for_a_canceled_order_discards_the_document() -> None:
    request = _explicit_request()
    log: list[str] = []
    stages: list[str] = []
    base = AutoFillMatch(
        log,
        prices=EXECUTION_PRICES,
        fees=EXECUTION_FEES,
        cancel=("us-buy-1",),
    )
    execution = MutatingMatch(
        base,
        lambda outcome: replace(
            outcome,
            ledger_events=outcome.ledger_events
            + (
                CashMovement(bucket_id="us", amount=Decimal("-427.40")),
                PositionMovement(
                    bucket_id="us",
                    symbol="AAPL.US",
                    qty_delta=2,
                    avg_cost=Decimal("200.00"),
                ),
            ),
        ),
    )
    _assert_outcome_abort(
        request,
        log,
        stages,
        execution,
        reason="ledger_events_fill_mismatch",
    )


def _closed_hk_target_payload(*, omit_hk_target: bool) -> dict[str, Any]:
    """Whole-lot HK holding, HK session closed, zero (or omitted) HK target."""
    payload = _payload()
    payload["fx_conversions"] = []
    payload.pop("orders")
    targets = [
        {"bucket_id": "cn", "symbol": "600519.SH", "currency": "CNY", "weight": "0.00"},
        {"bucket_id": "us", "symbol": "AAPL.US", "currency": "USD", "weight": "0.20"},
    ]
    if not omit_hk_target:
        targets.insert(
            1,
            {"bucket_id": "hk", "symbol": "00700.HK", "currency": "HKD", "weight": "0.00"},
        )
    payload["target_weights"] = targets
    payload["rebalance_band"] = "0"
    for session in payload["sessions"]:
        if session["market"] == "hk":
            session["status"] = "closed"
    return payload


def _run_closed_hk_target(payload: dict[str, Any]):
    return run_portfolio_step(
        payload, loaders=_loaders(), calendar_client=OpenCalendar()
    )


def _assert_closed_hk_retained(step: Any) -> None:
    document = step.document
    assert document.complete is True
    assert all(fill.bucket_id != "hk" for fill in document.fills)
    hk = next(
        bucket
        for bucket in document.end_portfolio.buckets
        if bucket.bucket_id == "hk"
    )
    assert [(p.symbol, p.qty) for p in hk.positions] == [("00700.HK", 100)]
    hk_row = next(
        row for row in document.bucket_results if row.bucket_id == "hk"
    )
    assert hk_row.position_value == "41000.00"
    assert any("hk: market closed" in warning for warning in document.warnings)
    parsed = json.loads(
        document.model_dump_json(by_alias=True, exclude_none=True)
    )
    schema = load_portfolio_contract_schema("result")
    assert list(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(parsed)
    ) == []


@pytest.mark.parametrize("omit_hk_target", [False, True])
def test_closed_hk_whole_lot_holding_is_retained_without_internal(
    omit_hk_target: bool,
) -> None:
    """B2: a closed bucket never produces orders or an INTERNAL stage fault."""
    payload = _closed_hk_target_payload(omit_hk_target=omit_hk_target)
    step = _run_closed_hk_target(payload)
    _assert_closed_hk_retained(step)
    assert all(order.bucket_id != "hk" for order in step.order_plan.orders)


def _run_target_with_lots(hk_lot_sizes: dict[str, int] | None):
    return run_portfolio_step(
        _target_payload(),
        loaders=_loaders(),
        calendar_client=OpenCalendar(),
        hk_lot_sizes=hk_lot_sizes,
    )


def test_lot_table_mutation_changes_plan_hash_but_not_planning_data() -> None:
    """B3: an injected HK lot change is captured by the plan hash."""
    baseline = _run_target_with_lots({"00700.HK": 100})
    mutated = _run_target_with_lots({"00700.HK": 200})
    assert baseline.document.hashes.plan_hash != mutated.document.hashes.plan_hash
    assert (
        baseline.document.hashes.planning_data_hash
        == mutated.document.hashes.planning_data_hash
    )


def test_identical_effective_lot_table_keeps_plan_hash_stable() -> None:
    """B3: the default fallback lot and an explicit equal entry agree."""
    default = _run_target_with_lots(None)
    explicit = _run_target_with_lots({"00700.HK": 100})
    assert default.document.hashes.plan_hash == explicit.document.hashes.plan_hash
    assert (
        default.document.hashes.planning_data_hash
        == explicit.document.hashes.planning_data_hash
    )


def _run_limits(payload: dict[str, Any], limits_clients: Any = None):
    return run_portfolio_step(
        payload,
        loaders=_limits_loaders(),
        calendar_client=OpenCalendar(),
        limits_clients=limits_clients,
    )


def test_injected_st_band_changes_execution_fingerprint_only() -> None:
    """B4: applied cn_a limits enter the execution fingerprint, not other layers."""
    payload = _limits_payload()
    default = _run_limits(payload)
    st = _run_limits(payload, {"cn_a": _st_client()})
    assert (
        default.document.hashes.execution_data_fingerprint
        != st.document.hashes.execution_data_fingerprint
    )
    assert default.document.hashes.plan_hash == st.document.hashes.plan_hash
    assert (
        default.document.hashes.planning_data_hash
        == st.document.hashes.planning_data_hash
    )
    raw = st.document.model_dump_json(by_alias=True, exclude_none=True)
    assert "limits:stk_limit" not in raw
    assert "st:stk_st_daily" not in raw


def test_default_none_limits_fingerprint_is_stable() -> None:
    """B4: the default no-client path adds no applied-limit rows and is stable."""
    payload = _limits_payload()
    first = _run_limits(payload)
    second = _run_limits(payload)
    assert (
        first.document.hashes.execution_data_fingerprint
        == second.document.hashes.execution_data_fingerprint
    )
    assert first.document.complete is True


def test_distinct_applied_bands_give_distinct_fingerprints() -> None:
    """B4: the fingerprint covers the resolved band values, not mere presence."""
    payload = _limits_payload()
    narrow = _run_limits(
        payload,
        {"cn_a": FakeCnALimitsClient(
            st=[{"type": "ST", "type_name": "ST"}],
            stk_limit=[{"up_limit": 10.5, "down_limit": 9.5}],
        )},
    )
    wider = _run_limits(
        payload,
        {"cn_a": FakeCnALimitsClient(
            st=[{"type": "ST", "type_name": "ST"}],
            stk_limit=[{"up_limit": 10.6, "down_limit": 9.4}],
        )},
    )
    assert (
        narrow.document.hashes.execution_data_fingerprint
        != wider.document.hashes.execution_data_fingerprint
    )


def _us_half_cent_plan(cash: str):
    """One US share at 1.005 with the default 0.99 minimum commission."""
    ledger = PortfolioLedger(
        buckets=(
            BucketLedger(
                bucket_id="us",
                market="us",
                currency="USD",
                cash=Decimal(cash),
                positions=(),
            ),
        )
    )
    fee = parse_effective_fee_model(
        PortfolioBucket(
            bucket_id="us", market="us", currency="USD", cash="0.00", positions=()
        )
    )
    order = PortfolioOrder(
        order_id="us-buy-1",
        bucket_id="us",
        symbol="TEST.US",
        currency="USD",
        side="buy",
        qty=1,
    )
    return build_explicit_order_plan(
        (order,),
        ledger=ledger,
        trade_date=TRADE_DATE,
        planning_at=PLANNING_AT,
        base_currency="USD",
        marks=(_mark("TEST.US", "1.005"),),
        fx_snapshots=(),
        fee_models=(fee,),
    )


def test_planned_notional_uses_execution_settlement_rounding() -> None:
    """B5: 1.005 settles HALF_UP to 1.01 in planning, exactly as execution."""
    plan = _us_half_cent_plan("2.00")
    order = plan.orders[0]
    assert order.notional_local == Decimal("1.01")
    assert order.estimated_cash_delta_local == Decimal("-2.00")
    rules = MarketRules("us", {})
    assert order.estimated_cash_delta_local == -rules.buy_cost(1, Decimal("1.005"))


def test_planning_cash_requirement_matches_execution_settlement() -> None:
    """B5: 1.99 cash no longer passes planning for a 2.00 settled buy."""
    with pytest.raises(PortfolioRequestError) as caught:
        _us_half_cent_plan("1.99")
    assert caught.value.reason == "insufficient_planning_cash"
    plan = _us_half_cent_plan("2.00")
    assert plan.buckets[0].planned_cash == Decimal("0.00")
