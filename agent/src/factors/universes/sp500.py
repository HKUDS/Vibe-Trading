"""S&P 500 bench universe: current Wikipedia roster, GICS sectors, SEC fundamentals.

The roster is today's membership, so every historical panel is
survivorship-biased; ``_meta`` says so. SEC ``fund:*`` columns attach after
the cached price panel through :data:`sources.SEC_FUNDAMENTALS`.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

from src.factors.universes._panel import wide_from_fetched
from src.factors.universes.sources import SEC_FUNDAMENTALS
from src.factors.universes.spec import BenchUniverse

logger = logging.getLogger(__name__)

# Date the SP500 constituent list was sampled from Wikipedia (best-effort label
# for the survivorship-bias warning in the bench summary's ``meta`` block).
CONSTITUENT_SOURCE_DATE = "2026-05-17"
# Below this share of named sectors the tag is worse than absent: one
# "unknown" bucket demeans as a single group, which is the global fallback
# the alphas already have, but reported as industry neutralization.
MIN_SECTOR_COVERAGE = 0.9

# Hand-picked US large-cap representatives. Used when Wikipedia fetch fails.
_FALLBACK_CODES = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "BRK-B",
    "JPM", "JNJ", "V", "PG", "UNH", "MA", "HD", "XOM", "LLY", "MRK",
    "PEP", "KO", "ABBV", "AVGO", "CVX", "WMT", "COST", "ADBE", "MCD",
    "CRM", "ACN", "BAC", "TMO", "ORCL", "CSCO", "ABT", "WFC", "DHR",
    "VZ", "PFE", "INTC", "DIS", "CMCSA", "AMD", "TXN", "PM", "QCOM",
    "NEE", "RTX", "HON", "T", "IBM",
]


def load_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """SP500 panel via the shared per-symbol loader fallback. Adds vwap = (O+H+L+C)/4 fallback for alpha101.

    Survivorship-bias warning: ``fetch_constituents`` returns Wikipedia's
    *current* member list, not a point-in-time snapshot. Names that dropped out
    of the index during ``start..end`` (delistings, mergers, downgrades) are
    silently excluded — so IC stats are biased upward. The caller (bench
    runner) surfaces this in the bench summary's ``meta`` block via the
    ``_meta`` panel key set below.

    Args:
        start: Period start (``YYYY-MM-DD``).
        end: Period end (``YYYY-MM-DD``).

    Returns:
        Wide OHLCV + vwap frames, a ``sector`` frame when coverage passes the
        gate, and a ``_meta`` block.
    """
    codes, sectors = fetch_constituents()
    constituent_source = "wikipedia"
    constituent_source_date: str | None = CONSTITUENT_SOURCE_DATE
    if not codes:
        codes = list(_FALLBACK_CODES)
        sectors = {}
        constituent_source = "hand-picked fallback"
        constituent_source_date = None
        logger.warning("sp500: using %d-name fallback (degraded run)", len(codes))

    logger.warning(
        "SP500 universe uses current constituents (%s @ %s) → survivorship-biased",
        constituent_source,
        constituent_source_date,
    )

    # yfinance loader expects project-style symbols (``AAPL.US``).
    project_codes = [f"{c}.US" for c in codes]
    from src.market_data import fetch_market_data, get_loader

    response = fetch_market_data(
        codes=project_codes, start_date=start, end_date=end, source="auto",
        include_provenance=True, as_frames=True, loader_resolver=get_loader,
    )
    fetched = {code: frame for code, frame in response.items() if not code.startswith("_")}
    missing = response.get("_unresolved", [])

    panel = wide_from_fetched(fetched, include_amount=False)
    # Synthetic vwap for alpha101 alphas that require it on US universe
    if all(k in panel for k in ("open", "high", "low", "close")):
        panel["vwap"] = (panel["open"] + panel["high"] + panel["low"] + panel["close"]) / 4.0

    # 19 alpha101 alphas are industry-neutralized and the registry refuses them
    # outright when the panel carries no ``sector`` tag, so the bench reported
    # n_skipped=19 on every SP500 run. The labels come from the same Wikipedia
    # table the constituents do — no extra request, no per-name lookup.
    sector_coverage = 0.0
    if sectors and "close" in panel and not panel["close"].empty:
        columns = panel["close"].columns
        labels = [sectors.get(str(code).removesuffix(".US"), "") for code in columns]
        sector_coverage = sum(1 for label in labels if label) / len(labels)
        # A mostly-unlabelled panel would demean one big "unknown" bucket, which
        # is the global-demean fallback wearing a sector tag. Say so instead.
        if sector_coverage >= MIN_SECTOR_COVERAGE:
            panel["sector"] = pd.DataFrame(
                np.repeat(
                    np.array([label or "UNKNOWN" for label in labels], dtype=object)[None, :],
                    len(panel["close"].index),
                    axis=0,
                ),
                index=panel["close"].index,
                columns=columns,
            )
        else:
            logger.warning(
                "sp500: sector coverage %.1f%% below %.0f%% — leaving the tag off "
                "so industry-neutralized alphas skip rather than demean one bucket",
                sector_coverage * 100,
                MIN_SECTOR_COVERAGE * 100,
            )

    # Attach a non-DataFrame metadata blob. Registry.compute() only iterates
    # required column names, so this extra key is ignored by the compute path.
    panel["_meta"] = {
        "universe": "sp500",
        "requested_instruments": len(project_codes),
        "fetched_instruments": len(fetched),
        "missing_instruments": missing,
        "data_diagnostics": response.get("_diagnostics", {}),
        "price_sources": sorted({item["source"] for item in response.get("_provenance", {}).values()}),
        "survivorship_bias": True,
        "degraded": constituent_source == "hand-picked fallback",
        "constituent_source": constituent_source,
        "constituent_source_date": constituent_source_date,
        "constituent_count": len(codes),
        "sector_source": "wikipedia GICS" if "sector" in panel else None,
        "sector_coverage": round(sector_coverage, 4),
    }
    return panel


def fetch_constituents() -> tuple[list[str], dict[str, str]]:
    """Pull current S&P 500 tickers and GICS sectors from Wikipedia.

    The sector labels ride along in the table we already request, so the 19
    industry-neutralized alpha101 alphas cost no extra call.

    Returns:
        ``(tickers, sectors)``; ``([], {})`` on any failure.
    """
    url = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    try:
        import io

        from src.data_gateway.reads import public_http_get

        resp = public_http_get(
            url,
            headers={
                "User-Agent": (
                    "Vibe-Trading/0.1 (research bench; "
                    "https://github.com/HKUDS/Vibe-Trading)"
                )
            },
            timeout=20,
        )
        resp.raise_for_status()
        tables = pd.read_html(io.StringIO(resp.text))
        for tbl in tables:
            if "Symbol" in tbl.columns:
                # yfinance prefers ``BRK-B`` over ``BRK.B`` — normalise
                symbols = tbl["Symbol"].astype(str).str.strip().str.replace(".", "-", regex=False)
                keep = symbols.ne("") & symbols.ne("nan")
                tickers = symbols[keep].tolist()
                sectors: dict[str, str] = {}
                if "GICS Sector" in tbl.columns:
                    labels = tbl["GICS Sector"].astype(str).str.strip()
                    sectors = {
                        symbol: label
                        for symbol, label in zip(symbols[keep], labels[keep])
                        if label and label != "nan"
                    }
                logger.info(
                    "sp500: %d tickers from Wikipedia (%d with a GICS sector)",
                    len(tickers),
                    len(sectors),
                )
                return tickers, sectors
    except Exception as exc:  # noqa: BLE001
        logger.warning("sp500 Wikipedia fetch failed: %s", exc)
    return [], {}


def readiness() -> dict[str, Any]:
    """Report readiness: public data, checked only when the task runs.

    Returns:
        The ``/alpha/readiness`` row.
    """
    return {"ready": True, "reason": "public_data"}


UNIVERSE = BenchUniverse(
    key="sp500",
    label="S&P 500",
    metadata_tag="equity_us",
    readiness=readiness,
    load=load_panel,
    column_sources=(SEC_FUNDAMENTALS,),
)
