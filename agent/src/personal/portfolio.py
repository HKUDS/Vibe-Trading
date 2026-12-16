"""Eligibility for optional, post-close Shadow opening reconciliation."""

from decimal import Decimal, InvalidOperation

from src.portfolio.cash import cash_breakdown
from src.portfolio.changes import positions_belong_to, reconciled_positions
from src.portfolio.compatibility import reconciled_account_value


def _reconciliation_error(account: dict, positions: list[dict], fx: dict | None) -> str | None:
    """Check provenance and settled cash before comparing a journal.

    Args:
        account: One account from a visible, persisted Portfolio snapshot.
        positions: The selected source's positions from that same snapshot.
        fx: Currency observation used for this valuation.

    Returns:
        A reason for refusal, or None when journal matching can proceed.
    """
    if account.get("status") != "ok":
        return "refresh_selected_portfolio_source"
    if (account.get("environment") != "live" or account.get("read_origin") != "connector"
            or account.get("source_kind") != "connection" or not account.get("source_id")
            or not account.get("binding_key") or not account.get("profile_id")
            or not account.get("observed_account_key")):
        return "live_portfolio_connection_required"
    if (account.get("include_cash") is not True or account.get("valuation_basis")
            or account.get("unpriced_position_count") != 0 or account.get("unpriced_or_other_usd") != 0
            or not reconciled_account_value(account)):
        return "unresolved_portfolio_assets"
    balances = account.get("balance_details")
    if not isinstance(balances, list) or len(balances) != 1 or not isinstance(balances[0], dict):
        return "portfolio_cash_not_verifiable"
    infos = balances[0].get("cash_infos")
    if not isinstance(infos, list) or len(infos) != 1 or not isinstance(infos[0], dict):
        return "portfolio_cash_not_verifiable"
    cash = infos[0]
    unit = cash.get("currency")
    if unit not in ("USD", "HKD", "CNY"):
        return "portfolio_cash_not_verifiable"
    if any(cash.get(key) != 0 for key in ("frozen_cash", "settling_cash")):
        return "portfolio_unsettled_balance"
    reported = account.get("reported_cash")
    if not isinstance(reported, dict) or set(reported) != {unit}:
        return "portfolio_cash_not_verifiable"
    try:
        amount = Decimal(str(cash.get("available_cash")))
        if not amount.is_finite() or amount < 0 or amount != Decimal(str(reported[unit])):
            return "portfolio_cash_not_verifiable"
    except InvalidOperation:
        return "portfolio_cash_not_verifiable"
    if not isinstance(fx, dict) or not cash_breakdown(account["cash_usd"], "USD", (account, fx)):
        return "portfolio_cash_not_verifiable"
    if not positions_belong_to(account, positions):
        return "portfolio_instrument_mismatch"
    if not reconciled_positions(account, positions, fx.get("rates")):
        return "unresolved_portfolio_assets"
    return None


def opening_positions(account: dict, lots: list[dict], fx: dict | None) -> dict[str, Decimal]:
    """Validate an independent account and map its holdings to Shadow symbols.

    Args:
        account: Selected live account in the saved snapshot.
        lots: Its position rows from the same snapshot.
        fx: Currency observation used at capture.

    Returns:
        Native units by canonical Paper symbol.

    Raises:
        ValueError: The source, marks, cash or instrument identities cannot be verified.
    """
    if reason := _reconciliation_error(account, lots, fx):
        raise ValueError(reason)
    from src.paper.prices import _CURRENCIES, normalize
    from src.portfolio.normalization import listing_symbol

    unit = account["balance_details"][0]["cash_infos"][0]["currency"]
    positions = {}
    for lot in lots:
        if lot.get("currency") != unit or lot.get("asset_type") not in ("stock", "etf"):
            raise ValueError("unresolved_portfolio_assets")
        symbol = listing_symbol(lot)
        if not symbol:
            raise ValueError("portfolio_instrument_mismatch")
        code, venue = normalize(symbol)
        if _CURRENCIES[venue] != unit or code in positions:
            raise ValueError("portfolio_instrument_mismatch")
        positions[code] = Decimal(str(lot["quantity"]))
    return positions


def can_reconcile_shadow(account: dict, lots: list[dict], fx: dict | None) -> bool:
    """Check whether a snapshot can be offered for journal comparison.

    Args:
        account: Selected account in the saved snapshot.
        lots: Its position rows.
        fx: Currency observation used at capture.

    Returns:
        Whether the account is eligible before a journal is selected.
    """
    try:
        opening_positions(account, lots, fx)
    except ValueError:
        return False
    return True
