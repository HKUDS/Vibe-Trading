"""Mandate data model — the immutable bounded-autonomy contract.

Each read creates a frozen snapshot. Live order gates compare a fresh snapshot
with the one used for pre-trade checks before forwarding a request.
See the live-trading SPEC, Mandate §1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

MANDATE_SCHEMA_VERSION = 1


def parse_expiry(raw: str) -> datetime | None:
    """Parse an ISO-8601 UTC ``expires_at`` string into an aware ``datetime``.

    Reject padding and malformed zone markers. Naive values retain the
    historical UTC convention.

    Args:
        raw: The ``ConsentMeta.expires_at`` value.

    Returns:
        A timezone-aware UTC ``datetime``, or ``None`` if unparseable.
    """
    try:
        parsed = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError:
        return None


class InstrumentType(str, Enum):
    """Instrument classes the broker may report or accept.

    ``CFD`` covers margin contracts-for-difference that are not spot forex
    pairs (MT5 metals like XAUUSD, index/energy/crypto CFDs). It has no universe
    asset-class bucket and requires ``"cfd"`` in ``allowed_instruments``.
    ``OPTION`` is representable for classification, but order enforcement
    refuses it until an options-specific risk gate is available.
    """

    EQUITY = "equity"
    ETF = "etf"
    OPTION = "option"
    CRYPTO = "crypto"
    FOREX = "forex"
    CFD = "cfd"


class AssetClass(str, Enum):
    """Universe-level asset class buckets the user may permit."""

    US_EQUITY = "us_equity"
    US_ETF = "us_etf"
    HK_EQUITY = "hk_equity"
    CN_EQUITY = "cn_equity"
    IN_EQUITY = "in_equity"
    CRYPTO = "crypto"
    FOREX = "forex"


@dataclass(frozen=True)
class HardCaps:
    """Layer (a): user-set quantitative ceilings.

    Funding is enforced BROKER-SIDE (Robinhood dedicated agentic account
    balance) and is the absolute ceiling the agent physically cannot exceed;
    it is mirrored here only for defense-in-depth pre-trade math, never as the
    primary guarantee. Every other field is enforced VIBE-SIDE in the gate.

    Attributes:
        account_funding_usd: Ring-fenced balance in the dedicated agentic
            account, USD. BROKER-ENFORCED ceiling; mirrored for local math.
        max_order_notional_usd: Vibe-enforced max single-order notional, USD.
        max_total_exposure_usd: Vibe-enforced cap on aggregate post-trade
            market value of all open positions, USD.
        max_leverage: Vibe-enforced gross leverage multiple. 1.0 == cash-only.
        allowed_instruments: Vibe-enforced whitelist of tradable instrument
            types. Empty == deny all (fail-closed).
        max_trades_per_day: Vibe-enforced count of order placements allowed
            per UTC calendar day. Counter persisted alongside the mandate.
    """

    account_funding_usd: float
    max_order_notional_usd: float
    max_total_exposure_usd: float
    max_leverage: float
    allowed_instruments: tuple[InstrumentType, ...]
    max_trades_per_day: int


@dataclass(frozen=True)
class UniverseConstraint:
    """Layer (b): user-set universe the agent picks symbols WITHIN.

    Orders must match the exact approved symbols as well as structural limits.
    Research discovery does not expand execution permission.

    Attributes:
        asset_classes: Permitted asset-class buckets. Empty == deny all.
        min_market_cap_usd: Market-cap floor, USD. ``None`` == no floor.
        min_avg_daily_volume_usd: Liquidity floor as trailing avg daily dollar
            volume, USD. ``None`` == no floor.
        allowed_symbols: Exact approved order symbols. Empty blocks new orders.
        exclude_symbols: Hard per-symbol denylist (normalized upper-case,
            e.g. ``BTC-USDT`` style for crypto). Takes precedence over every
            other universe rule.
    """

    asset_classes: tuple[AssetClass, ...]
    min_market_cap_usd: float | None
    min_avg_daily_volume_usd: float | None
    exclude_symbols: tuple[str, ...]
    allowed_symbols: tuple[str, ...] = ()


def mandate_symbols(value: object) -> tuple[str, ...]:
    """Normalize an explicit order allowlist without wildcard or alias expansion.

    Args:
        value: JSON array of broker order symbols.

    Returns:
        Unique uppercase symbols in display order.

    Raises:
        ValueError: An entry is missing, ambiguous or not a plain symbol.
    """
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*", item.strip())
        for item in value
    ):
        raise ValueError("Provide universe as a list of exact broker symbols.")
    return tuple(dict.fromkeys(item.strip().upper() for item in value))


@dataclass(frozen=True)
class ConsentMeta:
    """Provenance proving the user (not the agent) authored this mandate.

    Attributes:
        created_at: ISO-8601 UTC timestamp the user committed the mandate.
        consent_token_sha256: Hash of the consent artifact emitted by the
            consent UX section, binding this file to an explicit human approval.
        broker: Broker key, e.g. ``"robinhood"``.
        account_ref: Opaque broker account identifier (NOT credentials).
        expires_at: ISO-8601 UTC timestamp after which the mandate is dead and
            the gate fail-closes until the user re-authorizes. Default lifetime
            30 days from ``created_at`` (configurable per commit). A live
            mandate must not live forever — see §9 decision 2.
    """

    created_at: str
    consent_token_sha256: str
    broker: str
    account_ref: str
    expires_at: str


def consent_current(consent: ConsentMeta, now: datetime) -> bool:
    """Check both boundaries of the authorization window at one instant.

    Args:
        consent: Stored broker consent.
        now: Timezone-aware clock observation.

    Returns:
        True from the creation instant up to but excluding expiry.
    """
    created = parse_expiry(getattr(consent, "created_at", None))
    expires = parse_expiry(getattr(consent, "expires_at", None))
    return created is not None and expires is not None and now.tzinfo is not None and created <= now < expires


@dataclass(frozen=True)
class Mandate:
    """Immutable bounded-autonomy mandate for one live broker channel.

    Loaded read-only at session boot from the user-side protected store. The
    agent loop has no constructor or write path to this object (see §2).

    Attributes:
        schema_version: ``MANDATE_SCHEMA_VERSION`` at write time; gate refuses
            to operate on an unknown future version (fail-closed).
        hard_caps: Layer (a) quantitative ceilings.
        universe: Layer (b) discovery universe.
        consent: Provenance/consent metadata.
        flatten_on_halt: Whether a kill-switch trip should flatten open
            positions (submit closing orders) in addition to cancelling resting
            orders. ``False`` (the default, and the value an old ``mandate.json``
            lacking this field loads as) means cancel-only — the safe default.
            ``True`` is an explicit per-mandate opt-in the user makes at commit.
            Read by ``src.live.runtime.flatten`` on a halt trip (SPEC §7.5 #6
            "optionally, per mandate").
    """

    schema_version: int
    hard_caps: HardCaps
    universe: UniverseConstraint
    consent: ConsentMeta
    flatten_on_halt: bool = False
