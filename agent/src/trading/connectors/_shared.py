"""Shared connector operations without broker or credential access."""

from typing import Any


def safe_call(obj: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    """Call ``obj.name(*args, **kwargs)`` if it exists, retrying without kwargs.

    Args:
        obj: SDK client for a read operation.
        name: Method name.
        *args: Positional filters.
        **kwargs: Optional filters supported by newer SDKs.

    Returns:
        The SDK response or None if the method is unavailable.

    Raises:
        TypeError: If even the call without filters fails with TypeError.
    """
    fn = getattr(obj, name, None)
    if fn is None:
        return None
    try:
        return fn(*args, **kwargs)
    except TypeError:
        try:
            return fn(*args)
        except TypeError:
            return fn()


def cancel_simulated_order(order_id: str, symbol: str | None, *, prefix: str, profile: str) -> dict[str, Any]:
    """Acknowledge only IDs from this paper simulator after its paper-only check.

    Args:
        order_id: Submitted simulator order identifier.
        symbol: Optional instrument.
        prefix: Connector-owned simulator prefix.
        profile: Validated paper profile.

    Returns:
        A local cancellation receipt or an error without contacting a broker.
    """
    clean_id = str(order_id or "").strip()
    if not clean_id:
        return {"status": "error", "error": "order_id is required"}
    if not clean_id.startswith(prefix):
        # The paper profile reads the real account, so a live order's id can
        # arrive here; acknowledging it would report a cancel that never
        # happened while the real order keeps working.
        return {
            "status": "error",
            "error": (
                f"order {clean_id!r} was not issued by this paper simulator, so it "
                "cannot be cancelled here; cancel a real order with the broker"
            ),
        }

    return {
        "status": "ok",
        "order_id": clean_id,
        "symbol": symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None,
        "profile": profile,
        "is_paper": True,
        "cancelled": True,
    }
