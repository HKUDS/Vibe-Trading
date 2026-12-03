"""Built-in Exness Trader API connector profiles.

Read-only by design. The Exness Trader API has no paper environment and no
runtime demo/real discriminator (``AccountSettings`` carries currency,
leverage, trade/account status and execution mode only). The direct-SDK
connector rule requires a structural broker-side discriminator before order
writes can be enabled, and a mandate alone does not satisfy it, so the
connector ships a single read-only profile and its order entry points refuse
every call before any broker request.
"""

from __future__ import annotations

from src.trading.types import READ_CAPABILITIES, TradingProfile

EXNESS_PROFILES: tuple[TradingProfile, ...] = (
    TradingProfile(
        id="exness-live-api-readonly",
        connector="exness",
        label="Exness Live · Trader API Read-Only",
        environment="live",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES,
        readonly=True,
        config={"profile": "live-readonly"},
        notes=(
            "Reads an Exness account through the hosted Trader API (API key + Ed25519 "
            "request signing; no MT5 terminal, any OS). Account, positions, orders, "
            "deals, candles and an M1-candle quote. Forex/metals/crypto CFDs only — "
            "stocks and indices are not offered by the API. No order placement or "
            "cancellation: the API exposes no demo/real discriminator."
        ),
    ),
)
