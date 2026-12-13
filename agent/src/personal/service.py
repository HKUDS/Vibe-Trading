"""Shared personal strategy commands for local simulation clients."""

from datetime import UTC, date, datetime
from decimal import Decimal
import json
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StrictInt

from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.paper.ledger import Ledger
from src.paper.service import OpeningPosition
from src.paper.prices import Prices, normalize
from src.tools.path_utils import FileRoots, safe_user_path

from .comparison import change, track
from .experiment import experiment
from .store import fetch_frames, terms_for, get_study, ingest, restore_history, store, summary
from .study import RULES, reconstruct
from .validation import replay


class PersonalAction(BaseModel):
    """A file import, historical test or explicit future account decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    action: Literal["import", "backtest", "review", "track", "switch", "stop", "combine"]
    account_ids: list[str] | None = Field(None, min_length=2, max_length=20)
    base_currency: Literal["USD", "HKD", "CNY"] | None = None
    journal_path: str | None = None
    cash: Decimal | None = Field(None, ge=0, max_digits=18, decimal_places=2)
    through: date | None = None
    flows: dict[date, Decimal] | None = None
    transfers: dict[date, dict[str, StrictInt]] | None = None
    reconcile_from: str | None = None
    initial: list[OpeningPosition] | None = Field(None, max_length=200)
    source_id: str | None = None
    version: str | None = None
    hk_lot_sizes: dict[str, PositiveInt] | None = None
    target: list[str] | None = Field(None, min_length=1, max_length=100)
    robustness: bool = False
    label: str | None = Field(None, max_length=80)
    request_id: str | None = Field(None, max_length=128)
    account_id: str | None = None
    anchor_version: str | None = None
    snapshot_id: str | None = None
    portfolio_source: str | None = None


def strategies(*, preview=False):
    """List local strategy versions without journals or daily holdings.

    Args:
        preview: Include a local balance preview for authenticated UI users.

    Returns:
        Newest versions first, including diagnostics for failed attempts.
    """
    if not (get_runtime_root() / "shadow" / "sources.db").exists():
        return []
    with store(readonly=True) as db:
        rows = []
        seen = set()
        db.execute("BEGIN")
        for r in db.execute(
            "SELECT version,source_id,through,market,run_id,report FROM studies ORDER BY stored DESC,rowid DESC"
        ):
            info = summary(r)
            if preview and r["source_id"] not in seen:
                seen.add(r["source_id"])
                row = get_study(db, r["source_id"], r["version"])
                marks = json.loads(row["daily"])[row["through"]]
                info["opening"] = {
                    "cash": marks["cash"],
                    "nav": marks["nav"],
                    "costs": {c: p["avg_cost"] for c, p in marks["positions"].items()},
                    "holdings": {c: p["qty"] for c, p in marks["positions"].items()},
                }
            rows.append(info)
        return rows


def _validate(req, prices, now, deadline):
    with store(readonly=True) as db:
        row = get_study(db, req.source_id, req.version)
    report = summary(row)
    if not report["accepted"]:
        raise ValueError("unverified_strategy")
    frames, instruments = restore_history(row)
    daily = json.loads(row["daily"])
    model = report["model"]
    start, end = (report["quarters"][-1][k] for k in ("test_start", "test_end"))
    prior = max(d for d in daily if d < start)
    model["signal_start"] = prior
    amount = daily[prior]["nav"]
    if req.action == "review":
        from .learner import fit

        inputs = json.loads(row["inputs"])
        inputs.pop("hk_lot_sizes", None)
        inputs.pop("reconciled_from", None)
        study = reconstruct(json.loads(row["records"]), frames, **inputs)
        windows = []
        for quarter in report["quarters"]:
            stop = list(daily).index(quarter["test_end"]) + 1
            candidate, begin = fit(study, stop)
            candidate["universe"] = {s: d for s, d in study.universe.items() if d <= quarter["test_end"]}
            if model.get("hk_lot_sizes"):
                candidate["hk_lot_sizes"] = model["hk_lot_sizes"]
            actual, _, nav, fills = replay(
                study, candidate, begin, stop, instruments=instruments, matched=True
            )
            first = quarter["test_start"]
            previous = daily[max(d for d in daily if d < first)]["nav"]
            before_paper = previous
            paper_wealth = 1
            marks = {
                r["date"]: float(r["nav_base"]) for r in nav if not r["provisional"] and not r["hindsight"]
            }
            wealth = 1
            for day, mark in daily.items():
                if first <= day <= quarter["test_end"]:
                    if previous + mark["flow"] <= 0:
                        raise ValueError("nonpositive_base")
                    if day not in marks or before_paper + mark["flow"] <= 0:
                        raise ValueError("unverifiable_historical_window")
                    paper_wealth *= marks[day] / (before_paper + mark["flow"])
                    before_paper = marks[day]
                    wealth *= mark["nav"] / (previous + mark["flow"])
                    previous = mark["nav"]
            windows.append(
                {
                    **quarter,
                    "real_return": wealth - 1,
                    "paper_return": paper_wealth - 1,
                    "actual_entries": len(actual),
                    "fills": len(fills),
                }
            )
        return {"windows": windows, "basis": "overlapping_holdouts_matched_inventory_and_flows"}
    actions = json.loads(row["inputs"]).get("actions", {})
    if req.target:
        if not req.cash:
            raise ValueError("target_currency_cash_required")
        amount = float(req.cash)
        codes = {normalize(s)[0] for s in req.target}
        benchmark = RULES["benchmark"][normalize(req.target[0])[1]]
        frames, instruments = fetch_frames(
            prices, codes | {benchmark}, date.fromisoformat(start), date.fromisoformat(end), now, deadline
        )
        actions = terms_for(prices, frames, date.fromisoformat(end))
    return experiment(
        model,
        frames,
        start,
        end,
        amount,
        actions=actions,
        instruments=instruments,
        target=req.target,
        robustness=req.robustness,
        hk_lot_sizes=req.hk_lot_sizes,
    )


def execute(req: PersonalAction, *, roots=None, timeout=300):
    """Execute one explicitly requested local operation.

    Args:
        req: Typed command.
        roots: Agent-specific authorized input roots.
        timeout: Optional market data budget in seconds.

    Returns:
        Summary, experiment results or a simulated account reference.

    Raises:
        ValueError: Incomplete or incompatible request.
    """
    required = {
        "combine": ["account_ids", "base_currency"],
        "import": ["journal_path", "cash", "through"],
        "track": ["source_id", "version", "label", "request_id"],
        "backtest": ["source_id", "version"],
        "review": ["source_id", "version"],
        "switch": ["account_id", "version"],
        "stop": ["account_id"],
    }
    for field in required[req.action]:
        if getattr(req, field) in (None, ""):
            raise ValueError("missing_" + field)
    if (
        req.action in ("backtest", "review", "track", "combine")
        and not (get_runtime_root() / "shadow" / "sources.db").exists()
    ):
        raise KeyError("personal_source_not_found")
    now = datetime.now(UTC)
    deadline = monotonic() + timeout if timeout else None
    path = get_runtime_root() / "paper" / "paper.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with Ledger.open(path) as ledger:
        if req.action == "combine":
            from .combined import combine

            return combine(ledger, req.account_ids, req.base_currency, now, deadline)
        prices = Prices(ledger)
        if req.action == "import":
            journal = safe_user_path(
                req.journal_path, roots=roots or FileRoots.from_config(get_env_config().api)
            )
            initial = {
                normalize(p.symbol)[0]: {"qty": p.qty, "avg_cost": str(p.avg_cost)}
                for p in (req.initial or [])
            }
            if len(initial) != len(req.initial or []):
                raise ValueError("duplicate_position")
            return ingest(
                prices,
                journal,
                req.cash,
                req.through,
                now,
                source_id=req.source_id,
                initial=initial,
                reconcile_from=req.reconcile_from,
                transfers={d.isoformat(): v for d, v in (req.transfers or {}).items()},
                hk_lot_sizes=req.hk_lot_sizes,
                flows={d.isoformat(): v for d, v in (req.flows or {}).items()},
                deadline=deadline,
            )
        if req.action in ("backtest", "review"):
            return _validate(req, prices, now, deadline)
        if req.action == "track":
            with store(readonly=True) as db:
                _, metadata = restore_history(get_study(db, req.source_id, req.version))
            portfolio = None
            if req.snapshot_id or req.portfolio_source:
                if not req.snapshot_id or not req.portfolio_source:
                    raise ValueError("snapshot_and_portfolio_source_required")
                from src.portfolio.service import PortfolioService

                portfolio = (PortfolioService().snapshot_by_id(req.snapshot_id), req.portfolio_source)
            aid = track(
                ledger,
                req.source_id,
                req.version,
                req.label,
                req.request_id,
                now,
                metadata=lambda s, *_: metadata[s],
                deadline=deadline,
                portfolio=portfolio,
                anchor_version=req.anchor_version,
            )
        else:
            aid = req.account_id
            change(ledger, aid, now, req.version if req.action == "switch" else None)
        return {"account_id": aid}
