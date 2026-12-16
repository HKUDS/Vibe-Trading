"""Built-in Dhan connector profiles.

The shared quote and history entry points take a numeric NSE equity security ID.

Paper-only by design: Dhan exposes no sandbox and no runtime paper/live
discriminator — a single Access Token reads the same account whether the
profile is declared ``paper`` or ``live``. Following the Longbridge precedent,
this connector therefore ships read-only paper/live profiles plus a locally
simulated paper-trade profile, and exposes NO live order placement. Paper vs
live is operator-declared (config-trust); the connector's order path is
structurally capped at paper (see ``sdk.place_order``).
"""

from __future__ import annotations

from src.trading.types import READ_CAPABILITIES, TradingProfile

_READS = READ_CAPABILITIES + ("instruments.search",)

DHAN_PROFILES: tuple[TradingProfile, ...] = (
    TradingProfile(
        id="dhan-paper-sdk",
        connector="dhan",
        label="Dhan Paper · dhanhq (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=_READS,
        readonly=True,
        config={"profile": "paper"},
        notes=(
            "Reads the configured account, including day positions and broker orders. "
            "Paper and live reads share credentials. Use numeric NSE equity IDs for quotes and history."
        ),
    ),
    TradingProfile(
        id="dhan-paper-trade",
        connector="dhan",
        label="Dhan Paper · dhanhq Trade (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=_READS + ("orders.place",),
        readonly=False,
        local_orders=True,
        config={"profile": "paper"},
        notes="Local pending orders only. No matching engine. Account and position reads use the broker account.",
    ),
    TradingProfile(
        id="dhan-live-sdk-readonly",
        connector="dhan",
        label="Dhan Live · dhanhq Read-Only (India)",
        environment="live",
        transport="broker_sdk",
        capabilities=_READS,
        readonly=True,
        config={"profile": "live-readonly"},
        notes=(
            "Read-only account, day positions and broker orders. Use numeric NSE equity IDs for "
            "quotes and history. Day positions exclude the separate holdings book."
        ),
    ),
)
