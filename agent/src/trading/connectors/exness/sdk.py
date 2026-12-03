"""Exness connector facade — the module ``service._sdk_module("exness")`` imports.

Re-exports the duck-typed ``broker_sdk`` read surface from the split
implementation modules. Tests inject one seam — ``_client.set_client_factory``
— and the whole connector runs against a fake transport.

Order entry is structurally refused: the Exness Trader API has no paper
environment and no runtime demo/real discriminator, so ``place_order`` and
``cancel_order`` raise before any config load or network request.
"""

from __future__ import annotations

from typing import Any

from src.trading.connectors.exness._client import (
    CONFIG_FILENAME,
    GUARD_MARKER,
    PROFILE_ENVIRONMENTS,
    ExnessAPIError,
    ExnessConfig,
    ExnessConfigError,
    _OVERRIDE_KEYS,
    build_config,
    config_path,
    credential_source,
    load_config,
    public_config,
    save_config,
)
from src.trading.connectors.exness.reads import (
    check_status,
    get_account_snapshot,
    get_historical_bars,
    get_open_orders,
    get_positions,
    get_quote,
    search_instruments,
)

_ORDER_REFUSED = (
    "Exness order placement and cancellation are disabled: the Trader API exposes no "
    "demo/real discriminator, so no request-time check can tell a demo account from real money."
)


def place_order(*args: Any, config: ExnessConfig | None = None, **kwargs: Any) -> dict[str, Any]:
    """Refuse every order before any network operation."""
    raise ExnessAPIError(_ORDER_REFUSED)


def cancel_order(*args: Any, config: ExnessConfig | None = None, **kwargs: Any) -> dict[str, Any]:
    """Refuse cancellation before any network operation.

    A cancel is refused too, not routed to a pending-order DELETE: without a
    demo/real discriminator no write is enabled, and a cancel must never fall
    through to closing a position that shares the id.
    """
    raise ExnessAPIError(_ORDER_REFUSED)


__all__ = [
    "CONFIG_FILENAME",
    "GUARD_MARKER",
    "PROFILE_ENVIRONMENTS",
    "ExnessAPIError",
    "ExnessConfig",
    "ExnessConfigError",
    "_OVERRIDE_KEYS",
    "build_config",
    "config_path",
    "credential_source",
    "load_config",
    "public_config",
    "save_config",
    "cancel_order",
    "place_order",
    "check_status",
    "get_account_snapshot",
    "get_historical_bars",
    "get_open_orders",
    "get_positions",
    "get_quote",
    "search_instruments",
]
