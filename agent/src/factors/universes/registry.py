"""The bench-universe registry: the one table every surface reads.

The tool, REST routes, CLI, bench runners and compare runner derive their
universe lists, aliases, readiness rows and messages from
:data:`BENCH_UNIVERSES`. Adding a universe is one module with a
:class:`BenchUniverse` plus one entry here.

Data a universe carries is declared on its entry (``column_sources`` and
``sector_attach``), so the split, validate and enrich steps cannot drift
apart: all three read :meth:`BenchUniverse.serves`.
"""

from __future__ import annotations

from typing import Any

from src.factors.universes import csi300, nifty100, sp500
from src.factors.universes.spec import BenchUniverse

BTC_USDT = BenchUniverse(
    key="btc-usdt",
    label="BTC-USDT",
    metadata_tag="crypto",
    readiness=lambda: {"ready": False, "reason": "single_asset"},
)

#: Every benchmark universe in display order. A plain dict so tests can swap
#: an entry with ``monkeypatch.setitem``.
BENCH_UNIVERSES: dict[str, BenchUniverse] = {
    universe.key: universe
    for universe in (csi300.UNIVERSE, sp500.UNIVERSE, nifty100.UNIVERSE, BTC_USDT)
}

DEFAULT_BENCH_UNIVERSE = csi300.UNIVERSE.key

#: An alpha declaring a column under this prefix is excluded, with disclosure,
#: on a universe with no source for it. Other prefixes (``val:``) are kept and
#: SkipAlpha at compute time on missing columns.
FUNDAMENTAL_PREFIX = "fund:"


def panel_universe_keys() -> list[str]:
    """Return the keys of universes with a cross-section, in display order.

    Returns:
        Keys accepted by the panel loader, the tool and the CLI.
    """
    return [key for key, universe in BENCH_UNIVERSES.items() if not universe.single_asset]


def single_asset_keys() -> list[str]:
    """Return the keys listed only so they can be rejected explicitly.

    Returns:
        Single-asset universe keys, in display order.
    """
    return [key for key, universe in BENCH_UNIVERSES.items() if universe.single_asset]


def metadata_aliases() -> dict[str, str]:
    """Map every benchmark key to the factor-metadata universe it represents.

    Returns:
        ``{key: metadata_tag}`` for ``alpha list --universe`` and ``/alpha/list``.
    """
    return {key: universe.metadata_tag for key, universe in BENCH_UNIVERSES.items()}


def readiness_map() -> dict[str, dict[str, Any]]:
    """Return the configuration-only readiness row of every universe.

    Returns:
        ``{key: {"ready", "reason", ...}}`` in display order. No data is loaded.
    """
    return {key: universe.readiness() for key, universe in BENCH_UNIVERSES.items()}


def get_panel_universe(key: str) -> BenchUniverse:
    """Resolve a key to a universe that can be benched.

    Args:
        key: Requested universe key.

    Returns:
        The registry entry.

    Raises:
        ValueError: The key names a single-asset universe or is unknown.
    """
    universe = BENCH_UNIVERSES.get(key)
    if universe is not None and universe.single_asset:
        raise ValueError(
            f"{key} is single-asset; cross-sectional IC needs >=2 instruments. "
            f"Supported bench universes: {', '.join(panel_universe_keys())}."
        )
    if universe is None:
        raise ValueError(
            f"universe {key!r} not recognized; expected one of {sorted(panel_universe_keys())}"
        )
    return universe


def _serves(key: str, prefix: str) -> bool:
    """Whether ``key`` names a universe that serves ``prefix`` columns; unknown keys serve none."""
    universe = BENCH_UNIVERSES.get(key)
    return universe is not None and universe.serves(prefix)


def _fundamental_universes() -> list[BenchUniverse]:
    return [universe for universe in BENCH_UNIVERSES.values() if universe.serves(FUNDAMENTAL_PREFIX)]


def _fundamental_provider() -> str:
    providers = dict.fromkeys(
        source.provider
        for universe in _fundamental_universes()
        for source in universe.column_sources
        if source.prefix == FUNDAMENTAL_PREFIX
    )
    return " / ".join(providers)


def _fundamental_labels() -> str:
    return " or ".join(universe.label for universe in _fundamental_universes())


def fundamental_keys() -> list[str]:
    """Return the keys of universes that serve ``fund:*`` columns.

    Returns:
        Keys, in display order.
    """
    return [universe.key for universe in _fundamental_universes()]


def fundamental_source_note() -> str:
    """Return ``"<provider> (<keys>)"``, e.g. ``"SEC US filings (sp500)"``.

    Returns:
        The note used in exclusion reasons and logs.
    """
    return f"{_fundamental_provider()} ({', '.join(fundamental_keys())})"


def fundamental_requirement_error() -> str:
    """Return the error raised when ``fund:*`` inputs reach a universe without them.

    Returns:
        The message.
    """
    return (
        f"Fundamental factor evaluation currently uses {_fundamental_provider()}. "
        f"Choose the {_fundamental_labels()} universe."
    )


def fundamental_exclusion_error(n_excluded: int, key: str) -> str:
    """Return the error for a selection whose alphas were all excluded.

    Args:
        n_excluded: How many alphas were excluded.
        key: The requested universe key.

    Returns:
        The message.
    """
    return (
        f"all {n_excluded} selected alphas require {_fundamental_provider()} "
        f"(fund:* inputs); the {key!r} universe cannot serve them. "
        f"Choose the {_fundamental_labels()} universe."
    )


def fundamental_exclusion_reason(key: str) -> str:
    """Return the per-alpha skip reason for an excluded ``fund:*`` alpha.

    Args:
        key: The requested universe key.

    Returns:
        The reason.
    """
    return f"excluded on {key}: fund:* inputs need {fundamental_source_note()}"


def _declared_columns(registry: Any, alpha_id: str) -> list:
    return (registry.get(alpha_id).meta or {}).get("columns_required", [])


def split_supported_alphas(
    registry: Any, alpha_ids: list[str], key: str
) -> tuple[list[str], list[str]]:
    """Split the selection into (benchable, excluded) for this universe.

    An alpha declaring a ``fund:*`` column is excluded, with disclosure, on a
    universe that serves no ``fund:`` source, instead of failing the whole
    bench. ``val:*`` alphas are kept and SkipAlpha cleanly on missing columns.
    :func:`validate_data_requirements` is the backstop for callers that
    bypass this split.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors selected for the bench.
        key: Requested universe key; an unknown key serves nothing.

    Returns:
        ``(kept, excluded)``.
    """
    if _serves(key, FUNDAMENTAL_PREFIX):
        return list(alpha_ids), []
    kept: list[str] = []
    excluded: list[str] = []
    for aid in alpha_ids:
        if any(str(column).startswith(FUNDAMENTAL_PREFIX) for column in _declared_columns(registry, aid)):
            excluded.append(aid)
        else:
            kept.append(aid)
    return kept, excluded


def validate_data_requirements(registry: Any, alpha_ids: list[str], key: str) -> list[str]:
    """Validate known universe constraints before making data requests.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors to evaluate.
        key: Requested universe key.

    Returns:
        Required ``fund:*`` column names.

    Raises:
        ValueError: If ``fund:*`` inputs are requested from a universe without
            a ``fund:`` source.
    """
    columns = sorted({column for aid in alpha_ids
                      for column in _declared_columns(registry, aid)
                      if column.startswith(FUNDAMENTAL_PREFIX)})
    if columns and not _serves(key, FUNDAMENTAL_PREFIX):
        raise ValueError(fundamental_requirement_error())
    return columns


def enrich_panel(
    registry: Any, alpha_ids: list[str], panel: dict, key: str, start: str, end: str
) -> dict:
    """Attach the declared inputs the cached price panel omits.

    Each of the universe's ``column_sources`` attaches the declared columns
    under its prefix that the panel lacks; ``sector_attach`` runs when a
    selected alpha ``requires_sector`` and the loader attached none. A
    universe without a source for a prefix leaves those columns absent, so
    the declaring alphas SkipAlpha (``fund:*`` ones were excluded earlier).

    Args:
        registry: Registry holding the factors being evaluated.
        alpha_ids: Selected factor identifiers.
        panel: Observed price panel; never mutated or filled with invented values.
        key: Universe key.
        start: Period start (``YYYY-MM-DD``).
        end: Period end (``YYYY-MM-DD``).

    Returns:
        ``panel`` itself when nothing is missing, else an enriched copy.

    Raises:
        ValueError: If ``fund:*`` inputs are requested for a universe without
            them, or a source rejects a declared field.
        RuntimeError: If fewer than two stocks have a required input.
    """
    validate_data_requirements(registry, alpha_ids, key)
    universe = BENCH_UNIVERSES.get(key)
    if universe is None:
        return panel
    plan = []
    for source in universe.column_sources:
        columns = sorted({column for aid in alpha_ids
                          for column in _declared_columns(registry, aid)
                          if column.startswith(source.prefix) and column not in panel})
        if columns:
            plan.append((source, columns))
    needs_sector = (
        universe.sector_attach is not None
        and "sector" not in panel
        and any((registry.get(aid).meta or {}).get("requires_sector") for aid in alpha_ids)
    )
    if not plan and not needs_sector:
        return panel

    enriched = dict(panel)
    for source, columns in plan:
        enriched = source.attach(enriched, panel, columns, start, end)
    if needs_sector:
        enriched = universe.sector_attach(enriched, panel, start, end)
    return enriched
