"""Built-in Shoonya (Finvasia) connector profiles.

Paper-only by design: Shoonya exposes no sandbox and no runtime paper/live
discriminator — the TOTP login reaches the same real account whether the
profile is declared ``paper`` or ``live``. Following the Longbridge precedent,
this connector ships read-only paper/live profiles plus a locally simulated
paper-trade profile, and exposes NO live order placement. The connector's
order path is structurally capped at paper (see ``sdk.place_order``).
"""

from __future__ import annotations

from src.trading.types import READ_CAPABILITIES, TradingProfile

SHOONYA_PROFILES: tuple[TradingProfile, ...] = (
    TradingProfile(
        id="shoonya-paper-sdk",
        connector="shoonya",
        label="Shoonya Paper · NorenApi (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("instruments.search",),
        readonly=True,
        config={"profile": "paper"},
        notes="Paper reads use the configured broker account, including positions and broker orders. No broker sandbox is selected.",
    ),
    TradingProfile(
        id="shoonya-paper-trade",
        connector="shoonya",
        label="Shoonya Paper · NorenApi Trade (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("orders.place",),
        readonly=False,
        local_orders=True,
        config={"profile": "paper"},
        notes="Local pending orders only. No matching engine. Account and position reads use the broker account.",
    ),
    TradingProfile(
        id="shoonya-live-sdk-readonly",
        connector="shoonya",
        label="Shoonya Live · NorenApi Read-Only (India)",
        environment="live",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("instruments.search",),
        readonly=True,
        config={"profile": "live-readonly"},
        notes="Read-only broker account, positions, orders and market data. No live order placement.",
    ),
)
