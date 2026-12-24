"""Dated A-share price limits shared by backtests and paper trading."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml

CONFIG = yaml.safe_load(
    Path(__file__).with_name("price_limits.yaml").read_text(encoding="utf-8")
)


def board(symbol: str) -> str:
    """Identify the board used for ordinary price limits.

    Args:
        symbol: Security code with an optional exchange suffix.

    Returns:
        A key in CONFIG["boards"].
    """
    code = symbol.partition(".")[0]
    # 689xxx are STAR depositary receipts.
    if code.startswith(("688", "689")):
        return "star"
    if code.startswith(("300", "301", "302")):
        return "chinext"
    # Current Beijing codes are 920xxx; legacy 4xxxxx/8xxxxx codes remain in
    # historical data.
    if len(code) == 6 and code.startswith(("4", "8", "920")):
        return "bse"
    if code in CONFIG["chinext_etfs"]:
        return "chinext_etf"
    if code.startswith(("5", "15", "16", "18")):
        # 506 covers STAR closed-end funds and LOFs. SSE reserved 587 for
        # STAR ETFs on 2026-07-13, ahead of the first listing.
        return "star_etf" if code.startswith(("506", "587", "588", "589")) else "etf"
    return "main"


def tick(symbol: str) -> Decimal:
    """Look up the minimum price increment in yuan.

    Args:
        symbol: Security code with an optional exchange suffix.

    Returns:
        The configured fund or stock tick.
    """
    is_fund = board(symbol) in ("etf", "star_etf", "chinext_etf")
    return Decimal(CONFIG["ticks"]["cn_etf" if is_fund else "cn_stock"])


def daily_limit(
    symbol: str, day: date | None, *, is_st: bool = False
) -> Decimal | None:
    """Look up the daily band, falling back to ordinary rules before ST rules apply.

    Args:
        symbol: Security code with an optional exchange suffix.
        day: Trading date, or None for the latest rules.
        is_st: Whether the security carries a risk warning that day.

    Returns:
        Fraction of the reference price, or None before the first applicable rule.
    """
    ordinary = board(symbol)
    boards = (f"{ordinary}_st", ordinary) if is_st else (ordinary,)
    return next(
        (
            Decimal(row["band"])
            for name in boards
            for row in reversed(CONFIG["boards"].get(name, ()))
            if day is None or row["from"] <= day
        ),
        None,
    )
