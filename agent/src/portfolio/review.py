"""One read-only review for the dashboard, CLI and portfolio_summary."""

from decimal import Decimal
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from src.personal.divergence import Branch
from .normalization import value_position
from .rebalance import propose_rebalance
from .review_budget import Budget, blend, check_caps
from .review_relative import Relative, relative
from .review_history import History, history
from .review_depth import Tape, depth, orders
from .review_events import Import, events
from .review_execution import Replay, capabilities, replay
from .review_journal import Journal, paths
from .review_paper import Simulation, simulate
from .review_market import (
    CloseCheck,
    close_check,
    Disclosure,
    Evidence,
    Fund,
    Quote,
    Text,
    compare_funds,
    coverage,
    quotes,
)
from .review_research import Selection, linked
from .review_scenarios import Plan, Settlement, scenarios, settlement


from .review_lots import Candidate, validate, round_book, Node, hierarchy, deficits

from .review_selection import RunPin, preflight
from .review_selection import marks, SelectionRange

from .review_flows import Schedule, schedules
from .review_joint import Joint, revalue


from . import paper_book, review_chain, review_contracts, review_receipts


class DeliveryScenario(Settlement):
    """A user-supplied display label never changes the contract or settlement outcome."""

    case: Text | None = None


class Review(Evidence):
    mode: Literal["read_only"] = Field("read_only", exclude=True)
    paper_account: Text | None = None
    paper_marks: paper_book.Marks | None = None
    shadow: Branch | None = None
    preflight: RunPin | None = None
    transfers: list[review_receipts.Transfer] = Field(default_factory=list, max_length=100)
    income: review_receipts.Calendar | None = None
    futures: review_contracts.Futures | None = None
    package: review_contracts.Package | None = None
    chain: review_chain.Chain | None = None
    joint: Joint | None = None
    flows: list[Schedule] = Field(default_factory=list, max_length=20)
    selection: SelectionRange | None = None
    tree: list[Node] = Field(default_factory=list, max_length=100)
    candidates: list[Candidate] = Field(default_factory=list, max_length=60)
    snapshot_id: Text | None = None
    disclosures: list[Disclosure] = Field(default_factory=list, max_length=50)
    close_check: CloseCheck | None = None
    quotes: tuple[Quote, Quote | None] | None = None
    funds: tuple[Fund, Fund] | None = None
    plan: Plan | None = None
    options: list[DeliveryScenario] = Field(default_factory=list, max_length=50)
    simulation: Simulation | None = None
    imports: Import | None = None
    execution: Replay | None = None
    tape: Tape | None = None
    history: History | None = None
    journal: Journal | None = None
    budget: Budget | None = None
    relative: Relative | None = None
    research: Selection | None = None

    @model_validator(mode="before")
    @classmethod
    def derived_targets(cls, data):
        """A validated sleeve budget supplies every target, including the residual cash."""
        if isinstance(data, dict) and data.get("budget") and isinstance(data.get("plan"), dict):
            if "targets" not in data["plan"]:
                return {**data, "plan": {**data["plan"], "targets": {}}}
        return data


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
    if case.shadow:
        from src.personal.divergence import replay as shadow_replay

        if set(case.model_fields_set) - {"mode"} != {"shadow"}:
            raise ValueError("review one Shadow account separately")
        return dict(result, shadow=shadow_replay(case.shadow))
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
        candidates = validate(case.candidates, snapshot, book)
        if candidates:
            result["candidates"] = candidates
            book["candidate_ids"] = sorted({r["id"] for r in candidates if not r["gaps"]})
        if case.tree:
            if not case.plan or book["issues"]:
                raise ValueError("a complete plan is required")
            blend_targets = None
            if case.budget:
                result["budget"] = blend(case.budget, snapshot, book)
                blend_targets = result["budget"]["targets"]
            tree = hierarchy(case.tree, snapshot, book, candidates, blend_targets)
            result["tree"] = tree
            case.plan.targets = tree["targets"]
            book["candidate_ids"] = sorted({r["id"] for r in candidates if not r["gaps"]})
        missing = {r["id"] for r in candidates} - set(book.get("candidate_ids", []))
        valid = [r for r in candidates if not r["gaps"]]
        if case.plan:
            if case.tree and tree["issues"]:
                result["allocation"] = dict(blocked=tree["issues"])
            elif missing:
                result["allocation"] = dict(blocked=sorted(missing))
            elif book["issues"]:
                result["allocation"] = dict(blocked=book["issues"])
            else:
                if case.budget and not case.tree:
                    result["budget"] = blend(case.budget, snapshot, book)
                    case.plan.targets = result["budget"]["targets"]
                proposal = (
                    propose_rebalance(snapshot, case.plan.targets, candidates=valid)
                    if sample or case.paper_account
                    else service.rebalance(sid, case.plan.targets, candidates=valid)
                )
                supported = {r["id"] for r in book["rows"] if r["symbol"] and r["kind"] in ("stock", "equity", "etf")}
                supported.update(book.get("candidate_ids", []))
                result["allocation"] = scenarios(proposal, case.plan, supported)
                caps = case.budget
                if valid:
                    result["lots"] = round_book(valid, case.plan, snapshot, result["allocation"])
                    from types import SimpleNamespace

                    caps = caps or SimpleNamespace(caps={}, groups={})
                    for row in valid:
                        caps.caps[row["id"]] = min(row["cap"], caps.caps.get(row["id"], 1))
                if case.plan.exposure_caps:
                    from types import SimpleNamespace

                    caps = caps or SimpleNamespace(caps={}, groups={})
                    for k, v in case.plan.exposure_caps.items():
                        caps.caps[k] = min(v, caps.caps.get(k, 1))
                if caps:
                    check_caps(caps, book, result["allocation"])
                if case.plan.find_alternative:
                    from .review_alternative import alternative

                    result["alternative"] = alternative(case.plan, book, result["allocation"], snapshot, valid, caps)
                if case.joint:
                    result["joint"] = revalue(case.joint, snapshot, book, case.plan, result["allocation"], valid)
                if case.flows:
                    result["flows"] = schedules(case.flows, snapshot, book, case.plan, valid, caps)
                if "alternative" in result and result["alternative"]["status"] == "feasible":
                    alt = result["alternative"]
                    if case.flows:
                        other = case.plan.model_copy(update=dict(targets=alt["weights"]))
                        alt["flows"] = schedules(case.flows, snapshot, book, other, valid, caps,
                                                 target_source="initial_alternative_weights")
                        if any(r["reason"] for r in alt["flows"]["rows"]):
                            alt["violations"].append("settlement")
                    if case.joint:
                        r = result["joint"]["rows"][-1]
                        if r["shortfall"] or r["gaps"]:
                            alt["violations"].append("stress_or_missing")
                    if alt["violations"]:
                        alt["status"] = "blocked"
                        result["allocation"]["plans"][-1]["feasible"] = False
        if case.plan and case.plan.find_alternative and "alternative" not in result:
            result["alternative"] = dict(status="missing", reason=result["allocation"].get("blocked"))
        if case.tree:
            weights = dict(CASH=book["cash_weight"])
            for row in book["rows"]:
                weights[row["id"]] = weights.get(row["id"], 0) + row["weight"]
            deficits(tree, result.get("lots", {}).get("weights", weights))
    elif case.plan or case.disclosures or case.candidates or case.tree:
        raise ValueError("snapshot_required")
    if (case.flows or case.joint) and not case.plan:
        raise ValueError("provide a snapshot and a plan")
    if case.budget and not case.plan:
        raise ValueError("provide plan assumptions")
    if case.close_check:
        if case.quotes:
            raise ValueError("choose one quote comparison")
        result["quotes"] = close_check(case.close_check)
    if case.quotes:
        result["quotes"] = quotes(case.quotes)
    if case.funds:
        result["funds"] = compare_funds(case.funds)
    if case.options:
        result["options"] = [settlement(option) for option in case.options]
    if case.transfers:
        result["transfers"] = review_receipts.transfers(case.transfers)
    if case.income:
        result["income"] = review_receipts.calendar(case.income, snapshot)
    if case.futures:
        result["futures"] = review_contracts.roll(case.futures)
    if case.package:
        result["package"] = review_contracts.spread(case.package)
    if case.chain:
        result["chain"] = review_chain.replay(case.chain)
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
    if case.relative:
        result["relative"] = relative(case.relative, result.get("research"))
        if (
            case.history
            and case.relative.currency == case.history.currency
            and str(case.history.through) == result["relative"].get("end")
        ):
            result["relative"]["corporate_detail"] = result["history"]["rows"]
    json.dumps(result, allow_nan=False)
    return result
