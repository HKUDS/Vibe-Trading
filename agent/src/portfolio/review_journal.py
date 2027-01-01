"""Daily path diagnostics on split-adjusted FIFO lots."""

from datetime import UTC, date, datetime, timedelta
import json
from math import fsum, prod
from typing import Literal

from pydantic import AwareDatetime, Field
from src.paper.fees import decimal, money

from .review_market import Currency, Evidence, Money, Price, Text, identity
from .review_basket_relative import BasketPin


class Fill(Evidence):
    at: AwareDatetime = Field(description="Actual aware fill time, or the verified exchange close for a daily-close Paper simulation. A US trading date is not midnight UTC; preserve the market-local date and simulation scope.")
    side: Literal["buy", "sell"]
    quantity: Price
    price: Price
    fee: Money
    lot_id: Text | None = None


class Bar(Evidence):
    day: date
    open: Price | None = None
    high: Price
    low: Price
    close: Price


class ExitRule(Evidence):
    defined_at: AwareDatetime
    source: Text
    sessions: int = Field(ge=1, le=252, strict=True)
    fee_bps: float = Field(ge=0, le=10000, strict=True)


class Journal(Evidence):
    symbol: Text
    currency: Currency
    source: Text
    journal_version: Text | None = None
    use_history: bool = Field(False, strict=True)
    use_import: bool = Field(False, strict=True)
    lots: dict[Text, Text] = Field(default_factory=dict)
    lot_priority: list[Text] = Field(default_factory=list, max_length=500,
        description="Buy lot IDs to consume first, then remaining available lots FIFO. Unlike strict lots[close_id], this may span several lots in one unchanged sell fill. Do not split or retime a real fill.")
    start: date | None = None
    end: date | None = None
    use_execution: bool = Field(False, strict=True)
    fills: list[Fill] = Field(default_factory=list, max_length=500)
    bars: list[Bar] = Field(default_factory=list, max_length=2500)
    splits: dict[date, Price] = Field(default_factory=dict, max_length=100)
    rule: ExitRule | None = None
    basket: BasketPin | None = None


def _saved(journal, market):
    from src.personal.store import store, study_with_history, decode_history
    from src.portfolio.attribution import journal_attribution
    from src.paper.calendar import _CONFIG
    from zoneinfo import ZoneInfo

    journal_attribution(journal.journal_version)
    with store(readonly=True) as db:
        row = study_with_history(db, journal.journal_version)
    inputs = json.loads(row["inputs"])
    symbol = journal.symbol
    if (
        row["market"] != market
        or symbol in inputs["initial"]
        or any(symbol in transfers for transfers in inputs.get("transfers", {}).values())
    ):
        raise ValueError("unpaired_inventory")
    zone = ZoneInfo(_CONFIG["markets"][market]["timezone"])
    fills = [
        Fill(
            at=datetime.fromisoformat(r["when"]).replace(tzinfo=zone),
            side=r["side"],
            quantity=r["qty"],
            price=float(r["price"]),
            fee=float(r["fee"]),
        )
        for r in json.loads(row["records"])
        if r["symbol"] == symbol and r["side"] in ("buy", "sell")
    ]
    frame = decode_history(row["payload"])["prices"][symbol]
    bars = []
    for day, values in zip(frame["dates"], frame["rows"], strict=True):
        tick = dict(zip(frame["columns"], values, strict=True))
        if all(tick.get(k) is not None for k in ("high", "low", "close")):
            bars.append(Bar(day=day, high=tick["high"], low=tick["low"], close=tick["close"]))
    splits = {
        date.fromisoformat(day): float(actions[symbol]["ratio"])
        for day, actions in inputs.get("actions", {}).items()
        if symbol in actions
    }
    return fills, bars, splits


def paths(journal, execution=None, imported=None, timeline=None):
    """Compare recorded exits with a previously specified close after N sessions.

    Uses only complete intervening sessions for extrema. Actual entry and exit
    prices bound the path on partial days. No intraday sequence is inferred.
    """
    from src.paper.prices import normalize
    from src.paper.calendar import local_day, next_session, session
    from src.tools.trade_journal_tool import pair_trades_fifo
    import pandas as pd

    symbol, market = normalize(journal.symbol)
    if symbol != journal.symbol or not identity(symbol, journal.currency):
        raise ValueError("journal_listing")
    fills, bars, splits = journal.fills, journal.bars, journal.splits
    basket_evidence = None
    if journal.basket:
        if (journal.currency != "USD" or any((fills, bars, splits, journal.rule, journal.journal_version,
                                              journal.use_import, journal.use_history, journal.use_execution))):
            raise ValueError("Select a USD basket journal without replacement fills, bars, actions or exit rules.")
        from .review_basket_execution import basket_journal

        fills, bars, basket_evidence = basket_journal(journal.basket, symbol)
        if journal.end and str(journal.end) > basket_evidence["end"]:
            raise ValueError("The journal must not extend beyond the original frozen basket cutoff.")
    if journal.use_history:
        if (
            not journal.use_import
            or not timeline
            or splits
            or timeline["symbol"] != symbol
            or timeline["currency"] != journal.currency
        ):
            raise ValueError("choose one raw security history and its import")
        if journal.end and str(journal.end) > timeline["through"]:
            raise ValueError("journal extends beyond security history")
        if any(
            r["event"] in ("spinoff", "delist") or (r["event"] == "exchange" and r["cash"]) for r in timeline["rows"]
        ):
            return dict(
                symbol=symbol,
                source=timeline["source"],
                currency=journal.currency,
                rows=[],
                gaps=["review_corporate_basis"],
                actions=timeline["rows"],
                remaining=timeline["remaining"],
            )
        splits = {date.fromisoformat(k): v for k, v in timeline["splits"].items()}
    if journal.use_import:
        if (
            fills
            or journal.journal_version
            or journal.use_execution
            or not imported
            or imported["conflicts"]
            or imported["currency"] != journal.currency
            or imported["source"] != journal.source
        ):
            raise ValueError("invalid_import_scope")
        fills = [
            Fill(at=e["at"], side=e["side"], price=e["price"], quantity=e["quantity"], fee=e["fee"], lot_id=e["id"])
            for e in imported["rows"]
            if e["event"] == "fill"
            and (e.get("security") == timeline["security"] if journal.use_history else e["symbol"] == symbol)
        ]
    if journal.journal_version:
        if fills or bars or splits or journal.use_execution:
            raise ValueError("mixed_journal")
        fills, bars, splits = _saved(journal, market)
    if journal.use_execution:
        if fills or not execution or execution.actual.currency != journal.currency:
            raise ValueError("execution_required")
        events = [e for e in execution.actual.events if e.symbol == symbol and e.stage == "fill"]
        if any(
            not e.order
            or not e.at
            or not e.side
            or not e.quantity
            or not e.price
            or e.fee is None
            or e.status in ("unknown", "unconfirmed", "pending")
            for e in events
        ) or len({e.key for e in events}) != len(events):
            raise ValueError("incomplete_fills")
        fills = [Fill(at=e.at, side=e.side, quantity=e.quantity, price=e.price, fee=e.fee) for e in events]
    if not fills or len(fills) > 500:
        raise ValueError("provide_1_to_500_fills")
    if len({f.at for f in fills}) != len(fills):
        raise ValueError("ambiguous_fill_time")
    quotes = {b.day: b for b in bars}
    if len(quotes) != len(bars) or any(not b.low <= b.close <= b.high
                                     or b.open is not None and not b.low <= b.open <= b.high for b in bars):
        raise ValueError("invalid_bars")

    def day(t):
        return local_day(market, t)

    if journal.start and journal.end and journal.start > journal.end:
        raise ValueError("journal_window")
    fills = [f for f in sorted(fills, key=lambda f: f.at) if not journal.end or day(f.at) <= journal.end]
    if not fills:
        raise ValueError("no_fills_in_window")
    ids = {f.at: f.lot_id or str(i + 1) for i, f in enumerate(fills)}
    if len(set(ids.values())) != len(fills) or journal.lots.keys() - {ids[f.at] for f in fills if f.side == "sell"}:
        raise ValueError("invalid_lot_ids")
    if (len(set(journal.lot_priority)) != len(journal.lot_priority)
            or set(journal.lot_priority) - {ids[f.at] for f in fills if f.side == "buy"}):
        raise ValueError("invalid_lot_priority")
    if any(not session(market, d) for d in splits):
        raise ValueError("invalid_split_session")

    def factor(start, end):
        return prod(1 / r for d, r in splits.items() if start < d <= end) if start <= end else 1 / factor(end, start)

    records = [
        dict(
            datetime=f.at.astimezone(UTC),
            symbol=symbol,
            quantity=f.quantity,
            price=f.price,
            side=f.side,
            fee=f.fee,
            lot_id=ids[f.at],
            close_lot=journal.lots.get(ids[f.at]),
        )
        for f in sorted(fills, key=lambda f: f.at)
    ]
    remaining = []
    pairs = pair_trades_fifo(pd.DataFrame(records), lambda _, a, b: factor(day(a), day(b)), open_lots=remaining,
                            lot_priority=journal.lot_priority, include_costs=True)
    through = journal.end or max((day(f.at) for f in fills), default=None)
    open_lots = []
    for lot in remaining:
        scale = factor(day(lot["dt"]), through)
        open_lots.append(
            dict(
                lot=lot["lot_id"],
                side=lot["side"],
                quantity=lot["qty"] / scale,
                price=lot["price"] * scale,
                fee=lot["fee"],
            )
        )
    prior = []
    rows = []
    for pair in pairs:
        enter, exit_at = pair["buy_dt"], pair["sell_dt"]
        first, last = day(enter), day(exit_at)
        if journal.start and last < journal.start:
            prior.append(dict(lot=ids[enter], close_id=ids[exit_at], quantity=pair["qty"]))
            continue
        if (last - first).days > 3660:
            raise ValueError("path_too_long")
        sign = 1 if pair["side"] == "long" else -1
        price = pair["buy_price"] * factor(first, last)
        qty = pair["qty"]
        gross = (pair["sell_price"] - price) * qty * sign
        values = [0, gross]
        gaps = []
        cursor = first
        while cursor <= last:
            s = session(market, cursor)
            if s and enter <= s.opens and s.closes <= exit_at:
                if cursor not in quotes or not s.scheduled:
                    gaps.append(str(cursor))
                else:
                    b = quotes[cursor]
                    values.extend((p * factor(cursor, last) - price) * sign * qty for p in (b.high, b.low))
            cursor += timedelta(days=1)
        rule = journal.rule
        research_plan = basket_evidence.get("exit_plan") if basket_evidence else None
        planned = actual = target = None
        reason = "no_rule"
        if research_plan:
            from src.paper.fees import calculate, snapshot

            target = research_plan["planned_exit_day"]
            target_day = date.fromisoformat(target)
            reason = "missing_open"
            if qty != research_plan["quantity"]:
                reason = "partial_plan_requires_matched_reference"
            elif target_day in quotes and quotes[target_day].open is not None:
                target_price = quotes[target_day].open * factor(target_day, last)
                charges = snapshot(research_plan["fee_schedule"], "us", {})
                target_fee = float(calculate(charges, market, target_day,
                                            "sell" if sign == 1 else "buy", decimal(qty), decimal(target_price)).total)
                planned = qty * (target_price - price) * sign - pair["entry_fee"] - target_fee
                actual = pair["net_unrounded"]
                reason = None
        elif rule and rule.defined_at >= enter:
            reason = "late_rule"
        elif rule:
            cursor = first
            known = True
            for _ in range(rule.sessions):
                s = next_session(market, cursor + timedelta(days=1))
                cursor = s.day
                known &= s.scheduled
            target = str(cursor)
            reason = "missing_close"
            if known and cursor in quotes:
                fee = rule.fee_bps / 10000

                def net(p):
                    return qty * (sign * (p - price) - fee * (p + price))

                planned = net(quotes[cursor].close * factor(cursor, last))
                actual = net(pair["sell_price"])
                reason = None
        rows.append(
            dict(
                lot=ids[enter],
                close_id=ids[exit_at],
                entry=enter.isoformat(),
                exit=exit_at.isoformat(),
                side=pair["side"],
                quantity=qty,
                entry_adjusted=price,
                exit_price=pair["sell_price"],
                mfe=None if gaps else max(values),
                mae=None if gaps else min(values),
                gaps=gaps,
                net=pair["pnl"],
                net_unrounded=pair["net_unrounded"],
                entry_fee=pair["entry_fee"],
                exit_fee=pair["exit_fee"],
                rounding=pair["pnl"] - pair["net_unrounded"],
                exit_day=target,
                rule_net=planned,
                same_cost_net=actual,
                exit_effect=(float(money(decimal(actual) - decimal(planned)))
                             if actual is not None and planned is not None else None),
                reason=reason,
            )
        )
    return dict(
        corporate_cash=timeline["cash"] if journal.use_history else None,
        receivable=timeline["receivable"] if journal.use_history else None,
        symbol=symbol,
        currency=journal.currency,
        source=("project_basket" if journal.basket else journal.journal_version
                or (execution.actual.source if journal.use_execution else journal.source)),
        rows=rows,
        fills=len(fills),
        open_lots=open_lots,
        prior=prior,
        method=("specified+" if journal.lots else "") + ("priority+FIFO" if journal.lot_priority else "FIFO"),
        lot_priority=journal.lot_priority,
        cost_reconciliation=dict(
            supplied_fees=fsum(f.fee for f in fills),
            closed_fees=fsum(p["entry_fee"] + p["exit_fee"] for p in pairs),
            open_fees=fsum(lot["fee"] for lot in remaining),
            fee_residual=fsum([*(f.fee for f in fills),
                               *(-p["entry_fee"] - p["exit_fee"] for p in pairs),
                               *(-lot["fee"] for lot in remaining)]),
            net_unrounded=fsum(r["net_unrounded"] for r in rows),
            reported_net=fsum(r["net"] for r in rows),
            rounding=fsum(r["rounding"] for r in rows)),
        intraday_order="unknown",
        rule=(dict(basket_evidence["exit_plan"], basis="before_local_research_replay_not_historical_availability")
              if basket_evidence and basket_evidence.get("exit_plan") else
              journal.rule.model_dump(mode="json") if journal.rule else None),
        **({"basket_evidence": basket_evidence} if basket_evidence else {}),
    )
