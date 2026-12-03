"""CSI 300 bench universe: point-in-time Tushare membership, CN enrichments.

Point-in-time membership comes from Tushare ``index_weight``; when that call
fails the loader degrades to a survivor-selected fallback and says so in
``_meta``. Daily valuation (``val:*``) and SW2021 sector labels attach after
the cached price panel, through :mod:`src.factors.universes.sources`.
"""

from __future__ import annotations

import importlib.util
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import pandas as pd

from backtest.loaders.cn_adjust import apply_qfq
from src.config.accessor import get_env_config
from src.factors.universes._panel import retry, wide_from_fetched
from src.factors.universes.sources import CN_VALUATION, attach_cn_sector
from src.factors.universes.spec import BenchUniverse

logger = logging.getLogger(__name__)

# Concurrent Tushare ``pro.daily`` fetches when building CSI300. Free tier
# allows ~200 calls/min; 4 workers stays well under that with a 300-name list.
_FETCH_WORKERS = 4

_FALLBACK_CODES = [
    # Blue-chip A-share representatives — used only when index_weight fails.
    # Hand-picked across sectors so a degraded run still gives diverse signal.
    "600519.SH", "601318.SH", "600036.SH", "000333.SZ", "000858.SZ",
    "601166.SH", "600276.SH", "601398.SH", "601288.SH", "600030.SH",
    "600887.SH", "601012.SH", "601888.SH", "000651.SZ", "600028.SH",
    "601628.SH", "600000.SH", "601088.SH", "601857.SH", "600009.SH",
    "601899.SH", "002594.SZ", "600585.SH", "300750.SZ", "601658.SH",
    "600048.SH", "601138.SH", "601668.SH", "000001.SZ", "000002.SZ",
]


def readiness() -> dict[str, Any]:
    """Report whether a Tushare token and the tushare package are present.

    Configuration only: no data request is made.

    Returns:
        The ``/alpha/readiness`` row: ``ready`` and a ``reason`` code.
    """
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


def load_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """CSI 300 panel via Tushare. Includes ``amount`` (required by gtja191).

    Constituents are taken from the most recent ``index_weight`` snapshot in
    the requested window; if that call fails we degrade to a 30-name
    blue-chip fallback so the bench still runs.

    Args:
        start: Period start (``YYYY-MM-DD``).
        end: Period end (``YYYY-MM-DD``).

    Returns:
        Wide OHLCV + amount + vwap frames masked to point-in-time membership,
        plus a ``_meta`` block describing the roster source.

    Raises:
        RuntimeError: No Tushare token, tushare not installed, or no symbol
            survived corporate-action adjustment.
    """
    token = get_env_config().data.tushare_token.strip()
    if not token or token == "your-tushare-token":
        raise RuntimeError(
            "TUSHARE_TOKEN not in agent/.env or environment; required for csi300 universe"
        )

    try:
        import tushare as ts
    except ImportError as exc:
        raise RuntimeError(f"tushare not installed: {exc}") from exc

    from src.data_gateway.reads import managed_reader

    pro = ts.pro_api(token)
    sd = start.replace("-", "")
    ed = end.replace("-", "")

    codes: list[str] = []
    constituent_source = "tushare index_weight"
    constituent_source_date: str | None = None
    membership: pd.DataFrame | None = None
    try:
        # Reach back before ``start`` so the snapshot that was in force on the
        # first requested day is included; Tushare publishes month-end rosters.
        lookback = (pd.Timestamp(start) - pd.Timedelta(days=60)).strftime("%Y%m%d")
        weights = managed_reader(pro.index_weight)(
            index_code="399300.SZ", start_date=lookback, end_date=ed
        )
        if weights is not None and not weights.empty:
            frame = weights.copy()
            frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
            frame = frame.dropna(subset=["trade_date", "con_code"])
            constituent_source_date = str(weights["trade_date"].max())
            # Every name that was a member at any point in the window, so the
            # panel can carry a name that later left the index.
            codes = sorted(frame["con_code"].astype(str).unique())
            membership = (
                frame.assign(_member=True)
                .pivot_table(
                    index="trade_date",
                    columns="con_code",
                    values="_member",
                    aggfunc="first",
                )
                .notna()
                .sort_index()
            )
            logger.info(
                "csi300: %d names ever a member across %d roster snapshots",
                len(codes),
                len(membership),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("csi300 index_weight failed (%s); using fallback list", exc)

    if not codes:
        codes = list(_FALLBACK_CODES)
        constituent_source = "hand-picked fallback"
        constituent_source_date = None
        logger.warning("csi300: using %d-name fallback (degraded run)", len(codes))

    # Fetch raw daily in parallel — we need ``amount`` which the standard
    # loader drops. Tushare's free tier permits ~200 calls/min so 4 concurrent
    # workers is comfortably under the rate limit even for a full 300-name list.
    def _fetch_one(code: str) -> tuple[str, pd.DataFrame | None]:
        df = retry(lambda: managed_reader(pro.daily)(ts_code=code, start_date=sd, end_date=ed))
        if df is None or df.empty:
            return code, None
        df = df.sort_values("trade_date").copy()
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.set_index("trade_date")
        df = df.rename(columns={"vol": "volume"})
        for col in ("open", "high", "low", "close", "volume", "amount"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        keep = [c for c in ("open", "high", "low", "close", "volume", "amount") if c in df.columns]
        df = df[keep].dropna(subset=["open", "high", "low", "close"])
        factor = retry(lambda: managed_reader(pro.adj_factor)(ts_code=code, start_date=sd, end_date=ed))
        return code, apply_qfq(df, factor)

    fetched: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as pool:
        futures = [pool.submit(_fetch_one, code) for code in codes]
        for fut in as_completed(futures):
            try:
                code, frame = fut.result()
            except Exception as exc:  # noqa: BLE001 — retry already logged
                logger.warning("csi300 fetch worker raised: %s", exc)
                continue
            if frame is not None and not frame.empty:
                fetched[code] = frame

    # A name with no usable adjustment factors is dropped rather than benched on
    # raw prices, so the drop has to be visible or it becomes its own silent bias.
    dropped = sorted(set(codes) - set(fetched))
    if not fetched:
        raise RuntimeError(
            "csi300: no symbol survived corporate-action adjustment — "
            "pro.adj_factor returned nothing usable for any of the "
            f"{len(codes)} names, which usually means the Tushare token lacks "
            "adj_factor permission. Benching on unadjusted prices is not an "
            "alternative: an ex-date injects a fabricated cross-sectional "
            "return, measured at -47.2% on 300750.SZ 2023-04-26."
        )
    if dropped:
        logger.warning(
            "csi300: dropped %d/%d name(s) with no usable adjustment factors: %s",
            len(dropped),
            len(codes),
            ", ".join(dropped[:10]) + ("..." if len(dropped) > 10 else ""),
        )

    panel = wide_from_fetched(fetched, include_amount=True)
    # CN equity vwap: Tushare ``amount`` is in 千元, ``volume`` in 手. True VWAP
    # = (amount * 1000 CNY) / (volume * 100 shares). Matches
    # ``src.factors.base.vwap(EQUITY_CN)``.
    if "amount" in panel and "volume" in panel:
        from src.factors.base import safe_div

        panel["vwap"] = safe_div(
            panel["amount"] * 1000.0, panel["volume"] * 100.0 + 1.0
        )

    # Restrict each date's cross-section to the names that were index members on
    # that date. Without this the panel carries today's roster back through the
    # whole window, so a name is only present because it survived to the end —
    # every IC is then measured on a set selected with hindsight.
    if membership is not None:
        mask = (
            membership.reindex(columns=panel["close"].columns)
            .reindex(index=panel["close"].index.union(membership.index))
            .ffill()
            .reindex(panel["close"].index)
            .bfill()
            .fillna(False)
            .astype(bool)
        )
        for key, frame in panel.items():
            if isinstance(frame, pd.DataFrame):
                panel[key] = frame.where(mask)

    panel["_meta"] = {
        "universe": "csi300",
        # True only on the degraded path: the hand-picked fallback is a
        # survivor-selected static roster with no point-in-time membership.
        "survivorship_bias": membership is None,
        "pit_membership": membership is not None,
        "degraded": constituent_source != "tushare index_weight",
        "constituent_source": constituent_source,
        "constituent_source_date": constituent_source_date,
        "constituent_count": len(codes),
        # Prices are corporate-action adjusted; raw pro.daily is not.
        "price_adjustment": "qfq",
        "dropped_unadjustable": len(dropped),
        # Sector labels attach later, outside the pickled price panel (see
        # sources.attach_cn_sector); null/0.0 until then, and they stay that way
        # when the loader degrades or the coverage gate refuses the tag.
        "sector_source": None,
        "sector_coverage": 0.0,
    }
    return panel


UNIVERSE = BenchUniverse(
    key="csi300",
    label="CSI 300",
    metadata_tag="equity_cn",
    readiness=readiness,
    load=load_panel,
    column_sources=(CN_VALUATION,),
    sector_attach=attach_cn_sector,
)
