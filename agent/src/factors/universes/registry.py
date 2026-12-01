"""Central registry of benchmark universes (keys, metadata tags, and labels).

Provides a single source of truth for universe keys, factor-metadata tags,
human labels, readiness, panel loading, and enrichment capabilities so tool,
API, and CLI layers stay in sync without duplicating literals across modules.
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


def _load_csi300(start: str, end: str) -> dict[str, Any]:
    from src.tools import alpha_bench_tool

    return alpha_bench_tool._load_csi300_panel(start, end)


def _load_sp500(start: str, end: str) -> dict[str, Any]:
    from src.tools import alpha_bench_tool

    return alpha_bench_tool._load_sp500_panel(start, end)


def _load_nifty100(start: str, end: str) -> dict[str, Any]:
    from src.tools import alpha_bench_tool

    return alpha_bench_tool._load_nifty100_panel(start, end)


def _enrich_sp500(
    spec: BenchUniverse,
    registry: Any,
    alpha_ids: list[str],
    panel: dict[str, Any],
    period: str,
) -> dict[str, Any]:
    from src.tools import alpha_bench_tool

    columns = [
        column
        for column in spec.validate_data_requirements(registry, alpha_ids)
        if column not in panel
    ]
    if not columns:
        return panel

    start, end = alpha_bench_tool._parse_period(period)
    close = panel["close"]
    enriched = dict(panel)
    from backtest.loaders.fundamentals_loader import load_fundamental_panel

    fields = [column.removeprefix("fund:") for column in columns]
    loaded = load_fundamental_panel(
        symbols=list(close.columns),
        fields=fields,
        start=start,
        end=end,
        pit=True,
        index=close.index,
    )
    for column, field in zip(columns, fields):
        frame = loaded.get(field)
        if frame is None or frame.notna().any().sum() < 2:
            raise RuntimeError(
                f"SEC field {field!r} has data for fewer than two stocks. Check SEC connectivity and filing coverage for this period."
            )
        # Date-only SEC filings can arrive after close(t). IC uses them
        # on t+1; the engine's separate next-bar execution is unchanged.
        enriched[column] = frame.reindex(index=close.index, columns=close.columns).shift(1)
    enriched["_meta"] = {
        **enriched.get("_meta", {}),
        "fundamental_source": "sec",
        "fundamental_pit": True,
        "fundamental_pit_lag_bars": 1,
    }
    return enriched


def _enrich_csi300(
    spec: BenchUniverse,
    registry: Any,
    alpha_ids: list[str],
    panel: dict[str, Any],
    period: str,
) -> dict[str, Any]:
    from src.tools import alpha_bench_tool

    val_columns = (
        alpha_bench_tool._val_columns_required(registry, alpha_ids, panel)
        if spec.supports_column_prefix("val:")
        else []
    )
    needs_sector = (
        spec.supports_sector
        and "sector" not in panel
        and any((registry.get(aid).meta or {}).get("requires_sector") for aid in alpha_ids)
    )
    if not val_columns and not needs_sector:
        return panel

    start, end = alpha_bench_tool._parse_period(period)
    enriched = dict(panel)
    if val_columns:
        enriched = alpha_bench_tool._attach_valuation_columns(
            enriched, panel, val_columns, start, end
        )
    if needs_sector:
        enriched = alpha_bench_tool._attach_sector_column(enriched, panel, start, end)
    return enriched


@dataclass(frozen=True)
class BenchUniverse:
    """Metadata and capability descriptor for a benchmark universe."""

    key: str
    metadata_tag: str
    label: str
    description: str | None = None
    supports_panel_bench: bool = True
    loader_fn: Callable[[str, str], dict[str, Any]] | None = None
    readiness_fn: Callable[[], dict[str, Any]] | None = None
    cache_key_fn: Callable[[str, str], str] | None = None
    supported_column_prefixes: tuple[str, ...] = ()
    supports_sector: bool = False
    enrich_fn: Callable[..., dict[str, Any]] | None = None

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

    def supports_column_prefix(self, prefix: str) -> bool:
        """Return whether this universe supports columns starting with ``prefix``."""
        return prefix in self.supported_column_prefixes

    def validate_data_requirements(self, registry: Any, alpha_ids: list[str]) -> list[str]:
        """Validate universe-level fundamental data constraints and return ``fund:*`` columns."""
        columns = sorted(
            {
                column
                for aid in alpha_ids
                for column in (registry.get(aid).meta or {}).get("columns_required", [])
                if column.startswith("fund:")
            }
        )
        if columns and not self.supports_column_prefix("fund:"):
            raise ValueError(
                f"Fundamental factor evaluation currently uses SEC US filings. "
                f"Choose the {fundamental_universe_labels()} universe."
            )
        return columns

    def split_supported_alphas(
        self, registry: Any, alpha_ids: list[str]
    ) -> tuple[list[str], list[str]]:
        """Split ``alpha_ids`` into ``(kept, excluded)`` for this universe."""
        if self.supports_column_prefix("fund:"):
            return list(alpha_ids), []
        kept: list[str] = []
        excluded: list[str] = []
        for aid in alpha_ids:
            columns = (registry.get(aid).meta or {}).get("columns_required", [])
            if any(str(column).startswith("fund:") for column in columns):
                excluded.append(aid)
            else:
                kept.append(aid)
        return kept, excluded

    def enrich(
        self,
        registry: Any,
        alpha_ids: list[str],
        panel: dict[str, Any],
        period: str,
        *,
        enricher: Callable[[BenchUniverse, Any, list[str], dict[str, Any], str], dict[str, Any]]
        | None = None,
    ) -> dict[str, Any]:
        """Validate data requirements and enrich ``panel`` via ``enricher`` or ``self.enrich_fn``."""
        self.validate_data_requirements(registry, alpha_ids)
        fn = enricher if enricher is not None else self.enrich_fn
        if fn is None:
            return panel
        return fn(self, registry, alpha_ids, panel, period)


_UNIVERSES: tuple[BenchUniverse, ...] = (
    BenchUniverse(
        key="csi300",
        metadata_tag="equity_cn",
        label="CSI 300",
        loader_fn=_load_csi300,
        readiness_fn=_csi300_readiness,
        supported_column_prefixes=("val:",),
        supports_sector=True,
        enrich_fn=_enrich_csi300,
    ),
    BenchUniverse(
        key="sp500",
        metadata_tag="equity_us",
        label="S&P 500",
        loader_fn=_load_sp500,
        supported_column_prefixes=("fund:",),
        enrich_fn=_enrich_sp500,
    ),
    BenchUniverse(
        key="nifty100",
        metadata_tag="equity_in",
        label="NIFTY 100 (NSE)",
        description=(
            "NIFTY 100 (NSE), current constituents; survivorship-biased. "
            "Source availability is checked at run time."
        ),
        loader_fn=_load_nifty100,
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


def fundamental_universe_keys() -> str:
    """Comma-separated universe keys supporting ``fund:*`` inputs."""
    keys = [u.key for u in BENCH_UNIVERSES.values() if u.supports_column_prefix("fund:")]
    return ", ".join(keys) if keys else "sp500"


def fundamental_universe_labels() -> str:
    """Comma-separated human labels of universes supporting ``fund:*`` inputs."""
    labels = [u.label for u in BENCH_UNIVERSES.values() if u.supports_column_prefix("fund:")]
    return ", ".join(labels) if labels else "S&P 500"
