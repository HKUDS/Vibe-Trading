"""A fixed-share research exit frozen before a new native basket replay."""

from datetime import UTC, date, datetime, timedelta
import json
from typing import Literal

from pydantic import Field

from src.portfolio.review_market import Evidence, Text
from .thesis_case import _ref


class ExitPlan(Evidence):
    tag: Literal["basket-exit-plan/v1"] = Field(alias="schema")
    panel: Text
    rules: list[Text] = Field(min_length=1, max_length=1)
    symbol: Text
    entry_day: date
    quantity: int = Field(strict=True, gt=0, le=1000000000)
    sessions: int = Field(strict=True, ge=1, le=252)
    phase: Literal["open"] = "open"
    fee_schedule: Literal["engine", "legacy_v1"] = "legacy_v1"
    source: Text


def load_plan(store, idea, config, panel_rows):
    """Validate one owned immutable plan, without asserting historical availability."""
    from src.paper.calendar import next_session, session

    if not config.exit_plan:
        if config.exit_on:
            raise ValueError("exit_on requires an original frozen exit_plan revision.")
        return None
    note = _ref(store, idea, config.exit_plan, None)
    plan = ExitPlan.model_validate_json(note.content)
    if (note.revision_id != config.exit_plan or plan.panel != config.panel
            or plan.rules != [r.revision for r in config.rules]
            or len(config.rules) != 1 or config.rules[0].top_n != 1
            or {r["symbol"] for r in panel_rows} != {plan.symbol}
            or config.conversions or config.dividends):
        raise ValueError("Freeze a same-idea single-stock, single-rule plan on this exact panel; corporate actions need their existing journal path.")
    dates = sorted({r["day"] for r in panel_rows})
    entry = session("us", plan.entry_day)
    cursor = plan.entry_day
    for _ in range(plan.sessions):
        cursor = next_session("us", cursor + timedelta(days=1)).day
    exit_day = config.exit_on or cursor
    if (not entry or str(plan.entry_day) <= dates[0] or str(plan.entry_day) not in dates
            or str(cursor) not in dates or str(exit_day) not in dates or exit_day <= plan.entry_day):
        raise ValueError("Include the prior signal day, entry and original planned exit in the real frozen panel; exit_on must be a later exchange session.")
    return dict(revision=note.revision_id, content_hash=note.content_hash,
                project=idea.project_id, idea=idea.idea_id,
                panel=plan.panel, rules=plan.rules, symbol=plan.symbol, quantity=plan.quantity,
                entry_day=str(plan.entry_day), planned_exit_day=str(cursor), actual_exit_on=str(exit_day),
                sessions=plan.sessions, phase=plan.phase, fee_schedule=plan.fee_schedule, source=plan.source,
                frozen_at=note.created_at, scope="before_local_research_replay",
                historical_availability="not_asserted", sizing="fixed_shares_no_reentry")


def retained_proof(db, account, expected, *, create=False, logical_at=None, ledger=None):
    """Retain or verify the server-owned start time before the first replay order."""
    rows = list(db.execute("SELECT detail FROM events WHERE account_id=? AND kind='basket_plan' AND code='frozen'",
                           (account,)))
    if not expected:
        if rows:
            raise ValueError("A planned-exit ledger cannot be reused as an unplanned basket.")
        return None
    if len(rows) > 1:
        raise ValueError("Restore the unique original frozen-plan receipt.")
    if rows:
        proof = json.loads(rows[0][0])
        if ({k: v for k, v in proof.items() if k != "engine_started_at"} != expected
                or datetime.fromisoformat(proof["frozen_at"]) >= datetime.fromisoformat(proof["engine_started_at"])):
            raise ValueError("The exit plan changed or was not frozen before this local replay.")
        return proof
    if not create:
        raise ValueError("Restore the original pre-execution exit-plan receipt; do not attach a new rule to old fills.")
    started = datetime.now(UTC).isoformat()
    if datetime.fromisoformat(expected["frozen_at"]) >= datetime.fromisoformat(started):
        raise ValueError("Save the exit plan before starting the local simulation.")
    if ledger is None or ledger.connection is not db:
        raise ValueError("Use the existing local replay transaction to freeze its plan.")
    proof = dict(expected, engine_started_at=started)
    ledger.event(account, logical_at, "basket_plan", "frozen", proof)
    return proof
