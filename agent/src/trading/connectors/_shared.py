"""Shared local connector operations without broker network access."""

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path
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


SIMULATED_ORDER_PREFIX = "PAPER-"


def cancel_simulated_order(order_id: str, symbol: str | None, *, profile: str) -> dict[str, Any]:
    """Acknowledge only IDs from this paper simulator after its paper-only check.

    Args:
        order_id: Submitted simulator order identifier.
        symbol: Optional instrument.
        profile: Validated paper profile.

    Returns:
        A local cancellation receipt or an error without contacting a broker.
    """
    clean_id = str(order_id or "").strip()
    if not clean_id:
        return {"status": "error", "error": "order_id is required"}
    if not clean_id.startswith(SIMULATED_ORDER_PREFIX):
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


READ_ONLY_GUARD = "read_only_no_runtime_discriminator"


def read_only_refusal(config: Any, message: str, **extra: Any) -> dict[str, Any]:
    """Build a refusal after a read-only connector has checked its environment.

    Args:
        config: Connector settings identifying the profile.
        message: Broker-specific refusal.
        **extra: Display fields for the rejected request.

    Returns:
        Error details without contacting the broker.
    """
    return {
        **{key: value for key, value in extra.items() if value is not None},
        "status": "error",
        "error": message,
        "profile": config.profile,
        "paper_guard": READ_ONLY_GUARD,
    }


def save_private_config(path: Path, config: Any) -> Path:
    """Publish a complete, owner-only broker configuration atomically.

    Args:
        path: Broker configuration file.
        config: Broker settings dataclass or selected fields.

    Returns:
        The published path.

    Raises:
        OSError: If creating, syncing or replacing the file fails.
    """
    payload = json.dumps(config if isinstance(config, dict) else asdict(config), indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def broker_float(value: Any, default: float = 0.0) -> float:
    """Convert an optional broker field to a number.

    Args:
        value: Broker response cell.
        default: Value for absent or non-numeric fields.

    Returns:
        Parsed float or the supplied default.
    """
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
