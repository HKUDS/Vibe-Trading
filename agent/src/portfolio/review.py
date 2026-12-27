"""One read-only review for the dashboard, CLI and portfolio_summary."""

from decimal import Decimal
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from .normalization import value_position
from .review_history import History, history
from .review_depth import Tape, depth, orders
from .review_events import Import, events
from .review_execution import Replay, capabilities, replay
from .review_journal import Journal, paths
from .review_paper import Simulation, simulate
from .review_market import Disclosure, Evidence, Text, coverage
from .review_research import Selection, linked
from .review_selection import RunPin, preflight
from .review_selection import marks, SelectionRange

from . import paper_book, review_receipts


class Review(Evidence):
    mode: Literal["read_only"] = Field("read_only", exclude=True)
    paper_account: Text | None = None
    paper_marks: paper_book.Marks | None = None
    preflight: RunPin | None = None
    transfers: list[review_receipts.Transfer] = Field(default_factory=list, max_length=100)
    selection: SelectionRange | None = None
    snapshot_id: Text | None = None
    disclosures: list[Disclosure] = Field(default_factory=list, max_length=50)
    simulation: Simulation | None = None
    imports: Import | None = None
    execution: Replay | None = None
    tape: Tape | None = None
    history: History | None = None
    journal: Journal | None = None
    research: Selection | None = None


def example():
    """Load the same synthetic input for each client."""
    return json.loads(Path(__file__).with_name("review_example.json").read_text(encoding="utf-8"))


def sample_snapshot():
    """Build the offline fixture with normal position valuation and aggregation."""
    from .service import PortfolioService

    at = "2026-12-24T21:00:00+00:00"
    rates = {"USD": Decimal(1), "CNY": Decimal(7)}
    lots = [
        value_position(
            dict(
                symbol=code,
                asset_type=kind,
                quantity=n,
                market_price=100,
                currency="USD",
                market="US",
                broker="alpaca",
                source_id="example",
                price_as_of=at,
            ),
            rates=rates,
        )
        for code, kind, n in (("DEMO", "stock", 5), ("AAA", "fund", 20), ("BBB", "fund", 10), ("TEST", "stock", 20))
    ]
    return dict(
        snapshot_id="sample",
        created_at=at,
        complete=True,
        positions=lots,
        combined_holdings=PortfolioService._combine_holdings(lots),
        display_currency="USD",
        valuation=dict(cash_usd=4500),
        totals=dict(usd=10000, display=10000),
        fx=dict(rates={"USD": 1, "CNY": 7}, stale=False, as_of=at, source="sample"),
        accounts=[
            dict(
                source_id="example",
                profile_id="alpaca-paper-sdk",
                broker="alpaca",
                environment="paper",
                status="ok",
                total_usd=10000,
                cash_usd=4500,
                last_success_at=at,
            )
        ],
    )


def review(service, payload):
    """Calculate on a single pinned book, with separately labelled external evidence.

    Args:
        service: Local PortfolioService with configured scope and binding checks.
        payload: One Review request or a synthetic example request.

    Returns:
        Read-only structured results with explicit dates and gaps.
    """
    if payload == {"example": True}:
        return dict(input=example())
    if len(json.dumps(payload, allow_nan=False)) > 2_000_000:
        raise ValueError("review_too_large")
    if not isinstance(payload, dict) or not payload or not any(v is not None for v in payload.values()):
        raise ValueError("review_input_required")
    case = Review.model_validate(payload)
    sid = case.snapshot_id
    sample = sid == "sample"
    result = dict(snapshot_id=sid, sample=sample, mode="read_only")
    if case.model_fields_set == {"mode"}:
        raise ValueError("review_input_required")
    if case.preflight:
        result["preflight"] = preflight(case.preflight)
    if case.selection:
        result["selection"] = marks(case.selection)
    snapshot = None
    if case.paper_marks and not case.paper_account:
        raise ValueError("paper_marks requires a Paper account")
    if case.paper_account:
        snapshot = paper_book.capture(case.paper_account, case.paper_marks)
        if sid and sid != snapshot["snapshot_id"]:
            raise ValueError("Paper balance or prices changed. Review the account again")
        sid = snapshot["snapshot_id"]
        result.update(snapshot_id=sid, paper_account=case.paper_account)
    if sid:
        if snapshot is None:
            snapshot = sample_snapshot() if sample else service.snapshot_by_id(sid)
        if not snapshot or snapshot["snapshot_id"] != sid:
            if sid.startswith("paper-"):
                raise ValueError("snapshot_unavailable: a paper-* fingerprint checks a Paper balance, it cannot "
                                 "load an account. Repeat review.paper_account and the same review.paper_marks "
                                 "(if used), together with review.snapshot_id.")
            raise ValueError("snapshot_unavailable")
        result.update(
            as_of=snapshot["created_at"],
            fx_as_of=snapshot["fx"].get("as_of"),
            fx_source=snapshot["fx"].get("source"),
            accounts=capabilities(snapshot),
        )
        book = coverage(snapshot, service._risk_xray_args(snapshot["positions"]), case.disclosures)
        result["book"] = book
    elif case.disclosures:
        raise ValueError("snapshot_required")
    if case.transfers:
        result["transfers"] = review_receipts.transfers(case.transfers)
    if case.simulation:
        result["simulation"] = simulate(case.simulation)
    if case.imports:
        result["imports"] = events(case.imports)
    if case.execution:
        basket_evidence = None
        if case.execution.basket:
            from .review_basket_execution import basket_execution

            case.execution, basket_evidence = basket_execution(
                case.execution.basket, reference=case.execution.reference, restart_from=case.execution.restart_from
            )
        if case.execution.use_import:
            from .review_execution import Event

            actual = case.execution.actual
            restart = case.execution.restart
            imported = result.get("imports")
            if (
                not imported
                or imported["conflicts"]
                or not restart
                or restart.account != case.imports.account
                or restart.environment != case.imports.environment
                or actual.currency != case.imports.currency
                or actual.timezone != case.imports.timezone
                or actual.source != ("paper" if restart.environment == "paper" else "broker")
                or any(e.stage == "fill" for e in actual.events)
            ):
                raise ValueError("match account, clock and currency and supply only non-fill actual events")
            fills = [
                Event(
                    key=r["id"],
                    stage="fill",
                    **{k: r[k] for k in ("symbol", "at", "side", "order", "quantity", "price", "fee")},
                )
                for r in imported["rows"]
                if r["event"] == "fill"
            ]
            if len(fills) + len(actual.events) > 2000:
                raise ValueError("shorten execution window")
            actual.events.extend(fills)
        result["execution"] = replay(case.execution)
        if basket_evidence:
            result["execution"]["basket_evidence"] = basket_evidence
        if case.execution.use_import:
            result["execution"]["import_source"] = case.imports.source
    if case.history:
        result["history"] = history(case.history, result.get("imports"))
    if case.imports or case.execution or case.simulation or case.tape:
        result["parents"] = orders(case, result)
    if case.tape:
        result["tape"] = depth(case.tape, result["parents"])
    if case.journal:
        result["journal"] = paths(case.journal, case.execution, result.get("imports"), result.get("history"))
    if case.research:
        result["research"] = linked(case.research, snapshot, result.get("book", {}))
    json.dumps(result, allow_nan=False)
    return result
