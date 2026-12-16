"""Built-in Longbridge connector profiles.

Layer A ships read-only paper and live profiles. Because Longbridge exposes no
runtime paper/live discriminator, the paper profile's environment is
operator-declared (config-trust) and order placement is not exposed here.
"""

from __future__ import annotations

from src.trading.types import READ_CAPABILITIES, TradingProfile

LONGBRIDGE_PROFILES: tuple[TradingProfile, ...] = (
    TradingProfile(
        id="longbridge-paper-sdk",
        connector="longbridge",
        label="Longbridge Paper · LongPort OpenAPI",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES,
        readonly=True,
        config={"profile": "paper", "region": "global"},
        notes=(
            "Reads the token-selected HK/SG account, which may be live. "
            "Paper identity is unverified."
        ),
    ),
    TradingProfile(
        id="longbridge-paper-trade",
        connector="longbridge",
        label="Longbridge Paper · Local simulation",
        environment="paper",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES + ("orders.place",),
        readonly=False,
        local_orders=True,
        config={"profile": "paper", "region": "global"},
        notes=(
            "Local pending orders only. No broker submission, cancellation or fills. "
            "Balances and positions are read from the account selected by the token, which may be live."
        ),
    ),
    TradingProfile(
        id="longbridge-live-sdk-readonly",
        connector="longbridge",
        label="Longbridge Live · LongPort OpenAPI Read-Only",
        environment="live",
        transport="broker_sdk",
        capabilities=READ_CAPABILITIES,
        readonly=True,
        config={"profile": "live-readonly", "region": "global"},
        notes="Reads HK/SG balances, stocks and funds. Account mode depends on the token. Orders disabled.",
    ),
)
