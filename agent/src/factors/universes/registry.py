"""Central registry of benchmark universes (keys, metadata tags, and labels).

Provides a single source of truth for universe keys, factor-metadata tags,
human labels, and readiness descriptions so tool, API, and CLI lists stay
in sync without duplicating literals across modules.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BenchUniverse:
    """Metadata descriptor for a benchmark universe."""

    key: str
    metadata_tag: str
    label: str
    description: str | None = None
    supports_panel_bench: bool = True


_UNIVERSES: tuple[BenchUniverse, ...] = (
    BenchUniverse(
        key="csi300",
        metadata_tag="equity_cn",
        label="CSI 300",
    ),
    BenchUniverse(
        key="sp500",
        metadata_tag="equity_us",
        label="S&P 500",
    ),
    BenchUniverse(
        key="nifty100",
        metadata_tag="equity_in",
        label="NIFTY 100 (NSE)",
        description=(
            "NIFTY 100 (NSE), current constituents; survivorship-biased. "
            "Source availability is checked at run time."
        ),
    ),
    BenchUniverse(
        key="btc-usdt",
        metadata_tag="crypto",
        label="BTC/USDT",
        supports_panel_bench=False,
    ),
)

BENCH_UNIVERSES: dict[str, BenchUniverse] = {u.key: u for u in _UNIVERSES}
PANEL_BENCH_UNIVERSE_KEYS: tuple[str, ...] = tuple(
    u.key for u in _UNIVERSES if u.supports_panel_bench
)
ALL_BENCH_UNIVERSE_KEYS: tuple[str, ...] = tuple(u.key for u in _UNIVERSES)
PANEL_UNIVERSE_TAGS: dict[str, str] = {
    u.key: u.metadata_tag for u in _UNIVERSES if u.supports_panel_bench
}
ALL_UNIVERSE_ALIASES: dict[str, str] = {
    u.key: u.metadata_tag for u in _UNIVERSES
}


def get_bench_universe(key: str) -> BenchUniverse:
    """Return the registered :class:`BenchUniverse` for ``key``."""
    try:
        return BENCH_UNIVERSES[key]
    except KeyError as exc:
        raise KeyError(
            f"unknown bench universe {key!r}; expected one of {sorted(BENCH_UNIVERSES)}"
        ) from exc
