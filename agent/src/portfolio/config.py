"""Editable, credential-free settings for the portfolio dashboard."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src.config.paths import get_runtime_root
from src.research_lab.provenance import evidence_json
from src.portfolio.compatibility import profile_compatibility
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
from src.portfolio.imports import PortfolioImportStore
from src.portfolio.iso4217 import is_iso_currency
from src.trading.connections import (
    ConnectionStore,
    is_portfolio_connection_profile,
)
from src.trading.profiles import list_profiles, profile_by_id
from src.trading.types import TradingProfile

CONFIG_FILENAME = "portfolio.json"
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")


@dataclass(frozen=True)
class PortfolioSource:
    """One selected read-only connection or imported holdings source."""

    connection_id: str
    label: str
    enabled: bool = True
    order: int = 0
    include_cash: bool = True
    source_kind: str = "connection"

    @property
    def id(self) -> str:
        """Return the source identity used by snapshots and refresh progress.

        Returns:
            The underlying local connection id.
        """
        return self.connection_id

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable copy of this source.

        Returns:
            A plain dict with the same fields as the dataclass.
        """
        return asdict(self)


@dataclass(frozen=True)
class PortfolioSettings:
    """Portfolio display preferences and selected read-only sources."""

    display_currency: str = "USD"
    sources: tuple[PortfolioSource, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable copy of these settings.

        Returns:
            A dict with ``display_currency`` and a list of source dicts.
        """
        return {
            "display_currency": self.display_currency,
            "sources": [source.to_dict() for source in self.sources],
        }


def eligible_profiles() -> list[TradingProfile]:
    """Return profiles that are structurally safe for portfolio reads.

    Eligibility is decided by
    :func:`src.trading.connections.is_portfolio_connection_profile` so the
    settings gate and source catalog share the same rule: a profile
    needs isolated reads, a supported valuation basis, read-only access and both ``account.read``
    and ``positions.read``. A profile that merely advertises remote tool
    discovery (``mcp.read.discovery``) cannot serve either read, so selecting
    it would produce a source that always fails to refresh.

    Returns:
        Eligible profiles sorted by connector, environment and label.
    """
    return sorted(
        (profile for profile in list_profiles() if is_portfolio_connection_profile(profile)),
        key=lambda profile: (profile.connector, profile.environment, profile.label),
    )


def source_catalog(
    settings: PortfolioSettings,
    connection_store: ConnectionStore | None = None,
    import_store: PortfolioImportStore | None = None,
) -> list[dict[str, Any]]:
    """Describe configured local connections without exposing secret values.

    Args:
        settings: The currently persisted portfolio settings.
        connection_store: Local connection registry; a default store is used
            when omitted.

    Returns:
        One row per registered local connection, each carrying the public
        connection fields plus ``selected`` and ``source_id``.
    """
    store = connection_store or ConnectionStore()
    selected = {source.connection_id: source for source in settings.sources}
    rows = []
    for connection in store.public_list():
        source = selected.get(connection["id"])
        profile = profile_by_id(connection["profile_id"])
        if not is_portfolio_connection_profile(profile) and not (source and (profile.paper_reads_unverified or profile.margin_limits_only)):
            continue
        rows.append(
            {
                **connection,
                "connection_id": connection["id"],
                "selected": source is not None,
                "source_id": source.id if source is not None else None,
                "portfolio_compatibility": profile_compatibility(profile),
            }
        )
    for imported in (import_store or PortfolioImportStore()).list():
        source = selected.get(imported["id"])
        rows.append({
            **imported, "connection_id": imported["id"], "connector": "extraetf",
            "profile_id": "", "environment": "import", "transport": "file_import",
            "readonly": True, "capabilities": [], "supports_reconnect": False,
            "credential_fields": [], "credential_status": {}, "credentials_configured": True,
            "notes": "Holdings export only; no account cash, no live quotes, no execution.",
            "selected": source is not None, "source_id": source.id if source else None,
            "portfolio_compatibility": None,
        })
    return rows


class InvalidPortfolioScope(ValueError):
    """The selected accounts or cash scope cannot be interpreted safely."""


def validate_scope_flags(sources: list[dict[str, Any]]) -> None:
    """Check all switches before migrating legacy sources or opening imports.

    Args:
        sources: Raw portfolio settings rows.

    Raises:
        InvalidPortfolioScope: A switch is not a JSON boolean.
    """
    for source in sources:
        if not isinstance(source, dict):
            raise InvalidPortfolioScope("Each portfolio source must be an object in portfolio.json.")
        for field in ("enabled", "include_cash"):
            if type(source.get(field, True)) is not bool:
                raise InvalidPortfolioScope(f"Set {field} in portfolio.json to true or false without quotes.")


class _MixedFundsError(ValueError):
    """An existing mixed selection can be edited but cannot be saved."""


def parse_settings(
    payload: dict[str, Any],
    connection_store: ConnectionStore | None = None,
    import_store: PortfolioImportStore | None = None,
    *,
    loading: bool = False,
) -> PortfolioSettings:
    """Validate untrusted Web settings against the local connection registry.

    Args:
        loading: Keep ambiguous Paper and margin-only sources disabled on load.
        payload: Raw settings dict from the Web UI, CLI or a settings file.
        connection_store: Local connection registry; a default store is used
            when omitted.

    Returns:
        Validated, order-normalized settings.

    Raises:
        ValueError: If the display currency, the source list, a connection id,
            a label, or a referenced profile's eligibility is invalid.
    """
    store = connection_store or ConnectionStore()
    currency = str(payload.get("display_currency") or "USD").strip().upper()
    if not is_iso_currency(currency):
        raise ValueError(f"display_currency is not a valid ISO-4217 code: {currency}")
    if currency not in DISPLAY_RATE_CURRENCIES:
        supported = ", ".join(sorted(DISPLAY_RATE_CURRENCIES))
        raise ValueError(
            f"display_currency {currency} has no production FX rate; choose one of: {supported}"
        )

    raw_sources = payload.get("sources")
    if not isinstance(raw_sources, list):
        raise ValueError("sources must be a list")
    if len(raw_sources) > 50:
        raise ValueError("at most 50 portfolio sources are allowed")

    validate_scope_flags(raw_sources)
    seen_ids: set[str] = set()
    environments: set[str] = set()
    imported_portfolios: set[str] = set()
    sources: list[PortfolioSource] = []
    for index, raw in enumerate(raw_sources):
        connection_id = str(raw.get("connection_id") or raw.get("id") or "").strip().lower()
        if not _SOURCE_ID_RE.fullmatch(connection_id):
            raise ValueError(f"invalid portfolio connection id: {connection_id or '?'}")
        source_kind = raw.get("source_kind", "connection")
        if source_kind not in {"connection", "extraetf"}:
            raise ValueError("unknown portfolio source_kind")
        if source_kind == "extraetf":
            imported = (import_store or PortfolioImportStore()).get(connection_id)
            if connection_id in seen_ids:
                raise ValueError("portfolio source ids must be unique")
            if raw.get("enabled", True):
                environments.add("import")
                groups = {row["portfolio_id"] for row in imported["positions"]}
                if groups & imported_portfolios:
                    raise ValueError("selected extraETF exports contain overlapping Portfolio IDs; replace the older source")
                imported_portfolios.update(groups)
            label = str(raw.get("label") or imported["label"]).strip()
            if not label or len(label) > 80 or any(ord(c) < 32 for c in label):
                raise ValueError("portfolio source labels must contain 1 to 80 printable characters")
            seen_ids.add(connection_id)
            sources.append(PortfolioSource(connection_id, label, raw.get("enabled", True),
                                           int(raw.get("order", index)), False, "extraetf"))
            continue
        legacy_profile_id = str(raw.get("profile_id") or "").strip().lower()
        if legacy_profile_id:
            legacy_profile = profile_by_id(legacy_profile_id)
            connection = store.ensure(
                connection_id,
                legacy_profile.id,
                str(raw.get("label") or legacy_profile.label),
            )
        else:
            connection = store.get(connection_id)
        profile = profile_by_id(connection.profile_id)
        enabled = raw.get("enabled", True)
        if profile.readonly and profile.paper_reads_unverified:
            if enabled and not loading:
                raise ValueError(
                    f"{connection_id} may read real balances. Use a live read-only connection "
                    "for real holdings or an isolated Paper account for simulation."
                )
            enabled = False
        elif profile.readonly and profile.margin_limits_only:
            if enabled and not loading:
                raise ValueError(
                    f"{connection_id} is not eligible for Portfolio. The broker reports margin limits "
                    "without reconciled account equity. "
                    "Use the separate broker reads or import a holdings export instead."
                )
            enabled = False
        elif profile not in eligible_profiles():
            raise ValueError(f"connection is not eligible for read-only portfolios: {connection_id}")
        if connection_id in seen_ids:
            raise ValueError("portfolio connection ids must be unique")
        label = str(raw.get("label") or connection.label).strip()
        if not label or len(label) > 80 or any(ord(character) < 32 for character in label):
            raise ValueError("portfolio source labels must contain 1 to 80 printable characters")
        seen_ids.add(connection_id)
        if enabled:
            environments.add(profile.environment)
        sources.append(
            PortfolioSource(
                connection_id=connection_id,
                label=label,
                enabled=enabled,
                order=int(raw.get("order", index)),
                include_cash=raw.get("include_cash", True),
            )
        )
    if not loading and "paper" in environments and len(environments) > 1:
        raise _MixedFundsError("Select Paper or live/imported accounts separately before saving.")
    return PortfolioSettings(
        display_currency=currency,
        sources=tuple(sorted(sources, key=lambda item: (item.order, item.id))),
    )


class PortfolioSettingsStore:
    """Owner-only JSON store containing no broker credentials."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        connection_store: ConnectionStore | None = None,
    ) -> None:
        """Bind the store to a settings file and its connection registry.

        Args:
            path: Settings file path. Defaults to ``portfolio.json`` under the
                runtime root (``~/.vibe-trading``).
            connection_store: Local connection registry. When omitted, one is
                created next to ``path`` so tests stay isolated from the
                user's real registry.
        """
        self.path = path or (get_runtime_root() / CONFIG_FILENAME)
        connection_path = self.path.with_name("connections.json") if path is not None else None
        self.connection_store = connection_store or ConnectionStore(connection_path)
        self.import_store = PortfolioImportStore(self.path.parent / "portfolio" / "imports.sqlite3")

    def load(self) -> PortfolioSettings:
        """Read persisted settings, creating an empty file on first use.

        Returns:
            The validated settings currently on disk.

        Raises:
            ValueError: If the file is unreadable, is not a JSON object, or
                fails validation.
        """
        if self.path.exists():
            try:
                payload = evidence_json(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError) as exc:
                raise ValueError(f"invalid portfolio settings: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError("invalid portfolio settings: root must be an object")
            settings = parse_settings(payload, self.connection_store, self.import_store, loading=True)
            if any("profile_id" in source for source in payload.get("sources", [])):
                try:
                    self.save(settings)
                except _MixedFundsError:
                    # Keep the original file until the owner chooses a scope.
                    return settings
            return settings

        settings = PortfolioSettings()
        self.save(settings)
        return settings

    def save(self, settings: PortfolioSettings | dict[str, Any]) -> PortfolioSettings:
        """Validate and atomically persist settings with owner-only permissions.

        Args:
            settings: Settings object or raw dict to validate and store.

        Returns:
            The validated settings that were written.

        Raises:
            ValueError: If validation fails; nothing is written in that case.
        """
        validated = (
            parse_settings(settings, self.connection_store, self.import_store)
            if isinstance(settings, dict)
            else parse_settings(settings.to_dict(), self.connection_store, self.import_store)
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".portfolio-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(validated.to_dict(), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            with self.connection_store._locked():
                os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return validated
