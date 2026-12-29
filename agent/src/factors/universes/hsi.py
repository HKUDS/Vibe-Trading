"""Hang Seng Index benchmark on the dated, official Appendix 1 roster."""

from __future__ import annotations

from typing import Any

import pandas as pd

from src.factors.universes._panel import wide_from_fetched
from src.factors.universes.spec import BenchUniverse

SOURCE_URL = "https://www.hsi.com.hk/content/dam/wpb/hsil/en_hk/press_releases/content/20261120T174500.pdf"
SOURCE_DATE = "2026-11-20"
EFFECTIVE_DATE = "2026-12-07"
CONSTITUENT_COUNT = 95
PRICE_BATCH_SIZE = 5

# Appendix 1 reporting groups. Several combine industries and should be
# described as official HSI groups, not as GICS or individual industries.
_SECTOR_GROUPS = {
    "Financials": (
        "0005.HK 0388.HK 0939.HK 1299.HK 1398.HK 2318.HK 2388.HK 2628.HK "
        "3968.HK 3988.HK "
    ),
    "Consumer Discretionary and Consumer Staples": (
        "0027.HK 0066.HK 0175.HK 0288.HK 0291.HK 0300.HK 0322.HK 0669.HK "
        "1024.HK 1044.HK 1211.HK 1876.HK 1928.HK 1929.HK 2015.HK 2020.HK "
        "2313.HK 2319.HK 2331.HK 3690.HK 6181.HK 6690.HK 6862.HK 9618.HK "
        "9633.HK 9888.HK 9901.HK 9961.HK 9988.HK 9992.HK "
    ),
    "Information Technology": (
        "0285.HK 0700.HK 0981.HK 0992.HK 1347.HK 1810.HK 2382.HK 9999.HK "
    ),
    "Energy, Materials, Industrials and Conglomerates": (
        "0001.HK 0267.HK 0316.HK 0386.HK 0857.HK 0868.HK 0883.HK 0968.HK "
        "1088.HK 1378.HK 1519.HK 2057.HK 2338.HK 2600.HK 2618.HK 2899.HK "
        "3750.HK 3993.HK "
    ),
    "Telecommunications and Utilities": (
        "0002.HK 0003.HK 0006.HK 0728.HK 0762.HK 0836.HK 0941.HK 1038.HK "
        "2688.HK "
    ),
    "Healthcare": (
        "0241.HK 1093.HK 1099.HK 1177.HK 1801.HK 2269.HK 2359.HK 3692.HK "
        "6160.HK 6618.HK "
    ),
    "Properties & Construction": (
        "0012.HK 0016.HK 0101.HK 0688.HK 0823.HK 0960.HK 1109.HK 1113.HK "
        "1209.HK 1997.HK "
    ),
}


def load_panel(start: str, end: str) -> dict[str, Any]:
    """Load daily HK equity bars for the published roster and report coverage."""
    from backtest.loaders.registry import FALLBACK_CHAINS
    from src.market_data import fetch_market_data

    labels = {
        code: group for group, members in _SECTOR_GROUPS.items() for code in members.split()
    }
    if len(labels) != CONSTITUENT_COUNT or sum(
        len(members.split()) for members in _SECTOR_GROUPS.values()
    ) != CONSTITUENT_COUNT:
        raise RuntimeError("The dated HSI roster has missing or duplicate constituents")

    codes = sorted(labels)
    fetched: dict[str, pd.DataFrame] = {}
    provenance: dict[str, dict] = {}
    diagnostics: dict[str, Any] = {}
    for offset in range(0, len(codes), PRICE_BATCH_SIZE):
        batch = codes[offset : offset + PRICE_BATCH_SIZE]
        response = fetch_market_data(
            codes=batch,
            start_date=start,
            end_date=end,
            source="auto",
            max_fallback_attempts=len(FALLBACK_CHAINS["hk_equity"]),
            as_frames=True,
            include_provenance=True,
        )
        unexpected = {code for code in response if not code.startswith("_")} - set(batch)
        if unexpected:
            raise RuntimeError("Shared loader returned instruments outside the HSI request")
        for code in batch:
            frame = response.get(code)
            if isinstance(frame, pd.DataFrame) and "close" in frame:
                bounded = frame.loc[start:end]
                if bounded["close"].notna().any():
                    fetched[code] = bounded
        provenance.update(response.get("_provenance", {}))
        diagnostics.update(response.get("_diagnostics", {}))

    if len(fetched) < 2:
        raise RuntimeError("HSI price loading produced fewer than two usable instruments")

    panel = wide_from_fetched(fetched, include_amount=False)
    close = panel["close"]
    if all(field in panel for field in ("open", "high", "low")):
        panel["vwap"] = (panel["open"] + panel["high"] + panel["low"] + close) / 4
    panel["sector"] = pd.DataFrame(
        {code: labels[code] for code in close.columns}, index=close.index
    )

    missing = sorted(set(codes) - fetched.keys())
    present_provenance = {code: provenance[code] for code in fetched if code in provenance}
    panel["_meta"] = {
        "universe": UNIVERSE.key,
        "universe_tag": UNIVERSE.metadata_tag,
        "currency": "HKD",
        "constituent_source": SOURCE_URL,
        "constituent_source_date": SOURCE_DATE,
        "constituent_effective_date": EFFECTIVE_DATE,
        "constituent_count": len(codes),
        "constituent_fallback_used": False,
        "survivorship_bias": True,
        "point_in_time_membership": False,
        "requested_instruments": len(codes),
        "fetched_instruments": len(fetched),
        "missing_instruments": missing,
        "price_coverage": len(fetched) / len(codes),
        "price_provenance": present_provenance,
        "price_sources": sorted({
            item["source"] for item in present_provenance.values() if item.get("source")
        }),
        "data_diagnostics": diagnostics,
        "degraded": bool(missing) or bool(close.isna().any().any()),
        "sector_source": SOURCE_URL,
        "sector_source_date": SOURCE_DATE,
        "sector_classification": "HSI Appendix 1 reporting group",
        "sector_point_in_time": False,
        "sector_coverage": 1.0,
        "vwap_source": "OHLC4 approximation" if "vwap" in panel else None,
        "vwap_approximation": "vwap" in panel,
        "missing_observations": {
            field: int(frame.isna().sum().sum())
            for field, frame in panel.items()
            if isinstance(frame, pd.DataFrame) and field != "sector"
        },
    }
    return panel


UNIVERSE = BenchUniverse(
    key="hsi",
    label="Hang Seng Index",
    metadata_tag="equity_hk",
    readiness=lambda: {
        "ready": True,
        "reason": "public_data",
        "description": f"Hang Seng Index, official roster dated {EFFECTIVE_DATE}. Historical results are survivorship-biased.",
    },
    load=load_panel,
    cache_version=EFFECTIVE_DATE,
)
