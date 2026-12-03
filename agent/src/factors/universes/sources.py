"""Column sources a universe can carry: SEC fundamentals, CN valuation, CN sector.

Each source attaches its columns to a copy of the price panel after the
panel cache, so enrichment never enters the pickled price data. A universe
lists the sources it carries in its :class:`BenchUniverse` entry; a universe
with its own fundamentals adds its own ``fund:`` :class:`ColumnSource` here
rather than a new flag or branch.
"""

from __future__ import annotations

import logging

from src.factors.universes.spec import ColumnSource

logger = logging.getLogger(__name__)


def attach_sec_fundamentals(
    enriched: dict, panel: dict, columns: list[str], start: str, end: str
) -> dict:
    """Attach point-in-time SEC ``fund:*`` columns, lagged one bar, for a US universe.

    Args:
        enriched: Panel copy being extended.
        panel: Observed price panel (source of the index and columns).
        columns: Declared ``fund:*`` columns to attach.
        start: Period start (YYYY-MM-DD).
        end: Period end (YYYY-MM-DD).

    Returns:
        The enriched panel.

    Raises:
        RuntimeError: If fewer than two stocks have data for a field.
    """
    from backtest.loaders.fundamentals_loader import load_fundamental_panel

    close = panel["close"]
    fields = [column.removeprefix("fund:") for column in columns]
    loaded = load_fundamental_panel(symbols=list(close.columns), fields=fields, start=start, end=end, pit=True, index=close.index)
    for column, field in zip(columns, fields):
        frame = loaded.get(field)
        if frame is None or frame.notna().any().sum() < 2:
            raise RuntimeError(f"SEC field {field!r} has data for fewer than two stocks. Check SEC connectivity and filing coverage for this period.")
        # Date-only SEC filings can arrive after close(t). IC uses them
        # on t+1; the engine's separate next-bar execution is unchanged.
        enriched[column] = frame.reindex(index=close.index, columns=close.columns).shift(1)
    enriched["_meta"] = {**enriched.get("_meta", {}), "fundamental_source": "sec", "fundamental_pit": True, "fundamental_pit_lag_bars": 1}
    return enriched


def attach_cn_valuation(
    enriched: dict, panel: dict, val_columns: list[str], start: str, end: str
) -> dict:
    """Attach ``val:*`` columns for a CN universe from tushare ``daily_basic``.

    Daily market data keyed by ``trade_date`` — PIT-safe by construction, no
    filing lag. Frames are masked to the price panel's own cross-section so a
    date whose close was membership-masked carries no valuation either.

    Args:
        enriched: Panel copy being extended.
        panel: Observed price panel (source of the cross-section mask).
        val_columns: Declared ``val:*`` columns to attach.
        start: Period start (YYYY-MM-DD).
        end: Period end (YYYY-MM-DD).

    Returns:
        The enriched panel.

    Raises:
        ValueError: If a declared field is outside the daily_basic whitelist.
        RuntimeError: If fewer than two stocks have data for a field.
    """
    from backtest.loaders.valuation_loader import load_valuation_panel

    close = panel["close"]
    fields = [column.removeprefix("val:") for column in val_columns]
    loaded = load_valuation_panel(
        symbols=list(close.columns), fields=fields, start=start, end=end, index=close.index
    )
    for column, field in zip(val_columns, fields):
        frame = loaded.get(field)
        if frame is None or frame.notna().any().sum() < 2:
            raise RuntimeError(
                f"tushare daily_basic field {field!r} has data for fewer than two "
                "stocks. Check TUSHARE_TOKEN permissions and CN coverage for this period."
            )
        enriched[column] = frame.reindex(index=close.index, columns=close.columns).where(close.notna())
    enriched["_meta"] = {**enriched.get("_meta", {}), "valuation_source": "tushare_daily_basic"}
    return enriched


# Same gate as sp500.MIN_SECTOR_COVERAGE, same reasoning: a mostly-unlabelled
# panel would z-score one big bucket, which is the global cross-section wearing
# an industry-neutral label. Below the gate the tag stays off and the
# requires_sector alphas SkipAlpha cleanly.
_CN_MIN_SECTOR_COVERAGE = 0.9


def attach_cn_sector(enriched: dict, panel: dict, start: str, end: str) -> dict:
    """Attach PIT SW2021 L1 industry labels as ``sector`` for a CN universe.

    The csi300 counterpart of the sp500 Wikipedia-GICS attach: labels come
    from tushare ``index_member_all`` (point-in-time via in_date/out_date),
    align to the price panel and inherit its PIT membership mask through
    ``.where(close.notna())`` — the same trick the ``val:*`` attach uses.
    Attached here, not in ``csi300.load_panel``, so the labels never enter
    the pickled price-panel cache. ``sector_coverage`` in ``_meta`` is the
    fraction of panel columns with at least one non-null label anywhere in
    the window — per-date coverage can be lower; unlabelled cells stay NaN
    through ``zscore_by_group``.

    Never raises: no token or a provider failure leaves the tag off (the
    loader degrades to an all-None frame; ``RuntimeError`` on a missing token
    is caught here) and ``_meta`` keeps ``sector_source=None`` as disclosure.

    Args:
        enriched: Panel copy being extended.
        panel: Observed price panel (source of the cross-section mask).
        start: Period start (YYYY-MM-DD).
        end: Period end (YYYY-MM-DD).

    Returns:
        The enriched panel, with ``sector`` and updated ``_meta`` when the
        coverage gate passes.
    """
    from backtest.loaders.industry_loader import load_industry_frame

    close = panel["close"]
    try:
        labels = load_industry_frame(
            symbols=list(close.columns), start=start, end=end, index=close.index
        )
    except Exception as exc:  # noqa: BLE001 — enrichment, never fatal to the bench
        logger.warning(
            "csi300: industry loader failed (%s); benching without the sector tag", exc
        )
        return enriched

    sector = labels.reindex(index=close.index, columns=close.columns).where(close.notna())
    coverage = float(sector.notna().any(axis=0).mean()) if sector.shape[1] else 0.0
    if coverage < _CN_MIN_SECTOR_COVERAGE:
        logger.warning(
            "csi300: sector coverage %.1f%% below %.0f%% — leaving the tag off so "
            "industry-neutralized alphas skip rather than z-score one bucket",
            coverage * 100,
            _CN_MIN_SECTOR_COVERAGE * 100,
        )
    else:
        enriched["sector"] = sector
    enriched["_meta"] = {
        **enriched.get("_meta", {}),
        "sector_source": "tushare index_member_all SW2021 L1" if "sector" in enriched else None,
        "sector_coverage": round(coverage, 4),
    }
    return enriched


SEC_FUNDAMENTALS = ColumnSource(prefix="fund:", provider="SEC US filings", attach=attach_sec_fundamentals)
CN_VALUATION = ColumnSource(prefix="val:", provider="tushare daily_basic", attach=attach_cn_valuation)
