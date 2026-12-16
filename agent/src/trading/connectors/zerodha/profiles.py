"""Built-in Zerodha (Kite Connect) connector profiles.

Paper-only by design: Kite exposes no sandbox and no runtime paper/live
discriminator — an access token reaches the real account whether the profile is
declared ``paper`` or ``live``. Following the Shoonya/Longbridge precedent, this
connector ships read-only paper/live profiles plus a locally simulated
paper-trade profile, and exposes NO live order placement (see ``sdk.place_order``).
"""

from __future__ import annotations

from src.trading.types import READ_CAPABILITIES, TradingProfile

ZERODHA_PROFILES: tuple[TradingProfile, ...] = (
    TradingProfile(
        id="zerodha-paper-sdk",
        connector="zerodha",
        label="Zerodha Paper · KiteConnect (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("instruments.search",),
        readonly=True,
        config={"profile": "paper"},
        notes="Paper reads use the configured broker account, including positions and broker orders. No broker sandbox is selected.",
    ),
    TradingProfile(
        id="zerodha-paper-trade",
        connector="zerodha",
        label="Zerodha Paper · KiteConnect Trade (India)",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("orders.place",),
        readonly=False,
        local_orders=True,
        config={"profile": "paper"},
        notes="Local pending orders only. No matching engine. Account and position reads use the broker account.",
    ),
    TradingProfile(
        id="zerodha-live-sdk-readonly",
        connector="zerodha",
        label="Zerodha Live · KiteConnect Read-Only (India)",
        environment="live",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("instruments.search",),
        readonly=True,
        config={"profile": "live-readonly"},
        notes="Read-only broker account, positions, orders and market data. No live order placement.",
    ),
)
