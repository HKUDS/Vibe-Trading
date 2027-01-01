"""Settle a paper account along one causal, cross-market timeline."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic

from src.research_lab.provenance import evidence_json

from .calendar import (
    MANUAL_WAIT_SESSIONS,
    MARKETS,
    PROBES,
    READY_DELAY,
    SETTLE_SESSION_LIMIT,
    elapsed_sessions,
    local_day,
    next_session,
    probe_status,
    session,
    utc,
)
from . import corporate, fx
from .fees import money
from .fill import decide
from .booking import book, finish
from .ledger import Ledger, checked_decision, basket_conflict, encode, timestamp
from .orders import LOOKBACK
from .prices import Prices, instrument_from_row, previous_close, normalize
from .binding import decisions
from .strategy import check_execution_terms, read_binding
from .rebalance import enqueue
from .personal import plan, reconcile

_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Settlement:
    """Stable result of advancing an account through completed opportunities."""

    cursor_utc: datetime
    status: str
    market: str | None = None
    reason: str | None = None


def _symbols(db, account_id):
    return {
        row["symbol"]: row["market"]
        for row in db.execute(
            """SELECT symbol,market FROM symbols WHERE symbol IN (
            SELECT symbol FROM positions WHERE account_id=?
            UNION SELECT symbol FROM dividend_receivables WHERE account_id=?
            UNION
            SELECT symbol FROM orders WHERE account_id=? AND status IN ('open','cancel_pending')
        ) ORDER BY symbol""",
            (account_id, account_id, account_id),
        )
    }


def _plan(markets, cursor, as_of):
    begin = min(local_day(market, cursor) for market in markets)
    end = max(local_day(market, as_of) for market in markets)
    bound = end
    dates = 0
    timeline = []
    day = begin
    while day <= end:
        events = []
        for market in markets:
            current = session(market, day)
            if current is None:
                continue
            if cursor <= current.opens <= as_of:
                events.append((current.opens, MARKETS.index(market), "open", current))
            if cursor <= current.closes <= as_of:
                events.append((current.closes, MARKETS.index(market), "close", current))
        if events:
            if dates == SETTLE_SESSION_LIMIT:
                bound = day - _DAY
                break
            dates += 1
            timeline.extend(events)
        day += _DAY
    return begin, bound, end > bound, sorted(timeline)


def settle(
    ledger: Ledger, prices: Prices, account_id: str, as_of: datetime, *, deadline: float | None = None
) -> Settlement:
    """Settle up to the configured session count in optimistic transactions.

    Args:
        ledger: Injected account store.
        prices: Raw bar reader including market probes.
        account_id: Account to advance.
        as_of: Aware knowledge cutoff for eligible opportunities and raw data.
        deadline: Optional absolute monotonic time budget.

    Returns:
        Updated cursor and a stable settled, pending_settlement, or retry_later status.
    """
    from backtest.engines._market_hooks import strip_local_prefix

    from src.personal.comparison import sync, verify_shadow_queue

    as_of = utc(as_of)
    db = ledger.connection
    sync(ledger, account_id, as_of)
    for _ in range(2):
        account = ledger.account(account_id)
        cursor = datetime.fromisoformat(account["cursor_utc"])
        if db.execute(
            "SELECT 1 FROM shadow_links WHERE account_id=? AND ended IS NOT NULL", (account_id,)
        ).fetchone():
            return Settlement(cursor, "stopped")
        if as_of < cursor:
            return Settlement(cursor, "settled")
        binding = read_binding(db, account) if account["mode"] == "strategy" else None
        if binding is not None:
            market = normalize(strip_local_prefix(binding.strategy.config["codes"][0]))[1]
            if basket_conflict(db, account, market):
                raise ValueError("strategy_digest_mismatch")
        prices.refresh_fx(account, as_of, deadline)
        symbols = _symbols(db, account_id)
        original_symbols = symbols.copy()
        if binding is not None:
            for code in binding.strategy.config["codes"]:
                symbol, market = normalize(strip_local_prefix(code))
                symbols[symbol] = market
        markets = [market for market in MARKETS if market in symbols.values()]
        pending_nav = db.execute(
            "SELECT date,positions FROM nav_pending WHERE account_id=? AND ready_at_utc<=? ORDER BY date LIMIT ?",
            (account_id, timestamp(as_of), SETTLE_SESSION_LIMIT),
        ).fetchall()
        pending_symbols = {}
        for pending_row in pending_nav:
            for position in evidence_json(pending_row["positions"]):
                pending_symbols.setdefault(position["symbol"], set()).add(
                    date.fromisoformat(pending_row["date"])
                )
        timeline = []
        data = {}
        partial = False
        begin = bound = as_of.date()
        if markets:
            begin, bound, partial, timeline = _plan(markets, cursor, as_of)
        if account["strategy_interface"] == "orders":
            opens = [i for i, event in enumerate(timeline) if event[2] == "open"]
            if len(opens) > 1:
                timeline = timeline[: opens[1]]
                partial = True
        if timeline or pending_nav:
            # An extra handful of sessions can prove a closure or an
            # expired wait without fetching the entire remaining backfill.
            evidence_end = min(bound + timedelta(days=28), as_of.date() + _DAY)
            instruments = {**symbols, **{PROBES[market]: market for market in markets}}
            required = {}
            for _, market_index, _, current in timeline:
                market = MARKETS[market_index]
                if current.closes + READY_DELAY > as_of:
                    continue
                for symbol, owner in instruments.items():
                    if owner == market:
                        required.setdefault(symbol, set()).add(current.day)
            for row in pending_nav:
                begin = min(begin, date.fromisoformat(row["date"]))
                for position in evidence_json(row["positions"]):
                    instruments[position["symbol"]] = position["market"]
            for symbol, dates in pending_symbols.items():
                required.setdefault(symbol, set()).update(dates)
            data = prices.read(
                instruments, begin - max(LOOKBACK, timedelta(days=3 * (
                    (evidence_json(account["strategy_config"] or "{}").get("cash_execution") or {}).get("adv_window", 0)
                ))), evidence_end, as_of, deadline=deadline, required=required
            )
        if deadline is not None and monotonic() >= deadline:
            return Settlement(cursor, "pending_settlement", reason="time_budget")
        targets = {}
        if binding is not None:
            targets = decisions(ledger, account, binding, prices, as_of, timeline, deadline)
        intraday = None
        if evidence_json(account["initial_state"]).get("interval") == "5m":
            from .intraday import session_frames

            intraday = session_frames(db, account, timeline, symbols, as_of, targets)
        with ledger.transaction():
            current_account = ledger.account(account_id)
            if (
                current_account["ledger_seq"] != account["ledger_seq"]
                or _symbols(db, account_id) != original_symbols
            ):
                continue
            if binding is not None:
                check_execution_terms(db, current_account, binding)
                # Decisions are prepared outside the write lock. A correction can
                # change a target without advancing the account sequence.
                for day, prepared in targets.items():
                    stored = db.execute(
                        "SELECT * FROM strategy_targets WHERE account_id=? AND binding_id=? AND session_date=?",
                        (account_id, current_account["binding_id"], day.isoformat()),
                    ).fetchone()
                    if stored != prepared:
                        raise ValueError("paper_decision_changed")
            verify_shadow_queue(db, account_id, {
                current.day.isoformat() for _, _, phase, current in timeline if phase == "open"
            })
            result = _process(
                ledger, account, markets, timeline, data, cursor, as_of, partial, deadline, targets, intraday
            )
            return result
    return Settlement(datetime.fromisoformat(ledger.account(account_id)["cursor_utc"]), "retry_later")


def _process(
    ledger, account, markets, timeline, data, cursor, as_of, partial, deadline, targets, intraday=None,
    *, historical=False,
):
    db = ledger.connection
    account_id = account["id"]
    progress = False
    pending = None
    for instant, index, phase, current in timeline:
        if deadline is not None and monotonic() >= deadline:
            pending = Settlement(cursor, "pending_settlement", reason="time_budget")
            break
        progress |= fx.apply_due(ledger, account_id, instant)
        market = MARKETS[index]
        probe = data.get(PROBES[market], {})
        availability = probe_status(market, current, set(probe), as_of)
        if (
            phase == "open"
            and as_of < current.closes + READY_DELAY
            and db.execute(
                """SELECT 1 FROM positions WHERE account_id=? AND market=?""", (account_id, market)
            ).fetchone()
        ):
            pending = Settlement(instant, "pending_settlement", market, "not_ready")
            break
        if phase == "open" and availability == "open":
            progress |= corporate.apply(ledger, account, current, market, data)
        personal = None
        if phase == "open" and current.day in targets and availability != "closed":
            if availability == "not_ready":
                pending = Settlement(instant, "pending_settlement", market, "not_ready")
                break
            flow = db.execute(
                "SELECT amount FROM shadow_flows WHERE account_id=? AND day=? AND applied=0",
                (account_id, current.day.isoformat()),
            ).fetchone()
            if flow:
                currency = account["base_currency"]
                move = db.execute(
                    "SELECT cash,moves FROM shadow_assets WHERE account_id=? AND day=?",
                    (account_id, current.day.isoformat()),
                ).fetchone()
                amount = ledger.cash(account_id, currency) + Decimal(move["cash"] if move else flow[0])
                if amount < 0:
                    pending = Settlement(instant, "pending_settlement", market, "cashflow_shortfall")
                    break
                if move:
                    from .personal import transfer

                    if not transfer(ledger, account, current, evidence_json(move["moves"])):
                        pending = Settlement(
                            instant, "pending_settlement", market, "transfer_reconciliation_required"
                        )
                        break
                ledger.set_cash(account_id, currency, amount)
                db.execute(
                    "UPDATE shadow_flows SET applied=1 WHERE account_id=? AND day=?",
                    (account_id, current.day.isoformat()),
                )
                ledger.event(account_id, instant, "shadow", "external_flow", {"amount": flow[0]})
                progress = True
            target = targets[current.day]
            if account["strategy_interface"] == "personal":
                payload = evidence_json(target["targets"])
                weights, state, pool = plan(ledger, account, current.day, payload["observation"])
                personal = state, pool
                target = dict(target, targets=encode({"weights": weights}))
            reason = enqueue(ledger, account, current, data, target)
            if reason:
                pending = Settlement(instant, "pending_settlement", market, reason)
                break
            if account["strategy_interface"] == "personal":
                model = evidence_json(account["strategy_config"])["signal_parameters"]["model"]
                ledger.event(account_id, instant, "strategy", "personal_plan", {
                    "day": current.day.isoformat(), "weights": weights, "cap": model["cap"],
                    "eligible": pool, "tokens": state["tokens"],
                })
            progress = True
        orders = db.execute(
            """SELECT o.*,s.market,s.currency,s.listing_date,s.is_etf FROM orders o
            JOIN symbols s USING(symbol) WHERE account_id=? AND s.market=? AND next_fill_instant=?
            AND status IN ('open','cancel_pending') ORDER BY side DESC, submitted_at, id""",
            (account_id, market, timestamp(instant)),
        ).fetchall()

        decisions = []
        if intraday is not None and orders and availability != "closed":
            if phase == "open":
                # Replay all orders together at session close, in bar order.
                for order in orders:
                    db.execute("UPDATE orders SET next_fill_instant=? WHERE id=?",
                               (timestamp(current.closes), order["id"]))
                progress = True
            else:
                from .intraday import match_session

                if as_of < current.closes + READY_DELAY or availability != "open":
                    pending = Settlement(instant, "pending_settlement", market, "not_ready")
                    break
                reason = match_session(ledger, account, current, orders, data, intraday)
                if reason:
                    pending = Settlement(instant, "pending_settlement", market, reason)
                    break
                progress = True
            orders = []
        for order in orders:
            series = data.get(order["symbol"], {})
            reason, decision = _evaluate(db, order, series, current, phase, as_of, availability, probe)
            if reason == "not_ready":
                if (
                    elapsed_sessions(market, current.day, as_of, MANUAL_WAIT_SESSIONS + 1)
                    <= MANUAL_WAIT_SESSIONS
                ):
                    pending = Settlement(instant, "pending_settlement", market, "not_ready")
                    break
                reason = "no_data"
            decisions.append((order, reason, decision, series.get(current.day)))
        if pending is not None:
            break
        if phase == "open" and market == "cn_a" and availability != "closed":
            released = db.execute(
                """UPDATE positions SET available_qty=qty, restricted_on=NULL
                WHERE account_id=? AND market=? AND restricted_on<?""",
                (account_id, market, current.day.isoformat()),
            )
            progress |= bool(released.rowcount)
        for order, reason, decision, bar in decisions:
            if reason == "closed":
                _reschedule(ledger, order, current.day)
            elif reason:
                finish(ledger, order, instant, reason)
            elif phase == "open" and decision.intraday_touch:
                # OHLC proves a touch only by the close. Keep the original
                # eligibility phase across restarts, but defer the cash flow.
                db.execute("UPDATE orders SET next_fill_instant=? WHERE id=?",
                           (timestamp(current.closes), order["id"]))
            else:
                book(ledger, account, order, current.day, instant, decision.price, bar.source)
            progress = True

        if personal is not None:
            reconcile(ledger, account, current, *personal)
        if phase == "close":
            corporate.pay_fractions(ledger, account_id, current, market)
            last_close = max(
                item.closes for key in markets if (item := session(key, current.day)) is not None
            )
            if instant == last_close:
                progress |= _capture_nav(ledger, account, current.day, instant)
        cursor = instant + timedelta(microseconds=1)
    if pending is not None:
        cursor = pending.cursor_utc
    elif not partial:
        cursor = as_of
    progress |= fx.apply_due(ledger, account_id, cursor)
    progress |= _write_nav(ledger, account, data, as_of, historical=historical)
    if progress or timestamp(cursor) != account["cursor_utc"]:
        db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (timestamp(cursor), account_id))
        ledger.bump(account_id)
    if pending is not None:
        return pending
    return (
        Settlement(cursor, "pending_settlement", reason="session_limit")
        if partial
        else Settlement(cursor, "settled")
    )


def _evaluate(db, order, series, current, phase, as_of, availability, probe):
    if as_of < current.closes + READY_DELAY:
        return "not_ready", None
    bar = series.get(current.day)
    prior = previous_close(series, current.day)
    if bar is None:
        if availability == "closed":
            return "closed", None
        probe_bar = probe.get(current.day)
        if probe_bar is None:
            return "not_ready", None
        later = elapsed_sessions(order["market"], current.day, as_of, 1)
        if (prior is not None and prior.source == probe_bar.source) or later:
            return "suspended", None
        return "not_ready", None
    limit = Decimal(order["limit_price"]) if order["limit_price"] is not None else None
    if order["source"] == "strategy":
        matched = evidence_json(order["fee_params"]).get("execution_price")
        if matched is not None:
            bar = replace(bar, open=Decimal(matched))
    decision = decide(
        instrument_from_row(order),
        order["side"],
        order["phase"],
        limit,
        bar,
        prior,
        reference_close=corporate.reference_close(db, order["symbol"], current.day, prior),
    )
    return decision.reason, decision


def _reschedule(ledger, order, day):
    following = next_session(order["market"], day + _DAY)
    requested = order["cancel_requested_at"]
    status = (
        "open"
        if requested is None
        else ("cancelled" if requested < timestamp(following.commitment) else "cancel_pending")
    )
    ledger.connection.execute(
        """UPDATE orders SET session_date=?, phase='open', next_fill_instant=?, commitment_utc=?, status=?
        WHERE id=?""",
        (
            following.day.isoformat(),
            timestamp(following.opens),
            timestamp(following.commitment),
            status,
            order["id"],
        ),
    )
    ledger.event(
        order["account_id"],
        datetime.fromisoformat(order["next_fill_instant"]),
        "warning",
        "probe_closed",
        {"market": order["market"], "date": day.isoformat(), "order_id": order["id"]},
    )


def _capture_nav(ledger, account, day, instant):
    db = ledger.connection
    account_id = account["id"]
    currency = account["base_currency"]
    key = (account_id, day.isoformat())
    if db.execute("SELECT 1 FROM nav WHERE account_id=? AND date=? AND provisional=0", key).fetchone():
        return False
    positions = [
        dict(row)
        for row in db.execute(
            "SELECT symbol, market, currency, qty FROM positions WHERE account_id=?",
            (account_id,),
        )
    ]
    translated = fx.translation(db, account_id, currency, positions, instant)
    if translated is None:
        raise ValueError("missing_fx_rates_retry_settlement")
    cash, rates = translated
    inserted = db.execute(
        """INSERT OR IGNORE INTO nav_pending(account_id,date,ready_at_utc,cash_base,positions)
        VALUES (?, ?, ?, ?, ?)""",
        (*key, timestamp(instant + READY_DELAY), str(cash), encode(positions)),
    )
    # A repeated capture must not pair today's balances with an earlier pending close.
    if inserted.rowcount:
        db.execute("INSERT OR REPLACE INTO pending_rates VALUES(?,?,?)", (*key, encode(rates)))
    return bool(inserted.rowcount)


def _write_nav(ledger, account, data, as_of, *, historical=False):
    from backtest.engines._market_hooks import strip_local_prefix

    db = ledger.connection
    account_id = account["id"]
    changed = False
    for row in db.execute(
        "SELECT * FROM nav_pending WHERE account_id=? AND ready_at_utc<=?", (account_id, timestamp(as_of))
    ).fetchall():
        day = date.fromisoformat(row["date"])
        total = Decimal(0)
        provisional = False
        marks = []
        for position in evidence_json(row["positions"]):
            series = data.get(position["symbol"], {})
            raw = series.get(day)
            bar = raw or previous_close(series, day)
            if bar is None:
                break
            if raw is None and session(position["market"], day) is not None:
                provisional = True
                _warn_suspended(ledger, account_id, position, day, bar, data)
            value = bar.close * position["qty"] * Decimal(position.get("conversion", "1"))
            total += value
            marks.append({**position, "close": bar.close, "value": value})
        else:
            cash = Decimal(row["cash_base"])
            rates = db.execute(
                "SELECT fx FROM pending_rates WHERE account_id=? AND date=?", (account_id, row["date"])
            ).fetchone()
            accrued = Decimal(evidence_json(rates[0]).get("dividend_receivable_base", 0)) if rates else Decimal(0)
            written = db.execute(
                """INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                VALUES(?,?,?,?,?,'{}',0,?) ON CONFLICT(account_id,date) DO UPDATE SET
                nav_base=excluded.nav_base, market_value_base=excluded.market_value_base, provisional=excluded.provisional
                WHERE nav.nav_base<>excluded.nav_base OR nav.provisional<>excluded.provisional""",
                (
                    account_id,
                    row["date"],
                    str(money(cash + total + accrued)),
                    str(cash),
                    str(money(total)),
                    int(provisional),
                ),
            )
            if rates:
                db.execute(
                    "UPDATE nav SET fx=? WHERE account_id=? AND date=?", (rates[0], account_id, row["date"])
                )
            changed |= bool(written.rowcount)
            if not provisional:
                db.execute(
                    "INSERT OR REPLACE INTO nav_holdings(account_id,date,marks) VALUES(?,?,?)",
                    (account_id, row["date"], encode(marks)),
                )
                db.execute("DELETE FROM nav_pending WHERE account_id=? AND date=?", (account_id, row["date"]))
    if account["mode"] == "strategy":
        for target in db.execute(
            "SELECT t.* FROM strategy_targets t JOIN nav n ON t.account_id=n.account_id AND t.session_date=n.date WHERE t.account_id=? AND t.binding_id=? AND t.session_date<=? AND n.isolation_level IS NULL",
            (account_id, account["binding_id"], as_of.date().isoformat()),
        ):
            level = checked_decision(
                target["targets"], account["strategy_interface"], historical=historical,
            )["isolation"]
            day = date.fromisoformat(target["session_date"])
            market = normalize(strip_local_prefix(evidence_json(account["strategy_config"])["codes"][0]))[1]
            late = level == "none" and target["computed_at_utc"] >= timestamp(session(market, day).commitment)
            db.execute(
                "UPDATE nav SET isolation_level=?,hindsight=? WHERE account_id=? AND date=?",
                (level, int(late), account_id, day.isoformat()),
            )
            if late:
                db.execute(
                    "UPDATE fills SET hindsight=1 WHERE account_id=? AND session_date=?",
                    (account_id, day.isoformat()),
                )
    return changed


def _warn_suspended(ledger, account_id, position, day, bar, data):
    probe = data.get(PROBES[position["market"]], {})
    missed = sorted(
        label for label, sample in probe.items() if bar.day < label <= day and sample.source == bar.source
    )
    if len(missed) < 20:
        return
    detail = {"symbol": position["symbol"], "last_bar": bar.day.isoformat()}
    db = ledger.connection
    if not db.execute(
        "SELECT 1 FROM events WHERE account_id=? AND code='possibly_delisted' AND detail=?",
        (account_id, encode(detail)),
    ).fetchone():
        ledger.event(
            account_id, session(position["market"], missed[19]).closes, "warning", "possibly_delisted", detail
        )
