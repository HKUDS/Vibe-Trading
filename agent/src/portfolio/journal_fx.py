"""Translate a reconciled journal at explicit, user-supplied session rates."""

from collections import Counter, defaultdict
from decimal import Decimal
import re

from src.paper.fees import decimal, money
from src.portfolio.journal_returns import JournalReturns, session_amounts
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
from src.portfolio.statement import MAX_CHARS


class InstrumentAttribution:
    """Accumulate unrounded contributions by market and symbol across accounts."""

    def __init__(self):
        self.positions = defaultdict(Counter)
        self.cash_fx = Decimal(0)

    def append(self, day, market, old, new, nav, close, effects):
        """Allocate local gains and closing FX, including on market holidays.

        Args:
            day: Reporting date.
            market: Trading market, omitted for a single journal.
            old: Previous reporting rate.
            new: Current reporting rate.
            nav: Closing value in native currency.
            close: Latest verified native holdings and cash.
            effects: Local price, dividend and fee contributions, empty on holidays.

        Returns:
            Cash FX for this account on this date.

        Raises:
            ValueError: Closing holdings and cash do not explain the FX change.
        """
        delta = new - old
        cash_fx = decimal(close["cash"]) * delta
        self.cash_fx += cash_fx
        allocated = cash_fx
        for symbol, native in effects.items():
            part = self.positions[market, symbol]
            for key, value in native.items():
                part[key] += value * old
        # Revalue the last actual holdings even on a closed market. Sold
        # instruments keep their local gains but proceeds now accrue cash FX.
        for symbol, holding in close["positions"].items():
            fx = decimal(holding["value"]) * delta
            self.positions[market, symbol]["fx_effect"] += fx
            allocated += fx
        if money(allocated - nav * delta):
            raise ValueError(f"journal_fx_allocation_mismatch: {day}")
        return cash_fx

    def merge(self, other):
        """Roll a session into the period without rounding.

        Args:
            other: Complete session contributions.
        """
        self.cash_fx += other.cash_fx
        for identity, terms in other.positions.items():
            self.positions[identity].update(terms)

    def report(self, net):
        """Reconcile instrument totals and cash FX against independent totals.

        Args:
            net: Unrounded result after fees, excluding flows.

        Returns:
            Rounded rows ordered by absolute contribution and a cash FX line.

        Raises:
            ValueError: Contributions do not explain the result to the cent.
        """
        positions = []
        explained = self.cash_fx
        for (market, symbol), part in sorted(self.positions.items()):
            contribution = part["price"] + part["dividends"] - part["fees"] + part["fx_effect"]
            explained += contribution
            row = {k: float(money(part.get(k, Decimal(0)))) for k in ("price", "dividends", "fees", "fx_effect")}
            if market:
                row["market"] = market
            positions.append(dict(symbol=symbol, net=float(money(contribution)), **row))
        if money(explained - net):
            raise ValueError("journal_fx_allocation_mismatch: check closing holdings and cash")
        return dict(positions=sorted(positions, key=lambda part: -abs(part["net"])),
                    cash_fx=float(money(self.cash_fx)))


class JournalTranslation:
    """Attribute local results before translating the entire close at the new rate."""

    def __init__(self, text, native, anchor, dates):
        if not isinstance(text, str) or not 0 < len(text) <= MAX_CHARS:
            raise ValueError("journal_fx_size")
        header, *rows = text.removeprefix("\ufeff").splitlines() or [""]
        pair = [v.strip() for v in header.split(",")]
        if (len(pair) != 2 or pair[0] != native or pair[1] == native
                or pair[1] not in DISPLAY_RATE_CURRENCIES):
            raise ValueError(f"journal_fx_pair: expected {native},TARGET with a different display currency")
        self.native, self.currency = pair
        if len(rows) > len(dates) + 1:
            raise ValueError("journal_fx_coverage: supply the opening rate and one rate per session")
        self.rates = {}
        for index, day in enumerate([anchor, *dates]):
            row = rows[index] if index < len(rows) else ""
            key, _, value = row.partition(",")
            value = value.strip()
            if (key.strip() != day or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,12})?", value)
                    or Decimal(value) <= 0):
                raise ValueError(f"journal_fx_invalid: expected {day},positive_rate")
            self.rates[day] = Decimal(value)
        self.anchor = anchor
        self.previous = self.rates[anchor]
        self.totals = Counter()
        self.allocation = InstrumentAttribution()
        self.curve = []
        self.returns = JournalReturns()

    def append(self, day, capital, nav, cash, assets, *, effects, close, dividend_credit):
        """Record one verified close.

        Args:
            day: Session date.
            capital: Native opening value including transfers.
            nav: Native closing value.
            cash: Net cash transfers.
            assets: Net securities transfers.
            effects: Native price, dividend and fee amounts by instrument.
            close: Reconciled closing holdings and cash.
            dividend_credit: Net dividend received without opening capital.

        Raises:
            ValueError: Cash and instrument FX do not explain the daily FX effect.
        """
        old, new = self.previous, self.rates[day]
        cash_fx = self.allocation.append(day, None, old, new, nav, close, effects)
        amounts = dict(cash_flow=cash * old, asset_flow=assets * old,
                       price=Decimal(0), dividends=Decimal(0), fees=Decimal(0))
        for native in effects.values():
            for key, value in native.items():
                amounts[key] += value * old
        amounts["fx_effect"] = nav * (new - old)
        self.totals.update(amounts)
        self.curve.append(dict(
            date=day, rate=str(new), opening_rate=str(old), cash_fx=float(cash_fx),
            twr=self.returns.append(day, capital * old, nav * new, dividend_credit=dividend_credit * new),
            **session_amounts(day, (capital - cash - assets) * old, nav * new, amounts),
        ))
        self.previous = new

    def report(self, opening, closing):
        """Reconcile translated values before display rounding.

        Args:
            opening: Native opening valuation.
            closing: Native final valuation.

        Returns:
            Translated effects, returns and daily exchange-rate evidence.

        Raises:
            ValueError: Components do not explain the closing value to the cent.
        """
        amounts = dict(self.totals, opening=opening * self.rates[self.anchor], closing=closing * self.previous)
        net = amounts["price"] + amounts["dividends"] - amounts["fees"] + amounts["fx_effect"]
        if money(amounts["opening"] + amounts["cash_flow"] + amounts["asset_flow"] + net - amounts["closing"]):
            raise ValueError("journal_fx_balance_mismatch: check the original journal marks")
        return dict(
            **self.allocation.report(net),
            currency=self.currency, native_currency=self.native, source="user_csv",
            opening_date=self.anchor, opening_rate=str(self.rates[self.anchor]),
            closing_rate=str(self.previous), curve=self.curve, net=float(money(net)),
            **self.returns.summary(),
            **{key: float(money(value)) for key, value in amounts.items()},
        )
