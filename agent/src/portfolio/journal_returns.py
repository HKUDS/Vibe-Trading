"""Time-weighted return chains for reconciled journal balances."""

from decimal import Decimal

from src.paper.fees import money


def session_amounts(day, opening, closing, terms):
    """Reconcile a session before serializing unrounded contribution amounts.

    Args:
        day: Closing date.
        opening: Pre-transfer value at the previous rate.
        closing: Current marked value at the closing rate.
        terms: Signed transfers and gains, with fees as a positive expense.

    Returns:
        Opening, flows and net result separated from transfers.

    Raises:
        ValueError: The amounts do not explain the closing value to the cent.
    """
    flow = terms["cash_flow"] + terms["asset_flow"]
    net = terms["price"] + terms["dividends"] - terms["fees"] + terms.get("fx_effect", 0)
    if money(opening + flow + net - closing):
        raise ValueError(f"journal_balance_mismatch: {day}")
    return dict(opening=float(opening), nav=float(closing), flow=float(flow), net=float(net),
                **{key: float(value) for key, value in terms.items()})


class JournalReturns:
    """Keep separate return chains on either side of a zero-capital interval."""

    def __init__(self):
        self._periods = []
        self._gaps = 0
        self._wealth = self._peak = Decimal(1)
        self._drawdown = Decimal(0)

    def append(self, day, capital, nav, *, dividend_credit=Decimal(0)):
        """Link one close after applying opening transfers.

        Args:
            day: Session date in ascending order.
            capital: Previous close plus signed transfers in report currency.
            nav: Reconciled closing value in the same currency.
            dividend_credit: Verified net dividend cash on an otherwise empty
                account, translated at the closing rate. No return is implied.

        Returns:
            Cumulative return until a gap or a fresh deposit after a total loss.

        Raises:
            ValueError: Negative capital or an unexplained balance without capital.
        """
        if capital < 0 or nav < 0 or (not capital and nav != dividend_credit):
            raise ValueError(f"journal_nonpositive_capital: {day}")
        # A funded close of zero records a full loss. Even an immediate
        # deposit starts a new chain, without inventing an unfunded session.
        if not self._periods or self._periods[-1]["funded"] != bool(capital) or not self._wealth:
            self._periods.append(dict(start=day, funded=bool(capital), sessions=0))
            self._wealth = self._peak = Decimal(1)
            self._drawdown = Decimal(0)
        period = self._periods[-1]
        period["end"] = day
        period["sessions"] += 1
        if not capital:
            self._gaps += 1
            return None
        self._wealth *= nav / capital
        self._peak = max(self._peak, self._wealth)
        self._drawdown = min(self._drawdown, self._wealth / self._peak - 1)
        period.update(twr=float(self._wealth - 1), max_drawdown=float(self._drawdown))
        return None if len(self._periods) > 1 else period["twr"]

    @property
    def current_drawdown(self) -> float:
        """Return the drawdown from the high in the current funded period."""
        return float(self._wealth / self._peak - 1)

    def summary(self, *, include_periods=False):
        """Expose the full chain or the independently measurable intervals.

        Args:
            include_periods: Include the continuous side of a paired comparison.

        Returns:
            Return and drawdown, with dated periods when capital was absent.
        """
        if self._gaps or len(self._periods) > 1:
            return dict(twr=None, max_drawdown=None, zero_capital_sessions=self._gaps,
                        return_periods=self._periods)
        result = dict(twr=float(self._wealth - 1), max_drawdown=float(self._drawdown))
        if include_periods:
            result["return_periods"] = self._periods
        return result
