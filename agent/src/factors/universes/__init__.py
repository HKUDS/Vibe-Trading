"""Benchmark universe descriptors and registry exports."""

from src.factors.universes.registry import (
    ALL_BENCH_UNIVERSE_KEYS,
    ALL_UNIVERSE_ALIASES,
    BENCH_UNIVERSES,
    PANEL_BENCH_UNIVERSE_KEYS,
    PANEL_UNIVERSE_TAGS,
    BenchUniverse,
    get_bench_universe,
    readiness_map,
)

__all__ = [
    "ALL_BENCH_UNIVERSE_KEYS",
    "ALL_UNIVERSE_ALIASES",
    "BENCH_UNIVERSES",
    "BenchUniverse",
    "PANEL_BENCH_UNIVERSE_KEYS",
    "PANEL_UNIVERSE_TAGS",
    "get_bench_universe",
    "readiness_map",
]
