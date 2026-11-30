"""Central registry of benchmark universes (keys, metadata tags, and labels).

Provides a single source of truth for universe keys, factor-metadata tags,
human labels, and readiness descriptions so tool, API, and CLI lists stay
in sync without duplicating literals across modules.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
from typing import Any, Callable


def _csi300_readiness() -> dict[str, Any]:
    from src.config.accessor import get_env_config

    configured = bool(get_env_config().data.tushare_token.strip())
    installed = importlib.util.find_spec("tushare") is not None
    return {
        "ready": configured and installed,
        "reason": (
            "tushare_ready"
            if configured and installed
            else (
                "tushare_token_missing"
                if not configured
                else "tushare_dependency_missing"
            )
        ),
    }


@dataclass(frozen=True)
class BenchUniverse:
    """Metadata descriptor for a benchmark universe."""

    key: str
    metadata_tag: str
    label: str
    description: str | None = None
    supports_panel_bench: bool = True
    loader_fn: Callable[[str, str], dict[str, Any]] | None = None
    readiness_fn: Callable[[], dict[str, Any]] | None = None
    cache_key_fn: Callable[[str, str], str] | None = None

    def readiness(self) -> dict[str, Any]:
        """Return readiness status payload matching ``/alpha/readiness``."""
        if self.readiness_fn is not None:
            payload = dict(self.readiness_fn())
        elif not self.supports_panel_bench:
            payload = {"ready": False, "reason": "single_asset"}
        else:
            payload = {"ready": True, "reason": "public_data"}
        if self.description is not None and "description" not in payload:
            payload["description"] = self.description
        return payload

    def cache_key(self, start: str, end: str) -> str:
        """Return the cache filename stem for ``start``..``end``."""
        if self.cache_key_fn is not None:
            return self.cache_key_fn(start, end)
        return f"{self.key}_{start}_{end}"

    def load_panel(
        self,
        start: str,
        end: str,
        *,
        loader: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Load the raw OHLCV panel for ``start``..``end``."""
        fn = loader if loader is not None else self.loader_fn
        if not self.supports_panel_bench or fn is None:
            raise ValueError(f"universe {self.key!r} does not have a panel loader")
        return fn(start, end)


_UNIVERSES: tuple[BenchUniverse, ...] = (
    BenchUniverse(
        key="csi300",
        metadata_tag="equity_cn",
        label="CSI 300",
        readiness_fn=_csi300_readiness,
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


def readiness_map() -> dict[str, dict[str, Any]]:
    """Return the ``universes`` readiness mapping for all registered universes."""
    return {key: universe.readiness() for key, universe in BENCH_UNIVERSES.items()}
