"""Planner-layer review regressions for PR #2336 (warren618 threads B1-B5).

Each test pins one maintainer-reported defect at its public seam: the
orchestrator must discard the whole document on an inconsistent execution
outcome, and well-formed requests must never reach an INTERNAL stage fault.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from src.tools.paper_trade.portfolio.ledger import CashMovement, PositionMovement
from src.tools.paper_trade.portfolio.orchestrator import run_portfolio_orchestration
from tests.paper_trade_portfolio_orchestrator_helpers import (
    EXECUTION_FEES,
    EXECUTION_PRICES,
    AutoFillMatch,
    MutatingMatch,
    _adapters,
    _assert_outcome_abort,
    _explicit_request,
)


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
