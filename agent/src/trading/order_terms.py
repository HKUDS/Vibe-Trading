"""Order terms representable by the adapter, independent of broker permissions."""

from src.trading.crypto_reads import valid_price


def write_profile_error(profile: str, *, paper_only: bool = False) -> dict[str, str] | None:
    """Refuse writes before client construction, even for direct adapter calls.

    Args:
        profile: Resolved SDK profile token, keeping live-readonly distinct from live.
        paper_only: Whether this operation has no authorized live route.

    Returns:
        A refusal, or None to continue through the broker-specific checks.
    """
    if profile not in ("paper", "live"):
        return {"status": "error", "error_code": "readonly_profile",
                "error": "Read-only or invalid trading profile. No action was submitted."}
    if paper_only and profile != "paper":
        return {"status": "error", "error_code": "paper_only",
                "error": "This action is only available in the demo account."}
    return None


def limit_policies(broker: str, environment: str) -> tuple[str, ...]:
    """List explicit limit durations mapped by a connector.

    Args:
        broker: Connector identifier.
        environment: Paper or live profile.

    Returns:
        Supported adapter tokens, empty for unreviewed mappings.
    """
    return {
        "binance": ("gtc", "ioc", "fok"),
        "okx": ("gtc", "ioc", "fok"),
        "etoro": ("ioc",),
        "tiger": ("day", "gtc") if environment == "live" else ("day",),
        "alpaca": ("day", "gtc"),
        "mt5": ("day", "gtc"),
        "futu": ("day",),
    }.get(broker, ())


def order_terms_error(broker: str, environment: str, order_type: str,
                      limit_price: object, time_in_force: str) -> str | None:
    """Reject a change of order semantics before dispatch.

    Args:
        broker: Connector identifier.
        environment: Selected execution environment.
        order_type: Market or limit.
        limit_price: Requested price bound.
        time_in_force: Requested duration.

    Returns:
        Actionable refusal or None to continue the remaining checks.
    """
    kind = str(order_type).strip().lower()
    tif = str(time_in_force).strip().lower()
    policies = limit_policies(broker, environment)
    if kind not in ("market", "limit"):
        return "order_type must be market or limit"
    if kind == "market":
        if limit_price is not None:
            return "Remove limit_price for market orders or choose a limit order"
        # day is the existing default token for markets without a duration field.
        if broker not in ("alpaca", "tiger"):
            policies = ("day",)
    elif not valid_price(limit_price):
        return "Limit orders require a positive finite limit_price"
    if tif not in (policies or ("day",)):
        return f"{broker} {environment} {kind} time_in_force must be one of {', '.join(policies or ('day',))}"
    return None
