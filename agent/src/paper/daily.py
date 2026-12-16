"""Daily local settlement. No chat client exists on the normal execution path."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

import yaml

from src.config.paths import get_runtime_root

CONFIG = yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))
_INTERVAL = timedelta(minutes=CONFIG["poll_minutes"])
_RETRY = timedelta(hours=CONFIG["agent_retry_hours"])


def enabled():
    """Return explicit legacy sweep consent, separate from new account defaults."""
    from src.config.accessor import get_env_config

    config = get_env_config().agent_tuning
    return "vibe_trading_paper_auto_settle" in config.model_fields_set and config.vibe_trading_paper_auto_settle


def _diagnose(reason):
    # The specialist receives only a fixed reason code. No journal, identifiers,
    # file access, broker, shell, strategy execution or action tools.
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.product.usage import _normalize_llm_usage
    from src.providers.chat import ChatLLM

    facts = {
        "strategy_digest_mismatch": "Stored Paper strategy version, configuration, execution mode, target or basket receipt is inconsistent. Keep execution paused and verify the original binding.",
        "journal_outdated": "Simulated closes have outpaced the uploaded real journal. Only a complete same-source update can extend the comparison.",
        "ledger_evidence_break": "Check Shadow currency, transfers, execution fees and closing balances. Open the comparison for the affected date when available.",
        "cashflow_break": "Unreconciled cash or share transfer in an already settled period. Do not rewrite past balances.",
        "valuation_pending": "A completed daily valuation still lacks a verified closing price.",
        "not_ready": "Completed daily market data is still missing after retries.",
    }
    with closing(ChatLLM(policy=ToolPolicy.from_config(get_env_config()))) as agent:
        reply = agent.chat(
            [
                {
                    "role": "user",
                    "content": (
                        "You are the read-only paper settlement agent. A local simulation reports "
                        f"{reason}. {facts.get(reason, '')} Give one likely cause and one safe recovery check in two short sentences. "
                        "Do not claim changes or invent details. No trading advice. "
                        "Answer in concise Chinese."
                    ),
                }
            ],
            timeout=CONFIG["agent_timeout_seconds"],
        )
        return (reply.content or "").strip()[:600], _normalize_llm_usage(reply.usage_metadata)


def _markets(ledger, account):
    from backtest.engines._market_hooks import strip_local_prefix

    from .prices import normalize
    from .settle import _symbols

    markets = set(_symbols(ledger.connection, account["id"]).values())
    if account["mode"] == "strategy":
        markets.update(normalize(strip_local_prefix(c))[1] for c in json.loads(account["strategy_config"])["codes"])
    if not markets:
        markets.add({"USD": "us", "CNY": "cn_a", "HKD": "hk"}[account["base_currency"]])
    return markets


def next_close(ledger, account, after):
    """Return the next combined close plus data delay strictly after an instant.

    Args:
        ledger: Open paper ledger.
        account: Account row.
        after: UTC lower bound.

    Returns:
        First eligible UTC settlement time.
    """
    from .calendar import READY_DELAY, session, next_session

    markets = _markets(ledger, account)
    day = after.date()
    while True:
        day = min(next_session(m, day).day for m in markets)
        ready = max(s.closes for m in markets if (s := session(m, day))) + READY_DELAY
        if ready > after:
            return ready
        day += timedelta(days=1)


def _cutoff(ledger, account, now):
    from .calendar import READY_DELAY, session

    markets = _markets(ledger, account)
    # Supported exchanges close on the UTC date of their session. For mixed
    # accounts wait for the last close so NAV is never based on half a day.
    day = now.date()
    while day >= datetime.fromisoformat(account["created_at"]).date():
        closes = [s.closes for m in markets if (s := session(m, day))]
        if closes and (cutoff := max(closes) + READY_DELAY) <= now:
            return cutoff
        day -= timedelta(days=1)
    return None


def _advance(ledger, account, cutoff, prices):
    from .ledger import timestamp
    from .settle import settle

    db, aid = ledger.connection, account["id"]
    cursor = datetime.fromisoformat(account["cursor_utc"])
    pending = "SELECT 1 FROM nav_pending WHERE account_id=? AND ready_at_utc<=? LIMIT 1"
    if cursor < cutoff or db.execute(pending, (aid, timestamp(cutoff))).fetchone():
        deadline = monotonic() + CONFIG["settlement_timeout_seconds"]
        result = settle(ledger, prices, aid, cutoff, deadline=deadline)
        if result.status != "settled":
            return result.reason or result.status
        if db.execute(pending, (aid, timestamp(cutoff))).fetchone():
            return "valuation_pending"
    if db.execute("SELECT 1 FROM shadow_links WHERE account_id=?", (aid,)).fetchone():
        from src.personal.comparison import compare

        report = compare(ledger, aid)
        if report["reason"] in ("cashflow_break", "nonpositive_base", "ledger_evidence_break"):
            return report["reason"]
        count = db.execute(
            "SELECT count(*) FROM nav WHERE account_id=? AND date>? AND provisional=0 AND hindsight=0",
            (aid, report["real_through"]),
        ).fetchone()[0]
        if count >= CONFIG["source_lag_sessions"]:
            return "journal_outdated"
    return None


def _save(db, aid, state):
    with db:
        from src.notifications.contracts import record

        previous = db.execute("SELECT report FROM daily_reports WHERE account_id=?", (aid,)).fetchone()
        old = json.loads(previous[0]) if previous else {}
        episode = old.get("incident_id")
        status = state["status"]
        shadow = db.execute("SELECT 1 FROM shadow_links WHERE account_id=?", (aid,)).fetchone()
        source = "shadow" if shadow else "paper"
        day = state.get("day")
        if status == "incident" and (not episode or old.get("incident_reason") != state.get("reason")):
            from uuid import uuid4

            episode = uuid4().hex
            state["incident_reason"] = state.get("reason")
            record(db, source, aid, episode, "incident", day=day, reason=state.get("reason"))
        if status == "settled":
            if episode:
                record(db, source, aid, episode, "recovered", day=day)
            elif day and (old.get("status") != "settled" or old.get("day") != day):
                record(db, source, aid, day, "settled", day=day)
        elif episode:
            state["incident_id"] = episode
            state.setdefault("incident_reason", old.get("incident_reason"))
        db.execute("INSERT OR REPLACE INTO daily_reports VALUES(?,?)", (aid, json.dumps(state)))


def _check(ledger, account, now, prices):
    db, aid = ledger.connection, account["id"]
    row = db.execute("SELECT report FROM daily_reports WHERE account_id=?", (aid,)).fetchone()
    old = json.loads(row[0]) if row else {}
    if old and old["status"] not in ("settled", "waiting") and now < datetime.fromisoformat(old["checked"]) + _INTERVAL:
        return None
    day = None
    try:
        cutoff = _cutoff(ledger, account, now)
        if cutoff is None or cutoff < datetime.fromisoformat(account["created_at"]):
            if old.get("status") != "waiting":
                state = dict(status="waiting", checked=now.isoformat(), day=None, calls=0, tokens=0)
                _save(db, aid, state)
                return state
            return None
        day = cutoff.date().isoformat()
        if old.get("day") == day and old["status"] == "settled":
            return None
        reason = _advance(ledger, account, cutoff, prices)
    except Exception as error:
        # Never send or store raw provider errors, paths or journal values.
        reason = (
            str(error)
            if str(error)
            in {
                "strategy_digest_mismatch",
                "missing_fx_rates_retry_settlement",
                "unverified_strategy",
            }
            else "settlement_error"
        )
    if reason == "stopped":
        return None
    same = reason and old.get("reason") == reason
    attempts = old["attempts"] + 1 if same else int(bool(reason))
    status = "settled"
    if reason:
        status = "pending"
        if reason == "session_limit":
            status = "catching_up"
        elif attempts >= CONFIG["alert_after_failures"] or reason in {
            "journal_outdated",
            "cashflow_break",
            "nonpositive_base",
            "ledger_evidence_break",
            "strategy_digest_mismatch",
            "cashflow_shortfall",
            "transfer_reconciliation_required",
        }:
            status = "incident"
    state = dict(
        day=day,
        checked=now.isoformat(),
        reason=reason,
        status=status,
        attempts=attempts,
        last_success=day if not reason else old.get("last_success"),
        calls=old.get("calls", 0),
        tokens=old.get("tokens", 0),
    )
    if same:
        for key in ("diagnosis", "requested", "agent_error"):
            if key in old:
                state[key] = old[key]
    if old.get("status") == "incident" and not same:
        state["last_incident"] = {key: old.get(key) for key in ("reason", "checked", "diagnosis")}
    elif "last_incident" in old:
        state["last_incident"] = old["last_incident"]
    _save(db, aid, state)
    return state


def _run(ledger, now, diagnose, prices, selected=None, ai_ids=None):
    db = ledger.connection
    accounts = db.execute(
        "SELECT a.* FROM accounts a LEFT JOIN shadow_links s ON a.id=s.account_id WHERE s.ended IS NULL"
        + (" AND a.id IN (SELECT value FROM json_each(?))" if selected is not None else ""),
        (json.dumps(list(selected)),) if selected is not None else (),
    ).fetchall()
    alerts = {}
    summary = dict(accounts=len(accounts), checked=0, calls=0, tokens=0, incidents=0)
    for account in accounts:
        state = _check(ledger, account, now, prices)
        if not state:
            continue
        summary["checked"] += 1
        if state["status"] != "incident":
            continue
        summary["incidents"] += 1
        if not diagnose or (ai_ids is not None and account["id"] not in ai_ids):
            continue
        if state.get("diagnosis") or (
            state.get("requested") and now < datetime.fromisoformat(state["requested"]) + _RETRY
        ):
            continue
        alerts.setdefault(state["reason"], []).append((account["id"], state))

    # Persist the claim before the call. A crash cannot trigger a retry storm.
    for reason, group in alerts.items():
        for aid, state in group:
            state.update(requested=now.isoformat(), agent_error=True)
            _save(db, aid, state)
        summary["calls"] += 1
        try:
            advice, usage = diagnose(reason)
        except Exception:
            advice, usage = "", None
        tokens = usage.get("total_tokens") if usage else None
        if tokens is None or summary["tokens"] is None:
            summary["tokens"] = None
        else:
            summary["tokens"] += tokens
        with db:
            db.execute(
                "INSERT INTO daily_diagnostics(instant,reason,accounts,tokens) VALUES(?,?,?,?)",
                (now.isoformat(), reason, len(group), tokens),
            )
        for aid, state in group:
            state.update(diagnosis=advice, agent_error=not bool(advice), calls=state["calls"] + 1)
            state["tokens"] = state["tokens"] + tokens if tokens is not None and state["tokens"] is not None else None
            _save(db, aid, state)
    return summary


def run_daily(*, now=None, diagnose=None, price_factory=None, selected=None, ai_ids=None):
    """Check all active paper accounts, excluding stopped shadows.

    Args:
        now: Aware internal clock for deterministic replay.
        diagnose: Read-only incident specialist.
        selected: Optional account IDs to process.
        ai_ids: Accounts explicitly authorized for model diagnosis.
        price_factory: Optional historical price fixture.

    Returns:
        Sweep totals. Unknown provider usage stays unknown.
    """
    path = get_runtime_root() / "paper" / "paper.db"
    if not path.is_file():
        return dict(accounts=0, checked=0, calls=0, tokens=0, incidents=0)
    if selected is None:
        # External daily invocations share the user's pause preferences too.
        from src.scheduling.automation import snapshot

        selected = [item["id"].split(":", 1)[1] for item in snapshot()["tasks"]
                    if item["kind"] != "thesis" and item["enabled"]]
    from .calendar import utc, warn_coverage
    from .ledger import Ledger
    from .prices import Prices

    # Independent SQLite lock releases on process exit. No paper write
    # transaction is held over market data requests or model inference.
    with closing(sqlite3.connect(path.with_name("daily.lock"), timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            return dict(status="busy", calls=0, tokens=0)
        as_of = utc(now or datetime.now(UTC))
        warn_coverage(as_of)
        with Ledger.open(path) as ledger:
            return _run(ledger, as_of, diagnose, (price_factory or Prices)(ledger), selected, ai_ids)


if __name__ == "__main__":
    print(json.dumps(run_daily()))
