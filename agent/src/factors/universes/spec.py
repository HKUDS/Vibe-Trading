"""The shape of one bench universe and of the inputs it can attach.

Kept free of any universe so the per-universe modules and the registry can
both import it without a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

PanelLoader = Callable[[str, str], dict[str, Any]]
"""``load(start, end)`` for ``YYYY-MM-DD`` bounds -> wide panel dict."""

ColumnAttach = Callable[[dict, dict, list[str], str, str], dict]
"""``attach(enriched, panel, columns, start, end)`` -> enriched panel."""

SectorAttach = Callable[[dict, dict, str, str], dict]
"""``attach(enriched, panel, start, end)`` -> enriched panel."""


@dataclass(frozen=True)
class ColumnSource:
    """A provider that serves one family of prefixed panel columns.

    A universe lists the sources it carries; a universe that brings its own
    fundamentals lists its own ``fund:`` source instead of adding a flag.

    Attributes:
        prefix: Column prefix served, e.g. ``"fund:"`` or ``"val:"``.
        provider: Human-readable provider, used in exclusion messages.
        attach: Adds the requested columns to a copy of the panel.
    """

    prefix: str
    provider: str
    attach: ColumnAttach


@dataclass(frozen=True)
class BenchUniverse:
    """One benchmark universe: identity, readiness, data and enrichment.

    Attributes:
        key: Wire name accepted by the tool, REST API and CLI.
        label: Display name used in user-facing messages.
        metadata_tag: Factor-metadata universe the panel represents; the
            ``alpha list`` alias maps ``key`` to it.
        readiness: Configuration-only check returning the ``/alpha/readiness``
            row (``ready``, ``reason`` and optional ``description``). Never
            loads data.
        load: Panel loader. ``None`` marks a single-asset universe, which is
            listed so it can be rejected explicitly but never benched.
        column_sources: Prefixed column families this universe can attach.
        sector_attach: Attaches a ``sector`` frame when a selected alpha
            requires one and the loader did not provide it.
    """

    key: str
    label: str
    metadata_tag: str
    readiness: Callable[[], dict[str, Any]]
    load: PanelLoader | None = None
    column_sources: tuple[ColumnSource, ...] = field(default_factory=tuple)
    sector_attach: SectorAttach | None = None

    @property
    def single_asset(self) -> bool:
        """Whether the universe has no cross-section to bench.

        Returns:
            True when no panel loader is declared.
        """
        return self.load is None

    def serves(self, prefix: str) -> bool:
        """Return whether a source for ``prefix`` columns is attached.

        Args:
            prefix: Column prefix such as ``"fund:"``.

        Returns:
            True when one of ``column_sources`` serves the prefix.
        """
        return any(source.prefix == prefix for source in self.column_sources)

    def cache_key(self, start: str, end: str) -> str:
        """Return the panel-cache file stem for this universe and window.

        A universe whose roster must be part of the cache identity overrides
        this in a subclass.

        Args:
            start: Period start (``YYYY-MM-DD``).
            end: Period end (``YYYY-MM-DD``).

        Returns:
            The file stem, without the ``.pkl`` suffix.
        """
        return f"{self.key}_{start}_{end}"
