"""Bench universes: the single source of universe metadata, loading and enrichment.

See :mod:`src.factors.universes.registry` for the table and the helpers the
tool, REST routes, CLI and runners derive from it.
"""

from src.factors.universes.registry import (
    BENCH_UNIVERSES,
    DEFAULT_BENCH_UNIVERSE,
    FUNDAMENTAL_PREFIX,
    enrich_panel,
    fundamental_exclusion_error,
    fundamental_exclusion_reason,
    fundamental_keys,
    fundamental_requirement_error,
    fundamental_source_note,
    get_panel_universe,
    metadata_aliases,
    panel_universe_keys,
    readiness_map,
    single_asset_keys,
    split_supported_alphas,
    validate_data_requirements,
)
from src.factors.universes.spec import BenchUniverse, ColumnSource

__all__ = [
    "BENCH_UNIVERSES",
    "DEFAULT_BENCH_UNIVERSE",
    "FUNDAMENTAL_PREFIX",
    "BenchUniverse",
    "ColumnSource",
    "enrich_panel",
    "fundamental_exclusion_error",
    "fundamental_exclusion_reason",
    "fundamental_keys",
    "fundamental_requirement_error",
    "fundamental_source_note",
    "get_panel_universe",
    "metadata_aliases",
    "panel_universe_keys",
    "readiness_map",
    "single_asset_keys",
    "split_supported_alphas",
    "validate_data_requirements",
]
