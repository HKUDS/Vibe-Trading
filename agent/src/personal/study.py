"""Reconstruct a chronological, single-source trading record for imitation."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pandas as pd
import yaml

from src.paper.fees import decimal
from src.paper.prices import _CURRENCIES, normalize
from src.personal.settlement import settle_record, verify_settlement
from src.quantlib.personal import features
from src.tools.trade_journal_parsers import parse_dataframe, load_dataframe

RULES = yaml.safe_load(Path(__file__).with_name("learning.yaml").read_text(encoding="utf-8"))


@dataclass
class Study:
    """Immutable-in-use study inputs and daily observations."""

    market: str
    benchmark: str
    frames: dict
    x: pd.DataFrame
    y: pd.Series
    dates: pd.DatetimeIndex
    universe: dict
    ledger: dict
    spans: list
    records: list
    actions: dict
    signals: dict
    unfunded: frozenset


def journal(path: Path) -> list[dict]:
    """Read all buy, sell and dividend rows using the broker parsers.

    Args:
        path: File already checked against caller-readable roots.

    Returns:
        Chronological normalized records including costs.

    Raises:
        ValueError: Empty, unsupported or invalid records.
    """
    raw = load_dataframe(path)
    _, records = parse_dataframe(raw, strict_cash=True)
    if len(records) != len(raw):
        raise ValueError("unmapped_journal_rows")
    output = []
    for index, trade in enumerate(records):
        symbol, market = normalize(trade.symbol)
        stamp = pd.Timestamp(trade.datetime)
        if stamp.tz is not None:
            from src.paper.calendar import _CONFIG

            stamp = stamp.tz_convert(_CONFIG["markets"][market]["timezone"]).tz_localize(None)
        if pd.isna(stamp) or not pd.Timestamp.min <= stamp <= pd.Timestamp.max or trade.side not in {"buy", "sell", "dividend"}:
            raise ValueError("invalid_trade_record")
        qty = decimal(trade.quantity)
        if trade.side != "dividend" and (qty <= 0 or qty != int(qty) or decimal(trade.price) <= 0):
            raise ValueError("invalid_trade_quantity_or_price")
        output.append(
            {
                "when": stamp.isoformat(),
                "symbol": symbol,
                "side": trade.side,
                "qty": int(qty),
                "price": str(trade.price),
                "fee": str(trade.fee),
                "amount": str(trade.amount),
            }
        )
        settle_record(output[-1], raw.iloc[index], _CURRENCIES[market], index + 2)
    if not output:
        raise ValueError("empty_journal")
    return sorted(output, key=lambda row: row["when"])


def adjusted(frames, actions, *, anchor_end=False):
    """Build scale-invariant signal inputs using only actions known by each close.

    Args:
        frames: Native share units per session.
        actions: Ex-date terms grouped by date.
        anchor_end: Scale only earlier bars into final units for pre-test warmup.

    Returns:
        Forward-scaled OHLC frames and share-volume histories.
    """
    if not actions:
        return frames
    data = {c: f.copy() for c, f in frames.items()}
    for day, events in sorted(actions.items()):
        for c, terms in events.items():
            if c not in data:
                continue
            frame = data[c]
            mask = frame.index >= pd.Timestamp(day)
            if not mask.any() or mask.all():
                continue
            prior = float(frames[c].close.loc[~mask].iloc[-1])
            ratio, cash = float(terms["ratio"]), float(terms["cash"])
            if prior <= cash or ratio <= 0:
                raise ValueError("invalid_corporate_action")
            multiplier = ratio * prior / (prior - cash)
            if anchor_end:
                mask = ~mask
                multiplier = 1 / multiplier
                ratio = 1 / ratio
            frame.loc[mask, ["open", "high", "low", "close"]] *= multiplier
            frame["volume"] = frame.volume.astype(float)
            frame.loc[mask, "volume"] /= ratio
    return data


def reconstruct(records, frames, cash, *, flows=None, initial=None, actions=None, transfers=None) -> Study:
    """Fold actual trades, retaining opening labels independent of future profit.

    Args:
        records: Chronological trades from one source.
        frames: Daily OHLCV DataFrames keyed by symbol, with prehistory.
        cash: Reconciled opening cash in the market currency.
        flows: Signed external cash changes aligned to session opens.
        actions: Verified per-share event terms. Actual dividend receipts come from the export.
        transfers: Reconciled pre-open stock movements, signed in native shares.
        initial: Optional opening positions keyed by symbol with qty and avg_cost.

    Returns:
        Real daily holdings, risk-set features and censored position spans.

    Raises:
        ValueError: Unresolved trades, short inventory, missing marks or unsupported market mix.
    """
    initial = initial or {}
    flows = flows or {}
    transfers = transfers or {}
    symbols = sorted(
        {r["symbol"] for r in records} | set(initial) | {s for moves in transfers.values() for s in moves}
    )
    markets = {normalize(s)[1] for s in symbols}
    if len(markets) != 1:
        raise ValueError("single_market_source_required")
    market = markets.pop()
    benchmark = RULES["benchmark"][market]
    ref = frames[benchmark]["close"]
    if not ref.index.is_monotonic_increasing or not ref.index.is_unique:
        raise ValueError("invalid_calendar")
    by_day = defaultdict(list)
    for r in records:
        verify_settlement(r, _CURRENCIES[market])
        day = pd.Timestamp(r["when"][:10])
        if day not in ref.index or day not in frames[r["symbol"]].index:
            raise ValueError(f"outside_price_coverage: {day.date()}")
        by_day[day].append(r)
    dates = ref.loc[min(by_day) :].index
    if any(pd.Timestamp(d) not in dates for d in set(flows) | set(transfers)):
        raise ValueError("cashflow_outside_coverage")
    actions = actions or {}
    signals = adjusted(frames, actions)
    panels = {c: features(signals[c], signals[benchmark].close).shift(1) for c in symbols}
    # Reindex once per symbol, instead of copying a Series for every candidate day.
    values = {c: panel.reindex(dates).to_numpy() for c, panel in panels.items()}
    unfunded = set()
    balance = decimal(cash)
    qty = defaultdict(int)
    basis = defaultdict(Decimal)
    opened, series, ledger, spans, rows, labels = {}, {}, {}, [], [], {}
    for symbol, p in initial.items():
        qty[symbol] = p["qty"]
        basis[symbol] = decimal(p["avg_cost"]) * p["qty"]
        series[symbol] = dates[0].date().isoformat()
    for i, day in enumerate(dates):
        label = day.date().isoformat()
        for c, terms in actions.get(label, {}).items():
            if qty[c]:
                new = decimal(terms["ratio"]) * qty[c]
                if new != int(new):
                    raise ValueError("fractional_entitlement_requires_reconciliation")
                qty[c] = int(new)
        moves = {}
        for c, n in sorted(transfers.get(label, {}).items()):
            # Only unencumbered shares transferred before the open. No execution
            # price, cost basis or stop anchor is inferred from a later close.
            if not i or qty[c] + n < 0 or not n or c in actions.get(label, {}):
                raise ValueError("unverified_asset_transfer")
            if dates[i - 1] not in frames[c].index or day not in frames[c].index:
                raise ValueError("transfer_mark_missing")
            mark = decimal(frames[c].at[dates[i - 1], "close"])
            if mark <= 0:
                raise ValueError("transfer_mark_missing")
            moves[c] = {"qty": n, "mark": str(mark)}
            if n > 0:
                if not qty[c]:
                    opened[c] = i
                basis[c] += n * mark
                series.setdefault(c, label)
            else:
                basis[c] += basis[c] * n / qty[c]
                if qty[c] + n == 0 and c in opened:
                    spans.append((c, opened.pop(c), None))
            qty[c] += n
        eligible = {s for s in series if not qty[s] and series[s] < label}
        flow = decimal(flows.get(label, 0))
        balance += flow
        if balance < 0:
            raise ValueError(f"insufficient_opening_cash: {label}. Check the withdrawal date and opening balance.")
        # Transfers precede decisions. Closing cash (including late dividends)
        # cannot establish that the account had capital at the open.
        if not balance and not any(qty.values()):
            unfunded.add(day)
        entries = []
        for r in by_day[day]:
            c, n, price = r["symbol"], r["qty"], decimal(r["price"])
            if r["side"] == "dividend":
                balance += decimal(r["amount"]) - decimal(r["fee"])
                continue
            series.setdefault(c, label)
            if r["side"] == "buy":
                if not qty[c]:
                    opened[c] = i
                    entries.append(c)
                basis[c] += price * n
                qty[c] += n
                balance -= price * n
            else:
                if n > qty[c]:
                    raise ValueError(f"opening_position_required: {c} {label}")
                basis[c] -= basis[c] * n / qty[c]
                qty[c] -= n
                balance += price * n
                if not qty[c] and c in opened:
                    spans.append((c, opened.pop(c), i))
            balance -= decimal(r["fee"])
        if balance < 0:
            raise ValueError(f"unreconciled_cash: {label}")
        for c in sorted(eligible):
            rows.append(values[c][i])
            labels[day, c] = int(c in entries)
        positions = {}
        for c in symbols:
            if not qty[c]:
                continue
            if day not in frames[c].index:
                raise ValueError(f"missing_mark: {c} {label}")
            mark = decimal(frames[c].at[day, "close"])
            positions[c] = {
                "qty": qty[c],
                "avg_cost": str(basis[c] / qty[c]),
                "value": float(mark * qty[c]),
                "opened": dates[opened[c]].date().isoformat() if c in opened else None,
            }
        value = sum(p["value"] for p in positions.values())
        ledger[label] = {
            "cash": str(balance),
            "nav": float(balance) + value,
            "value": value,
            "positions": positions,
            "entries": entries,
            "flow": float(flow + sum(m["qty"] * decimal(m["mark"]) for m in moves.values())),
            **({"transfers": moves, "cash_flow": str(flow)} if moves else {}),
        }
    spans.extend((c, start, None) for c, start in opened.items())
    if not rows:
        raise ValueError("insufficient_history")
    x = pd.DataFrame(
        rows, index=pd.MultiIndex.from_tuples(list(labels)), columns=panels[symbols[0]].columns
    ).dropna()
    if x.empty:
        raise ValueError("insufficient_history")
    y = pd.Series([labels[idx] for idx in x.index], index=x.index, dtype=int)
    return Study(market, benchmark, frames, x, y, dates, series, ledger, spans, records, actions, signals, frozenset(unfunded))
