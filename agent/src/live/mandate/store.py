"""Read-only mandate loader.

This module exposes exactly ONE public function, :func:`load_mandate`. There is
deliberately NO ``save_mandate`` / ``set_mandate`` here or in any module
importable by the agent loop or registered as a tool — mandate writes happen
only in the consent UX commit path (``src.live.mandate.commit``, owned by a
separate parcel), which is not reachable from ``loop.py`` / ``node.py`` /
any ``BaseTool.execute()``. This mirrors the #142 swarm-config trust template:
the protected file is resolved at boot from a fixed user-side path, never from
caller input, agent tool args, or session ``variables`` (see
the live-trading SPEC §3 trust invariant, Mandate §2).

Loading is fail-closed: a missing file, malformed JSON, or a structurally
invalid record yields ``None`` so the enforcement gate (P5) denies all orders
rather than guessing at an unrecognized contract. ``schema_version`` is parsed
and returned as-is; the gate compares it against
:data:`~src.live.mandate.model.MANDATE_SCHEMA_VERSION` and fail-closes on a
mismatch (so an unknown future version is surfaced at the gate, not silently
coerced here).
"""

from __future__ import annotations

import logging
import math
from datetime import datetime

from src.live.mandate.model import (
    AssetClass,
    ConsentMeta,
    HardCaps,
    InstrumentType,
    Mandate,
    UniverseConstraint,
    mandate_symbols,
)
from src.live.paths import broker_dir
from src.live.state_json import decode_state

logger = logging.getLogger(__name__)

_MANDATE_FILENAME = "mandate.json"


def mandate_absent(broker: str) -> bool:
    """Distinguish a missing mandate from one that failed validation.

    Args:
        broker: Broker key used to locate the committed record.

    Returns:
        True only when there is no directory entry for the mandate.
    """
    try:
        (broker_dir(broker) / _MANDATE_FILENAME).lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def load_mandate(broker: str) -> Mandate | None:
    """Load the committed mandate for ``broker`` from the protected store.

    Reads ``<runtime_root>/live/<broker>/mandate.json`` (written 0600 by the
    consent commit path). Parsing is strict and fail-closed: any absent file,
    unreadable file, malformed JSON, or structurally invalid record returns
    ``None`` so the gate denies. ``expires_at`` and ``schema_version`` are
    carried through verbatim for the gate to evaluate.

    Args:
        broker: Broker key, e.g. ``"robinhood"``.

    Returns:
        The committed :class:`~src.live.mandate.model.Mandate`, or ``None`` when
        no valid mandate is on file.
    """
    path = broker_dir(broker) / _MANDATE_FILENAME
    if not path.is_file():
        return None
    try:
        raw = decode_state(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("live mandate for %s is unreadable/invalid JSON: %s", broker, exc)
        return None
    try:
        mandate = _parse_mandate(raw)
        if mandate.consent.broker != broker.strip().lower():
            logger.warning("live mandate broker mismatch for %s", broker)
            return None
        return mandate
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        logger.warning("live mandate for %s failed structural validation: %s", broker, exc)
        return None


def _parse_mandate(raw: object) -> Mandate:
    """Build a :class:`Mandate` from a decoded JSON object (strict).

    Raises:
        KeyError: A required field is missing.
        TypeError: ``raw`` (or a nested section) is not an object.
        ValueError: An enum value or numeric field cannot be parsed.
    """
    if not isinstance(raw, dict):
        raise TypeError("mandate root must be a JSON object")

    caps = _require_dict(raw["hard_caps"], "hard_caps")
    universe = _require_dict(raw["universe"], "universe")
    consent = _require_dict(raw["consent"], "consent")

    for section, key in (
        (caps, "allowed_instruments"),
        (universe, "asset_classes"),
        (universe, "exclude_symbols"),
    ):
        if not isinstance(section[key], list) or not all(
            isinstance(item, str) and item.strip() for item in section[key]
        ):
            raise ValueError(f"{key} must be a string array")
    for key in ("broker", "account_ref", "consent_token_sha256", "created_at", "expires_at"):
        if not isinstance(consent[key], str):
            raise ValueError(f"{key} must be a string")
    for key in ("created_at", "expires_at"):
        datetime.fromisoformat(consent[key])
    if not isinstance(raw.get("flatten_on_halt", False), bool):
        raise ValueError("flatten_on_halt must be boolean")
    for count in (raw["schema_version"], caps["max_trades_per_day"]):
        if type(count) is not int or count < 0 or not math.isfinite(count):
            raise ValueError("expected a nonnegative integer")

    hard_caps = HardCaps(
        account_funding_usd=_limit(caps["account_funding_usd"]),
        max_order_notional_usd=_limit(caps["max_order_notional_usd"]),
        max_total_exposure_usd=_limit(caps["max_total_exposure_usd"]),
        max_leverage=_limit(caps["max_leverage"]),
        allowed_instruments=tuple(
            InstrumentType(value) for value in caps["allowed_instruments"]
        ),
        max_trades_per_day=caps["max_trades_per_day"],
    )
    universe_constraint = UniverseConstraint(
        asset_classes=tuple(AssetClass(value) for value in universe["asset_classes"]),
        min_market_cap_usd=_opt_float(universe["min_market_cap_usd"]),
        min_avg_daily_volume_usd=_opt_float(universe["min_avg_daily_volume_usd"]),
        allowed_symbols=mandate_symbols(universe.get("allowed_symbols", [])),
        exclude_symbols=tuple(universe["exclude_symbols"]),
    )
    consent_meta = ConsentMeta(
        created_at=consent["created_at"],
        consent_token_sha256=consent["consent_token_sha256"],
        broker=consent["broker"],
        account_ref=consent["account_ref"],
        expires_at=consent["expires_at"],
    )
    return Mandate(
        schema_version=raw["schema_version"],
        hard_caps=hard_caps,
        universe=universe_constraint,
        consent=consent_meta,
        # Optional per-mandate halt-behavior flag (SPEC §7.5 #6). Absent on an
        # old mandate.json → False (cancel-only, the safe default), keeping the
        # read backward-compatible. Read on a halt trip by src.live.runtime.flatten.
        flatten_on_halt=raw.get("flatten_on_halt", False),
    )


def _require_dict(value: object, field: str) -> dict:
    """Return ``value`` as a dict or raise ``TypeError`` naming ``field``."""
    if not isinstance(value, dict):
        raise TypeError(f"mandate field {field!r} must be a JSON object")
    return value


def _opt_float(value: object) -> float | None:
    """Coerce an optional numeric field to ``float | None``."""
    return None if value is None else _limit(value)


def _limit(value: object) -> float:
    """Validate a JSON limit without treating booleans or strings as numbers."""
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("expected a finite nonnegative limit")
    return float(value)
