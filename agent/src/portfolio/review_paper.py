"""Deterministic Paper scenario replay. State derives only from an ordered bar prefix."""

from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field

from .review_market import Currency, Evidence, Fraction, Price, Text, identity


class Slice(Evidence):
    at: AwareDatetime
    high: Price
    low: Price
    close: Price
    volume: int = Field(strict=True, ge=0)
    suspended: bool = Field(False, strict=True)
    cancel: Literal["none", "confirmed", "unknown"] = "none"
    up_limit: Price | None = None
    down_limit: Price | None = None


class Detail(Evidence):
    symbol: Text
    parent: Text
    source: Text
    end: AwareDatetime
    minutes: int = Field(ge=1, le=60, strict=True)
    bars: list[Slice] = Field(min_length=1, max_length=500)


class Simulation(Evidence):
    aggregate_detail: bool = Field(False, strict=True)
    detail: Detail | None = None
    symbol: Text
    currency: Currency
    source: Text
    cash: Price
    quantity: int = Field(strict=True, gt=0, le=10**9)
    slices: int = Field(strict=True, gt=0, le=500)
    participation: Fraction
    take: Price
    stop: Price
    hk_lot: int | None = Field(None, strict=True, gt=0)
    bars: list[Slice] = Field(min_length=1, max_length=500)


def _complete_detail(market, trading, finer):
    """Check interval ends against the exchange clock, excluding scheduled breaks."""
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo

    if market == "cn_a":
        from src.paper.matching.calendar import CN_A_CONTINUOUS_WINDOWS, CN_A_SESSION_TIMEZONE
        zone = ZoneInfo(CN_A_SESSION_TIMEZONE)
        windows = [(datetime.combine(trading.day, time.fromisoformat(a), zone),
                    datetime.combine(trading.day, time.fromisoformat(b), zone))
                   for a, b in CN_A_CONTINUOUS_WINDOWS]
    else:
        windows = [(trading.opens, trading.closes)]
    step = timedelta(minutes=finer.minutes)
    ends = []
    for start, stop in windows:
        if start >= finer.end:
            break
        until = min(stop, finer.end)
        if (until - start) % step:
            return False
        ends.extend(start + step * i for i in range(1, (until - start) // step + 1))
    return bool(ends and ends[-1] == finer.end and ends == [b.at for b in finer.bars]
                and all(b.low <= b.close <= b.high and not b.suspended and b.cancel == "none"
                        for b in finer.bars))


def simulate(case):
    """Compare equal-time slices and a single slice with identical OCO protection."""
    from src.paper.prices import normalize
    from src.paper.calendar import session, local_day
    from src.paper.matching.rules import MarketRules
    from src.paper.matching.volume_policy import limit_bar_cap
    from src.paper.matching.order_lifecycle import OrderRequest, OrderBook

    symbol, market = normalize(case.symbol)
    if (
        case.stop >= case.take
        or not identity(case.symbol, case.currency)
        or symbol != case.symbol
        or market == "hk"
        and not case.hk_lot
        or not case.participation
    ):
        raise ValueError("invalid_protection_terms")
    rules = MarketRules(market, hk_lot_sizes={symbol: case.hk_lot} if case.hk_lot else None)
    lot = rules.lot_size(symbol)
    if rules.lot_violation(symbol, case.quantity) or case.quantity < lot * case.slices:
        raise ValueError("lot_size")
    times = [b.at for b in case.bars]
    if times != sorted(set(times)):
        raise ValueError("duplicate_or_unordered_bar")
    for b in case.bars:
        s = session(market, local_day(market, b.at))
        if not s or not s.scheduled or not s.opens <= b.at <= s.closes or not b.low <= b.close <= b.high:
            raise ValueError("invalid_session_bar")
        if market == "cn_a" and not (b.up_limit and b.down_limit):
            raise ValueError("missing_bands")

    finer = case.detail
    if finer and (finer.symbol != symbol or finer.parent != case.source or finer.end not in times):
        raise ValueError("select detail for this simulation and bar")
    reported_bar = None
    if case.aggregate_detail:
        if not finer:
            raise ValueError("Aggregation requires complete detail linked to the selected coarse bar.")
        trading = session(market, local_day(market, finer.end))
        sequence = finer.bars
        if not _complete_detail(market, trading, finer):
            raise ValueError("Cannot aggregate incomplete or unordered regular-session detail bars.")
        original = next(b for b in case.bars if b.at == finer.end)
        reported_bar = original.model_dump(mode="json")
        derived = original.model_copy(update=dict(low=min(b.low for b in sequence), high=max(b.high for b in sequence),
                                                 close=sequence[-1].close, volume=sum(b.volume for b in sequence)))
        # Keep the submitted reported bar in the result. Only this explicitly
        # requested simulation uses the separate aggregation of the finer feed.
        case = case.model_copy(update=dict(bars=[derived if b.at == finer.end else b for b in case.bars]))

    def refine(bar, row):
        if not finer or finer.end != bar.at:
            return None
        s = session(market, local_day(market, bar.at))
        bars = finer.bars
        if (
            not _complete_detail(market, s, finer)
            or min(b.low for b in bars) != bar.low
            or max(b.high for b in bars) != bar.high
            or sum(b.volume for b in bars) != bar.volume
            or bars[-1].close != bar.close
            or (market == "cn_a" and any(
                b.up_limit not in (None, bar.up_limit) or b.down_limit not in (None, bar.down_limit)
                for b in bars
            ))
        ):
            row["gap"] = "incomplete_detail"
            return None
        for b in bars:
            take, stop = b.high >= case.take, b.low <= case.stop
            if take or stop:
                if take and stop or not b.volume:
                    return None
                row.update(detail_source=finer.source, trigger_at=b.at.isoformat(), minutes=finer.minutes)
                return b.model_copy(update={"up_limit": bar.up_limit, "down_limit": bar.down_limit}) if market == "cn_a" else b
        return None

    def run(count):
        book = OrderBook()
        base, extra = divmod(case.quantity // lot, count)
        schedule = [(base + int(i < extra)) * lot for i in range(count)]
        rows = []
        cash = Decimal(str(case.cash))
        fees = Decimal(0)
        bought = sold = today = 0
        last = halt = trigger = None
        for i, b in enumerate(case.bars):
            day = local_day(market, b.at)
            if last != day:
                today = 0
                last = day
            holding = bought - sold
            size = schedule[i] if i < count else 0
            row = dict(at=b.at.isoformat(), scheduled=size, protected=holding, filled=0, fee=0)
            rows.append(row)
            if b.cancel != "none":
                halt = "cancel_unknown" if b.cancel == "unknown" else "canceled"
                row["reason"] = halt
                break
            if b.suspended or not b.volume:
                row["reason"] = "suspended"
                continue
            if holding and not trigger:
                take, stop = b.high >= case.take, b.low <= case.stop
                if take and stop:
                    fine = refine(b, row)
                    if fine is None:
                        halt = "ambiguous_bar"
                        row["reason"] = halt
                        break
                    b = fine
                    take, stop = b.high >= case.take, b.low <= case.stop
                trigger = "take" if take else "stop" if stop else None
            if trigger:
                # One leg wins permanently. No new parent slices after an exit.
                size = holding
                row["trigger"] = trigger
                row["trigger_threshold"] = case.take if trigger == "take" else case.stop
            if not size:
                continue
            side = "sell" if trigger else "buy"
            row["side"] = side
            cap = limit_bar_cap(b.volume, case.participation, lot)
            qty = min(size, cap)
            reason = rules.band_rejection(side, b.close, b.up_limit, b.down_limit)
            if not qty:
                reason = "volume_limit"
            if side == "sell":
                reason = reason or rules.sell_position_rejection(side, qty, Decimal(holding), Decimal(today))
            if reason:
                row["reason"] = reason
                continue
            fee = rules.fee(side, qty, b.close)
            price = Decimal(str(b.close))
            if side == "buy" and price * qty + fee > cash:
                row["reason"] = "insufficient_cash"
                continue
            oid = f"{side}-{i}"
            state = book.submit(OrderRequest(symbol, side, Decimal(size), order_id=oid))
            book.activate(oid)
            fill = book.fill(oid, Decimal(size), price, volume_cap=Decimal(cap))
            if state.filled_qty < state.request.qty:
                book.cancel_order(oid, "volume_cap")
            if side == "buy":
                bought += int(fill.qty)
                today += int(fill.qty)
                cash -= price * fill.qty
            else:
                sold += int(fill.qty)
                cash += price * fill.qty
            fees += fee
            cash -= fee
            row.update(filled=int(fill.qty), price=b.close, fee=float(fee), remaining=bought - sold)
            if trigger and bought == sold:
                break
        return dict(
            rows=rows,
            schedule=schedule,
            bought=bought,
            sold=sold,
            remaining=bought - sold,
            unfilled=case.quantity - bought,
            fees=float(fees),
            cash_after=float(cash),
            trigger=trigger,
            reason=halt,
        )

    return dict(
        mode="paper",
        source=case.source,
        **(dict(coarse_basis="intraday_aggregate" if case.aggregate_detail else "reported",
                aggregated_day=str(finer.end.date()) if case.aggregate_detail else None,
                aggregation_source=finer.source if case.aggregate_detail else None,
                derived_bar=derived.model_dump(mode="json") if case.aggregate_detail else None,
                reported_bar=reported_bar) if finer else {}),
        currency=case.currency,
        symbol=symbol,
        twap=run(case.slices),
        single=run(1),
        write_verified=False,
    )


def from_market(inputs, run_dir, roots):
    """Bind checked daily and optional five-minute prices without retyping the bars."""
    from datetime import date, datetime, time, timedelta
    from zoneinfo import ZoneInfo
    from src.projects.market_input import market_payload
    from src.paper.prices import normalize
    from src.paper.calendar import session

    if roots is None or {"bars", "source", "detail"} & inputs.keys():
        raise ValueError("Use current market_result instead of bars/source/detail.")
    data = dict(inputs)
    aggregate = data.get("aggregate_detail", False)
    if type(aggregate) is not bool:
        raise ValueError("aggregate_detail must be true or false.")
    if aggregate and not data.get("detail_result"):
        raise ValueError("Aggregation needs a complete, timestamped detail_result and detail_day.")
    symbol = data.get("symbol")
    if not isinstance(symbol, str):
        raise ValueError("Select the listed symbol for the saved market result.")
    code, market = normalize(symbol)
    if code != symbol or market != "us":
        raise ValueError("Use US listed shares for receipt replay. Other markets need explicit lot/band inputs.")

    def series(ref, basis):
        result = market_payload(ref, run_dir, roots)
        meta = result["_provenance"].get(symbol)
        rows = result.get(symbol)
        if isinstance(rows, dict) and rows.get("truncated") is False:
            rows = rows.get("data")
        if (not isinstance(meta, dict) or not meta.get("source") or meta.get("timestamp_basis") != basis
                or meta.get("quote_currency") != "USD" or meta.get("volume_unit") != "shares"
                or not meta.get("adjustment") or not isinstance(rows, list) or not rows):
            raise ValueError("Fetch full matching USD daily and optional 5m share data with max_rows=0.")
        return meta, rows

    def bar(row, at):
        volume = row.get("volume")
        if type(volume) not in (int, float) or not 0 <= volume <= 10**15 or int(volume) != volume:
            raise ValueError("Expected a whole share volume.")
        return dict(at=at.isoformat(), volume=int(volume), **{k: row.get(k) for k in ("low", "high", "close")})

    def timestamp(row):
        if not isinstance(row, dict) or not isinstance(row.get("trade_date"), str):
            raise ValueError("Expected a timestamped bar.")
        return datetime.fromisoformat(row["trade_date"])

    daily = data.pop("market_result")
    meta, rows = series(daily, "session_date")
    source = f'{meta["source"]}:{meta["adjustment"]}:{daily}'
    calendar = {}
    bars = []
    for row in rows:
        stamp = timestamp(row)
        day = stamp.date()
        trading = session(market, day)
        if stamp.time() != time.min or not trading or not trading.scheduled or day in calendar:
            raise ValueError("Expected one bar per trading date.")
        calendar[day] = trading
        bars.append(bar(row, trading.closes))
    if {"detail_result", "detail_day"} & data.keys():
        ref = data.pop("detail_result", None)
        fine, rows = series(ref, "bar_open")
        if (fine.get("timezone") != "America/New_York" or fine["adjustment"] != meta["adjustment"]
                or not isinstance(data.get("detail_day"), str)):
            raise ValueError("Select detail_day and matching 5m adjustment and venue time.")
        day = date.fromisoformat(data.pop("detail_day"))
        if day not in calendar:
            raise ValueError("Select a detail_day in the daily receipt.")
        detail = []
        zone = ZoneInfo(fine["timezone"])
        for row in rows:
            start = timestamp(row)
            if start.tzinfo is None or start.utcoffset() != start.astimezone(zone).utcoffset():
                raise ValueError("Expected exchange-local intraday times.")
            if start.date() == day:
                detail.append(bar(row, start + timedelta(minutes=5)))
        data["detail"] = dict(symbol=symbol, parent=source, source=f'{fine["source"]}:{ref}',
                              end=calendar[day].closes.isoformat(), minutes=5, bars=detail)
    return dict(data, bars=bars, source=source)
