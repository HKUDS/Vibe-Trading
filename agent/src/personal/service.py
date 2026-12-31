"""Shared personal strategy commands for local simulation clients."""

from datetime import UTC, date, datetime
from decimal import Decimal
import json
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PositiveInt, StrictInt

from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.paper.ledger import Ledger, closing_balance
from src.paper.fees import decimal
from src.paper.service import OpeningPosition
from src.paper.prices import Prices, normalize
from src.tools.path_utils import FileRoots, safe_user_path

from .comparison import change, track
from .experiment import experiment
from .store import fetch_frames, terms_for, get_study, ingest, restore_history, store, summary, verify_journal
from .settlement import journal_cash
from .study import RULES, reconstruct
from .validation import replay


def _session_date(value):
    if type(value) is date:
        return value
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Use one YYYY-MM-DD key per session.")
    return value


_SessionDate = Annotated[date, BeforeValidator(_session_date)]


class PersonalAction(BaseModel):
    """A file import, historical test or explicit future account decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    action: Literal["import", "backtest", "review", "track", "switch", "stop", "combine"]
    account_ids: list[str] | None = Field(None, min_length=2, max_length=20)
    base_currency: Literal["USD", "HKD", "CNY"] | None = None
    journal_path: str | None = None
    cash: Decimal | None = Field(None, ge=0, max_digits=18, decimal_places=2)
    through: date | None = None
    flows: dict[_SessionDate, Annotated[Decimal, BeforeValidator(journal_cash)]] | None = None
    transfers: dict[_SessionDate, dict[str, StrictInt]] | None = None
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
    automatic: bool | None = Field(None, strict=True)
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
        for row in db.execute("SELECT * FROM studies ORDER BY rowid DESC"):
            # Claim the head before validating it. An older version must never
            # stand in for an unreadable current balance.
            latest = row["source_id"] not in seen
            seen.add(row["source_id"])
            try:
                verify_journal(db, row)
                info = summary(row)
                if preview and latest:
                    marks = json.loads(row["daily"])[row["through"]]
                    info["opening"] = {
                        "cash": marks["cash"],
                        "nav": marks["nav"],
                        "costs": {c: p["avg_cost"] for c, p in marks["positions"].items()},
                        "holdings": {c: p["qty"] for c, p in marks["positions"].items()},
                    }
            except (ValueError, TypeError, KeyError, AttributeError):
                info = {key: row[key] for key in ("version", "source_id", "through", "market")}
                info.update(error="journal_evidence_unavailable", accepted=False, run_id=None, model=None, quarters=[])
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
        from src.portfolio.attribution import journal_attribution
        from src.portfolio.journal_returns import JournalReturns
        from .learner import fit

        inputs = json.loads(row["inputs"])
        inputs.pop("hk_lot_sizes", None)
        inputs.pop("reconciled_from", None)
        study = reconstruct(json.loads(row["records"]), frames, **inputs)
        windows = []
        for quarter in report["quarters"]:
            stop = list(daily).index(quarter["test_end"]) + 1
            candidate, begin = fit(study, stop, version=model["version"])
            candidate["universe"] = {s: d for s, d in study.universe.items() if d <= quarter["test_end"]}
            if model.get("hk_lot_sizes"):
                candidate["hk_lot_sizes"] = model["hk_lot_sizes"]
            actual, _, nav, fills = replay(
                study, candidate, begin, stop, instruments=instruments, matched=True
            )
            first = quarter["test_start"]
            days = [d.date().isoformat() for d in study.dates[begin:stop]]
            if (not days or days[0] != first or days[-1] != quarter["test_end"]
                    or candidate["train_end"] != quarter["train_end"]
                    or [r["date"] for r in nav] != days):
                raise ValueError("unverifiable_historical_window")
            real = journal_attribution(row["version"], first, days[-1])
            simulated = JournalReturns()
            anchor = candidate["signal_start"]
            opening = study.ledger[anchor]
            previous = decimal(opening["cash"]) + sum(
                position["qty"] * decimal(study.frames[symbol].at[anchor, "close"])
                for symbol, position in opening["positions"].items()
            )
            for day, point in zip(days, nav, strict=True):
                if point["provisional"] or point["hindsight"]:
                    raise ValueError("unverifiable_historical_window")
                closing, _, _ = closing_balance(point, base=real["currency"], exact_marks=True)
                mark = study.ledger[day]
                flow = decimal(inputs["flows"].get(day, 0)) + sum(
                    move["qty"] * decimal(move["mark"]) for move in mark.get("transfers", {}).values()
                )
                simulated.append(day, previous + flow, closing)
                previous = closing
            window = dict(quarter, actual_entries=len(actual), fills=len(fills))
            for side, result in (("real", real), ("paper", simulated.summary())):
                window[f"{side}_return"] = result["twr"]
                if "return_periods" in result:
                    window[f"{side}_periods"] = result["return_periods"]
            windows.append(window)
        return {"version": row["version"], "windows": windows,
                "basis": "overlapping_holdouts_matched_inventory_and_flows"}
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
        version=row["version"],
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
    if "automatic" in req.model_fields_set and req.action != "track":
        raise ValueError("automatic only applies when opening a shadow account")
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
            broker_pin = None
            if req.snapshot_id is not None or req.portfolio_source is not None:
                if not req.snapshot_id or not req.portfolio_source:
                    raise ValueError("snapshot_and_portfolio_source_required")
                from src.portfolio.service import PortfolioService

                service = PortfolioService()
                snapshot = service.snapshot_by_id(req.snapshot_id)
                if snapshot is not None:
                    broker_pin = service.store.shadow_scope(snapshot, req.portfolio_source)
                portfolio = (snapshot, req.portfolio_source)
            aid = track(
                ledger,
                req.source_id,
                req.version,
                req.label,
                req.request_id,
                now,
                metadata=lambda s, *_: metadata[s],
                deadline=deadline,
                portfolio=portfolio, broker_pin=broker_pin,
                anchor_version=req.anchor_version, automatic=req.automatic,
            )
        else:
            aid = req.account_id
            change(ledger, aid, now, req.version if req.action == "switch" else None)
        if req.action == "track":
            default = ledger.connection.execute(
                "SELECT enabled FROM tracking_defaults WHERE account_id=?", (aid,)
            ).fetchone()
            return {"account_id": aid, "automatic_at_creation": bool(default[0]) if default else None}
        return {"account_id": aid}
