"""Alpha bench orchestrator: registry → universe panel → IC/IR → HTML report.

Benchmarks run on ``csi300``, ``sp500``, or ``nifty100``. The S&P 500 and
NIFTY 100 loaders use current constituent rosters, so their historical panels
are survivorship-biased. CSI 300 uses point-in-time Tushare membership when
available and flags its survivor-selected fallback as degraded. Unknown names
are rejected before data loading. The HTML path is autoescaped via Jinja2, with
manual ``html.escape`` fallback when Jinja2 is absent, plus a strict CSP
``<meta>`` so the report cannot fetch or execute external resources.

Output contract — JSON envelope:
    {"status": "ok"|"error",
     "report_path": str | None,
     "n_alphas_tested": int,
     "n_skipped": int,
     "top": [{"id": ..., "ic_mean": ..., "ir": ..., ...}, ...]}

Cache integrity note: the universe panel cache lives in ``~/.vibe-trading/cache/``
as pickle blobs. Each pickle is paired with a ``<name>.sha256`` sidecar holding a
**keyed HMAC-SHA256 tag** (not a bare digest) computed over the blob. On load we
recompute the tag with the same key and refuse the cache on mismatch before the
``pickle.loads`` call. The key is ``API_AUTH_KEY`` when configured, else a
machine-local random 32-byte secret persisted at ``cache/.hmac_key`` (mode 0600).
Because the tag is keyed, a local attacker who rewrites the pickle cannot forge a
matching sidecar without the secret — so this is an authenticity guard against
local-write RCE via ``pickle.loads``, not merely a corruption check.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backtest.loaders.cn_adjust import apply_qfq as _apply_qfq
from src.agent.tools import BaseTool, FileBoundTool
from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.tools.path_utils import OUTSIDE_WRITE_ROOTS, FileRoots, resolve_output_dir
from src.factors.data_availability import build_availability_contract
from src.factors.research_contract import (
    RESEARCH_MODES,
    RESEARCH_STAGES,
    build_bench_research_contract,
)

logger = logging.getLogger(__name__)

# Date the SP500 constituent list was sampled from Wikipedia (best-effort label
# for the survivorship-bias warning in the bench summary's ``meta`` block).
_SP500_CONSTITUENT_SOURCE_DATE = "2026-05-17"
# Below this share of named sectors the tag is worse than absent: one
# "unknown" bucket demeans as a single group, which is the global fallback
# the alphas already have, but reported as industry neutralization.
_SP500_MIN_SECTOR_COVERAGE = 0.9

# Concurrent Tushare ``pro.daily`` fetches when building CSI300. Free tier
# allows ~200 calls/min; 4 workers stays well under that with a 300-name list.
_CSI300_FETCH_WORKERS = 4

_NIFTY100_SIZE = 100
# Only these fixed reasons may leave the constituent-download boundary.
_NIFTY100_FAILURE_REASONS = (
    "request timed out",
    "HTTP request failed",
    "connection failed",
    "request failed",
    "invalid constituent data",
    "constituent source failed",
)
_NIFTY100_MIN_SECTOR_COVERAGE = _SP500_MIN_SECTOR_COVERAGE  # same 90% gate as sp500
_NIFTY100_CONSTITUENT_URLS = (
    "https://archives.nseindia.com/content/indices/ind_nifty100list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
)


# ---------------------------------------------------------------------------
# Universe + period parsing
# ---------------------------------------------------------------------------

_PERIOD_YEAR = re.compile(r"^(\d{4})-(\d{4})$")
_PERIOD_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})/(\d{4}-\d{2}-\d{2})$")

# Benchmark universe → market metadata tag. Unknown names are rejected before
# cache lookup or data loading.
_UNIVERSE_TAG = {
    "csi300": "equity_cn",
    "sp500": "equity_us",
    "nifty100": "equity_in",
    "hsi": "equity_hk",
}


def _parse_period(period: str) -> tuple[str, str]:
    """Return (start_date, end_date) as YYYY-MM-DD strings."""
    if not isinstance(period, str):
        raise ValueError(f"period must be string, got {type(period).__name__}")
    m = _PERIOD_DATE.match(period)
    if m:
        start, end = m.group(1), m.group(2)
    else:
        m = _PERIOD_YEAR.match(period)
        if m:
            start, end = f"{m.group(1)}-01-01", f"{m.group(2)}-12-31"
        else:
            raise ValueError(
                f"period {period!r} must be YYYY-YYYY or YYYY-MM-DD/YYYY-MM-DD"
            )
    # Match backtest loaders.validate_date_range: reject inverted ranges.
    if pd.Timestamp(start) > pd.Timestamp(end):
        raise ValueError(f"start_date ({start}) > end_date ({end})")
    return start, end


def _load_universe_panel(
    universe: str, period: str, *, use_cache: bool = True
) -> dict[str, pd.DataFrame]:
    """Load OHLCV(+amount, +vwap) wide panel for the requested universe.

    Returns a dict keyed by panel column (open/high/low/close/volume/amount/vwap)
    where each value is a wide ``pd.DataFrame`` indexed by date (DatetimeIndex)
    with one column per instrument.

    Args:
        universe: ``csi300`` | ``sp500`` | ``nifty100`` | ``hsi``. ``btc-usdt`` is
            single-asset and rejected before cache or data access.
        period: ``YYYY-YYYY`` or ``YYYY-MM-DD/YYYY-MM-DD``.
        use_cache: When True (default) reuse a pickle in
            ``~/.vibe-trading/cache/`` if the same universe+period was fetched
            before. Set to False to force a re-fetch.

    Raises:
        ValueError: Unsupported universe or invalid period.
        RuntimeError: ``TUSHARE_TOKEN`` unset when csi300 is requested.
    """
    if universe == "btc-usdt":
        raise ValueError(
            "btc-usdt is single-asset; cross-sectional IC needs >=2 instruments. "
            "Supported bench universes: csi300, sp500, nifty100."
        )
    if universe not in _UNIVERSE_TAG:
        raise ValueError(
            f"universe {universe!r} not recognized; expected one of {sorted(_UNIVERSE_TAG)}"
        )
    start, end = _parse_period(period)

    cache_dir = get_runtime_root() / "cache"
    cache_universe = universe
    hsi_roster = None
    if universe == "hsi":
        from src.tools.hsi_universe import cache_identity
        # Revalidate current membership even on a price-cache hit.
        hsi_roster = _fetch_hsi_constituents()
        cache_universe = f"hsi_v4_{cache_identity(hsi_roster)}"
    cache_path = cache_dir / f"{cache_universe}_{start}_{end}.pkl"
    if use_cache and cache_path.is_file():
        cached = _read_pickle_cache(cache_path)
        if cached is not None:
            logger.info("universe %s: loaded from cache %s", universe, cache_path)
            return cached

    if universe == "csi300":
        panel = _load_csi300_panel(start, end)
    elif universe == "sp500":
        panel = _load_sp500_panel(start, end)
    elif universe == "nifty100":
        panel = _load_nifty100_panel(start, end)
    elif universe == "hsi":
        panel = _load_hsi_panel(start, end, constituents=hsi_roster)
    else:  # pragma: no cover — guarded above
        raise ValueError(f"unhandled universe {universe!r}")

    if not panel or "close" not in panel or panel["close"].empty:
        raise RuntimeError(
            f"universe {universe!r} produced empty panel for {start}..{end}; "
            "check network / token / date range"
        )

    if use_cache:
        _write_pickle_cache(cache_dir, cache_path, panel)

    return panel


def _sha256_path(cache_path: Path) -> Path:
    return cache_path.with_suffix(cache_path.suffix + ".sha256")


def _cache_hmac_key(cache_dir: Path) -> bytes:
    """Return the secret backing the cache sidecar HMAC.

    Priority: ``API_AUTH_KEY`` (UTF-8) when configured, else a persisted
    machine-local 32-byte random key. The fallback is required because an empty
    HMAC key would let any local attacker forge a matching sidecar for a
    malicious pickle — defeating the whole point of the tag.
    """
    configured = get_env_config().api.api_auth_key.strip()
    if configured:
        return configured.encode("utf-8")

    key_path = cache_dir / ".hmac_key"
    try:
        return bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass

    key = secrets.token_bytes(32)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        # O_EXCL + mode 0600 from creation: a concurrent writer can't race us
        # into a world-readable key, and we never widen perms after the fact.
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, key.hex().encode("utf-8"))
        finally:
            os.close(fd)
    except FileExistsError:
        try:
            return bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return key
    except OSError as exc:
        logger.warning("hmac key persist failed (%s); using ephemeral key", exc)
    return key


def _cache_mac(key: bytes, blob: bytes) -> str:
    """Keyed HMAC-SHA256 authentication tag (hex) for a cache blob."""
    return hmac.new(key, blob, hashlib.sha256).hexdigest()


def _read_pickle_cache(cache_path: Path) -> dict[str, pd.DataFrame] | None:
    """Load a pickle cache, authenticating its keyed HMAC sidecar. None on failure.

    The HMAC is verified before ``pickle.loads`` so a locally-tampered blob whose
    sidecar was forged without the secret is rejected, never deserialized.
    """
    import pickle

    sidecar = _sha256_path(cache_path)
    try:
        blob = cache_path.read_bytes()
    except OSError as exc:
        logger.warning("cache read failed (%s); refetching", exc)
        return None

    if not sidecar.is_file():
        logger.warning(
            "cache sidecar %s missing; refusing stale cache and refetching",
            sidecar.name,
        )
        return None
    try:
        expected = sidecar.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("cache sidecar read failed (%s); refetching", exc)
        return None
    actual = _cache_mac(_cache_hmac_key(cache_path.parent), blob)
    if not _hashes_equal(expected, actual):
        logger.warning(
            "cache integrity mismatch for %s (expected %s..., got %s...); refetching",
            cache_path.name, expected[:12], actual[:12],
        )
        return None

    try:
        cached = pickle.loads(blob)  # noqa: S301 — local cache, HMAC-authenticated above
    except Exception as exc:  # noqa: BLE001 — degrade to fresh fetch
        logger.warning("cache unpickle failed (%s); refetching", exc)
        return None
    if not isinstance(cached, dict) or "close" not in cached:
        logger.warning("cache %s has unexpected shape; refetching", cache_path.name)
        return None
    return cached


def _write_pickle_cache(
    cache_dir: Path, cache_path: Path, panel: dict[str, Any]
) -> None:
    """Pickle ``panel`` + write its keyed HMAC sidecar. Failures are non-fatal."""
    import pickle

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        blob = pickle.dumps(panel, protocol=pickle.HIGHEST_PROTOCOL)
        cache_path.write_bytes(blob)
        _sha256_path(cache_path).write_text(
            _cache_mac(_cache_hmac_key(cache_dir), blob), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 — cache miss is non-fatal
        logger.warning("cache write failed: %s", exc)


def _hashes_equal(a: str, b: str) -> bool:
    """Constant-time comparison of two hex authentication tags."""
    return hmac.compare_digest(a.strip().lower(), b.strip().lower())


# ---------------------------------------------------------------------------
# Universe loaders
# ---------------------------------------------------------------------------


_CSI300_FALLBACK_CODES = [
    # Blue-chip A-share representatives — used only when index_weight fails.
    # Hand-picked across sectors so a degraded run still gives diverse signal.
    "600519.SH", "601318.SH", "600036.SH", "000333.SZ", "000858.SZ",
    "601166.SH", "600276.SH", "601398.SH", "601288.SH", "600030.SH",
    "600887.SH", "601012.SH", "601888.SH", "000651.SZ", "600028.SH",
    "601628.SH", "600000.SH", "601088.SH", "601857.SH", "600009.SH",
    "601899.SH", "002594.SZ", "600585.SH", "300750.SZ", "601658.SH",
    "600048.SH", "601138.SH", "601668.SH", "000001.SZ", "000002.SZ",
]


# Hand-picked US large-cap representatives. Used when Wikipedia fetch fails.
_SP500_FALLBACK_CODES = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "BRK-B",
    "JPM", "JNJ", "V", "PG", "UNH", "MA", "HD", "XOM", "LLY", "MRK",
    "PEP", "KO", "ABBV", "AVGO", "CVX", "WMT", "COST", "ADBE", "MCD",
    "CRM", "ACN", "BAC", "TMO", "ORCL", "CSCO", "ABT", "WFC", "DHR",
    "VZ", "PFE", "INTC", "DIS", "CMCSA", "AMD", "TXN", "PM", "QCOM",
    "NEE", "RTX", "HON", "T", "IBM",
]


def _load_csi300_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """CSI 300 panel via Tushare. Includes ``amount`` (required by gtja191).

    Constituents are taken from the most recent ``index_weight`` snapshot in
    the requested window; if that call fails we degrade to a 30-name
    blue-chip fallback so the bench still runs.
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
        codes = list(_CSI300_FALLBACK_CODES)
        constituent_source = "hand-picked fallback"
        constituent_source_date = None
        logger.warning("csi300: using %d-name fallback (degraded run)", len(codes))

    # Fetch raw daily in parallel — we need ``amount`` which the standard
    # loader drops. Tushare's free tier permits ~200 calls/min so 4 concurrent
    # workers is comfortably under the rate limit even for a full 300-name list.
    def _fetch_one(code: str) -> tuple[str, pd.DataFrame | None]:
        df = _retry(lambda: managed_reader(pro.daily)(ts_code=code, start_date=sd, end_date=ed))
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
        factor = _retry(lambda: managed_reader(pro.adj_factor)(ts_code=code, start_date=sd, end_date=ed))
        return code, _apply_qfq(df, factor)

    fetched: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=_CSI300_FETCH_WORKERS) as pool:
        futures = [pool.submit(_fetch_one, code) for code in codes]
        for fut in as_completed(futures):
            try:
                code, frame = fut.result()
            except Exception as exc:  # noqa: BLE001 — _retry already logged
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

    panel = _wide_from_fetched(fetched, include_amount=True)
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
        # _attach_sector_column); null/0.0 until then, and they stay that way
        # when the loader degrades or the coverage gate refuses the tag.
        "sector_source": None,
        "sector_coverage": 0.0,
    }
    return panel


def _fetch_hsi_constituents() -> tuple[list[str], dict[str, str], dict]:
    """Fetch the strict revision-dated HSI benchmark roster without fallback."""
    from src.tools.hsi_universe import fetch_benchmark_constituents

    return fetch_benchmark_constituents()


def _load_hsi_panel(start: str, end: str, *, constituents=None) -> dict:
    """Use existing HK data loaders without changing market/execution engines."""
    from src.tools.hsi_panel import load_hsi_panel

    return load_hsi_panel(
        start,
        end,
        constituents_loader=(
            (lambda: constituents)
            if constituents is not None
            else _fetch_hsi_constituents
        ),
        wide_builder=_wide_from_fetched,
        retry=_retry,
        min_sector_coverage=_SP500_MIN_SECTOR_COVERAGE,
    )


def _load_sp500_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """SP500 panel via the shared per-symbol loader fallback. Adds vwap = (O+H+L+C)/4 fallback for alpha101.

    Survivorship-bias warning: ``_fetch_sp500_constituents`` returns Wikipedia's
    *current* member list, not a point-in-time snapshot. Names that dropped out
    of the index during ``start..end`` (delistings, mergers, downgrades) are
    silently excluded — so IC stats are biased upward. The caller (bench
    runner) surfaces this in the bench summary's ``meta`` block via the
    ``_meta`` panel key set below.
    """
    codes, sectors = _fetch_sp500_constituents()
    constituent_source = "wikipedia"
    constituent_source_date: str | None = _SP500_CONSTITUENT_SOURCE_DATE
    if not codes:
        codes = list(_SP500_FALLBACK_CODES)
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

    panel = _wide_from_fetched(fetched, include_amount=False)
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
        if sector_coverage >= _SP500_MIN_SECTOR_COVERAGE:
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
                _SP500_MIN_SECTOR_COVERAGE * 100,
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


def _fetch_sp500_constituents() -> tuple[list[str], dict[str, str]]:
    """Pull current S&P 500 tickers and GICS sectors from Wikipedia.

    The sector labels ride along in the table we already request, so the 19
    industry-neutralized alpha101 alphas cost no extra call. Returns
    ``([], {})`` on any failure.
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


def _fetch_nifty100_constituents() -> tuple[list[str], dict[str, Any]]:
    """Read the current official roster, with an explicitly labelled mirror fallback.

    Returns:
        Project-style NSE symbols and source/retrieval evidence. The CSV has no
        membership effective date: retrieval time must not imply point-in-time
        membership. No hand-picked or stale subset is substituted.

    Raises:
        RuntimeError: Both official endpoints fail transport or roster validation.
    """
    import io

    import requests

    failures: list[dict[str, str]] = []
    for url in _NIFTY100_CONSTITUENT_URLS:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "Vibe-Trading/0.1 (NIFTY 100 research bench)"},
                timeout=20,
            )
            response.raise_for_status()
            raw = response.content
            table = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
            table.columns = table.columns.str.strip()
            if "Symbol" not in table.columns:
                raise ValueError("Official roster is missing the Symbol column")
            codes = []
            for value in table["Symbol"]:
                symbol = value.strip().upper()
                # Existing India loaders use .NS verbatim; preserve '&' and '-'.
                symbol = symbol.removesuffix(".NS")
                if not re.fullmatch(r"[A-Z0-9][A-Z0-9&-]*", symbol):
                    raise ValueError("Official roster contains an invalid NSE symbol")
                codes.append(f"{symbol}.NS")
            if len(codes) != _NIFTY100_SIZE or len(set(codes)) != _NIFTY100_SIZE:
                raise ValueError("Expected 100 distinct NIFTY 100 symbols")
            if (
                "Series" in table
                and not table["Series"].str.strip().str.upper().eq("EQ").all()
            ):
                raise ValueError("Official roster contains a non-EQ series")
            industries = {}
            if "Industry" in table:
                for code, value in zip(codes, table["Industry"]):
                    label = value.strip()
                    if label.casefold() not in {
                        "",
                        "nan",
                        "n/a",
                        "na",
                        "none",
                        "null",
                        "unknown",
                    }:
                        industries[code] = label
            retrieved_at = datetime.now(timezone.utc).isoformat()
            return codes, {
                "constituent_source": url,
                "constituent_source_date": retrieved_at[:10],
                "constituent_date_basis": "retrieval date, not membership effective date",
                "constituent_effective_date": None,
                "constituent_retrieved_at": retrieved_at,
                "constituent_sha256": hashlib.sha256(raw).hexdigest(),
                "constituent_count": len(codes),
                "constituent_fallback_used": bool(failures),
                "constituent_fallback_policy": "official NSE Indices mirror; never a subset",
                "constituent_fetch_failures": failures,
                "constituent_industries": industries,
                "constituent_industry_column_present": "Industry" in table,
            }
        except Exception as exc:  # noqa: BLE001 — untrusted source/parser boundary
            # Never serialize exception text, URLs, response bodies or type names.
            if isinstance(exc, requests.Timeout):
                reason = "request timed out"
            elif isinstance(exc, requests.HTTPError):
                reason = "HTTP request failed"
            elif isinstance(exc, requests.ConnectionError):
                reason = "connection failed"
            elif isinstance(exc, requests.RequestException):
                reason = "request failed"
            elif isinstance(exc, ValueError):
                reason = "invalid constituent data"
            else:
                reason = "constituent source failed"
            failures.append({"source": url, "error": reason})
            logger.warning("nifty100 constituent source %s failed: %s", url, reason)
    raise RuntimeError(
        "NIFTY 100 constituents unavailable from both official sources; "
        "no substitute universe was loaded: "
        + "; ".join(item["error"] for item in failures)
    )


def _attach_nifty100_context(
    panel: dict[str, Any], constituent_meta: dict[str, Any]
) -> dict[str, Any]:
    """Attach current NSE Industry tags and explicitly approximate VWAP.

    Args:
        panel: Fresh observed price matrices, optionally with provider VWAP.
            OHLC values are never filled or changed.
        constituent_meta: Official CSV evidence and normalized Industry mapping.

    Returns:
        Classification coverage/provenance and VWAP derivation metadata. Sector
        labels are constant over the panel and are not historical memberships.
        Existing provider VWAP cells take precedence; missing cells use OHLC4
        only when all four observed prices are available.
    """
    close = panel["close"]
    industries = constituent_meta.get("constituent_industries", {})
    labels = [industries.get(str(code), "") for code in close.columns]
    coverage = sum(bool(label) for label in labels) / len(labels)
    sector_attached = coverage >= _NIFTY100_MIN_SECTOR_COVERAGE
    if sector_attached:
        panel["sector"] = pd.DataFrame(
            np.repeat(
                np.array([label or "UNKNOWN" for label in labels], dtype=object)[
                    None, :
                ],
                len(close.index),
                axis=0,
            ),
            index=close.index,
            columns=close.columns,
        )
    else:
        logger.warning(
            "nifty100: sector coverage %.1f%% below %.0f%%; sector-dependent alphas will skip",
            coverage * 100,
            _NIFTY100_MIN_SECTOR_COVERAGE * 100,
        )

    provided = panel.get("vwap")
    provided_count = int(provided.notna().sum().sum()) if provided is not None else 0
    derived_count = 0
    if all(field in panel for field in ("open", "high", "low", "close")):
        # Ordinary addition propagates NaNs: never average only available fields.
        approximate = (panel["open"] + panel["high"] + panel["low"] + close) / 4.0
        panel["vwap"] = (
            provided.combine_first(approximate) if provided is not None else approximate
        )
        derived_count = int(panel["vwap"].notna().sum().sum()) - provided_count
    vwap_count = int(panel["vwap"].notna().sum().sum()) if "vwap" in panel else 0
    source = (
        "provider_with_ohlc4_fallback"
        if provided_count and derived_count
        else (
            "ohlc4_approximation"
            if derived_count
            else "shared_loader_provided" if provided_count else None
        )
    )
    return {
        "sector_source": (
            constituent_meta["constituent_source"] if sector_attached else None
        ),
        "sector_source_column": "Industry" if sector_attached else None,
        "sector_source_date": (
            constituent_meta["constituent_source_date"] if sector_attached else None
        ),
        "sector_source_sha256": (
            constituent_meta["constituent_sha256"] if sector_attached else None
        ),
        "sector_classification": "NSE Industry" if sector_attached else None,
        "sector_point_in_time": False,
        "sector_coverage": coverage,
        "sector_covered_instruments": sum(bool(label) for label in labels),
        "sector_total_instruments": len(labels),
        "sector_coverage_threshold": _NIFTY100_MIN_SECTOR_COVERAGE,
        "sector_group_count": len({label for label in labels if label}),
        "sector_unknown_symbols": [
            str(code) for code, label in zip(close.columns, labels) if not label
        ],
        "vwap_source": source,
        "field_sources": {"vwap": source} if source else {},
        "vwap_formula": "(open + high + low + close) / 4" if derived_count else None,
        "vwap_approximation": bool(derived_count),
        "vwap_approximation_is_exchange_observation": False,
        "vwap_provided_cells": provided_count,
        "vwap_approximate_cells": derived_count,
        "vwap_missing_cells": close.size - vwap_count,
        "vwap_note": "OHLC4 fallback is calculated, not observed exchange VWAP; provided values are not independently exchange-verified.",
    }


def _load_nifty100_panel(start: str, end: str) -> dict[str, Any]:
    """Load current NIFTY 100 members through the shared India price infrastructure.

    Args:
        start: Inclusive research start, following the shared loader contract.
        end: Research end, passed unchanged to the shared loader.

    Returns:
        Observed wide OHLCV frames plus provenance and survivorship metadata.
        Gaps remain NaN. Current NSE Industry labels use the shared coverage gate;
        missing VWAP uses explicitly labelled OHLC4, never filled OHLC prices.

    Raises:
        RuntimeError: Constituents are unavailable or fewer than two prices load.
    """
    from src.market_data import fetch_market_data, get_loader

    codes, constituent_meta = _fetch_nifty100_constituents()
    response = fetch_market_data(
        codes=codes,
        start_date=start,
        end_date=end,
        source="auto",
        include_provenance=True,
        as_frames=True,
        loader_resolver=get_loader,
    )
    unexpected = {code for code in response if not code.startswith("_")} - set(codes)
    if unexpected:
        raise RuntimeError(
            "Shared loader returned instruments outside the NIFTY 100 request"
        )
    fetched = {
        code: response[code]
        for code in codes
        if isinstance(response.get(code), pd.DataFrame)
        and "close" in response[code]
        and response[code]["close"].notna().any()
    }
    missing = sorted(set(codes) - set(fetched) | set(response.get("_unresolved", [])))
    panel = _wide_from_fetched(fetched, include_amount=False)
    if "close" not in panel or panel["close"].shape[1] < 2:
        raise RuntimeError(
            "NIFTY 100 price loading produced fewer than two usable instruments"
        )
    provided_vwap = {
        code: frame["vwap"] for code, frame in fetched.items() if "vwap" in frame
    }
    if provided_vwap:
        panel["vwap"] = (
            pd.concat(provided_vwap, axis=1)
            .reindex(
                index=panel["close"].index,
                columns=panel["close"].columns,
            )
            .astype(float)
        )
    context_meta = _attach_nifty100_context(panel, constituent_meta)
    provenance = response.get("_provenance", {})
    panel["_meta"] = {
        **constituent_meta,
        "universe": "nifty100",
        "universe_tag": "equity_in",
        "currency": "INR",
        "requested_instruments": len(codes),
        "fetched_instruments": len(fetched),
        "missing_instruments": missing,
        "data_diagnostics": response.get("_diagnostics", {}),
        "price_provenance": provenance,
        "price_sources": sorted({item["source"] for item in provenance.values()}),
        "missing_observations": {
            field: {str(code): int(count) for code, count in frame.isna().sum().items()}
            for field, frame in panel.items()
        },
        "missing_fields": [
            field
            for field in ("open", "high", "low", "close", "volume")
            if field not in panel
        ],
        "survivorship_bias": True,
        "point_in_time_membership": False,
        "degraded": bool(missing) or constituent_meta["constituent_fallback_used"],
        **context_meta,
    }
    logger.warning(
        "NIFTY 100 uses current constituents; historical results are survivorship-biased"
    )
    return panel


def _wide_from_fetched(
    fetched: dict[str, pd.DataFrame], *, include_amount: bool
) -> dict[str, pd.DataFrame]:
    """Stack per-code OHLCV frames into wide panels keyed by field."""
    if not fetched:
        return {}
    all_dates = sorted(set().union(*(df.index for df in fetched.values())))
    if not all_dates:
        return {}
    all_codes = sorted(fetched.keys())
    date_index = pd.DatetimeIndex(all_dates)
    fields = ["open", "high", "low", "close", "volume"]
    if include_amount:
        fields.append("amount")

    panel: dict[str, pd.DataFrame] = {}
    for field in fields:
        present = {
            code: df[field] for code, df in fetched.items() if field in df.columns
        }
        if not present:
            continue
        # pd.concat over a dict of Series gives a wide frame with codes as
        # columns in one pass — avoids the per-code reindex+DataFrame build.
        wide = pd.concat(present, axis=1)
        wide = wide.reindex(index=date_index, columns=all_codes)
        panel[field] = wide.astype(float)
    return panel


def _retry(fn, *, tries: int = 3, base_delay: float = 1.0):
    """Call ``fn`` up to ``tries`` times with exponential backoff."""
    import time

    last_exc: Exception | None = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — recoverable network errors
            last_exc = exc
            if attempt == tries - 1:
                break
            delay = base_delay * (2 ** attempt)
            logger.debug("retry %d/%d after %.1fs: %s", attempt + 1, tries, delay, exc)
            time.sleep(delay)
    if last_exc is not None:
        logger.warning("retry exhausted: %s", last_exc)
    return None


# ---------------------------------------------------------------------------
# Per-alpha IC bench
# ---------------------------------------------------------------------------


def _validate_bench_data_requirements(registry: Any, alpha_ids: list[str], universe: str) -> list[str]:
    """Validate known universe constraints before making data requests.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors to evaluate.
        universe: Requested stock universe.

    Returns:
        Required fundamental column names.

    Raises:
        ValueError: If US-only SEC inputs are requested from another universe.
    """
    columns = sorted({column for aid in alpha_ids
                      for column in (registry.get(aid).meta or {}).get("columns_required", [])
                      if column.startswith("fund:")})
    if columns and universe != "sp500":
        raise ValueError("Fundamental factor evaluation currently uses SEC US filings. Choose the S&P 500 universe.")
    return columns


def _split_alphas_by_universe_support(
    registry: Any, alpha_ids: list[str], universe: str
) -> tuple[list[str], list[str]]:
    """Split the selection into (benchable, excluded) for this universe.

    ``fund:*`` inputs are served from SEC US filings, which only the sp500
    panel carries; on any other universe the declaring alphas are excluded
    with disclosure instead of failing the whole bench — the mirror of the
    sp500 path, where CN ``val:*`` alphas SkipAlpha cleanly on missing
    columns. ``_validate_bench_data_requirements`` remains the backstop for
    callers that bypass this split.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors selected for the bench.
        universe: Requested stock universe.

    Returns:
        ``(kept, excluded)`` — alphas benchable on this universe, and alphas
        excluded because they declare ``fund:*`` columns off sp500.
    """
    if universe == "sp500":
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


def _val_columns_required(registry: Any, alpha_ids: list[str], panel: dict) -> list[str]:
    """Collect declared ``val:*`` columns missing from the panel.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors to evaluate.
        panel: Observed price panel.

    Returns:
        Sorted ``val:*`` column names not already present in the panel.
    """
    return sorted({column for aid in alpha_ids
                   for column in (registry.get(aid).meta or {}).get("columns_required", [])
                   if column.startswith("val:") and column not in panel})


def _attach_valuation_columns(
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


# Same gate as _SP500_MIN_SECTOR_COVERAGE, same reasoning: a mostly-unlabelled
# panel would z-score one big bucket, which is the global cross-section wearing
# an industry-neutral label. Below the gate the tag stays off and the
# requires_sector alphas SkipAlpha cleanly.
_CSI300_MIN_SECTOR_COVERAGE = 0.9


def _attach_sector_column(enriched: dict, panel: dict, start: str, end: str) -> dict:
    """Attach PIT SW2021 L1 industry labels as ``sector`` for a CN universe.

    The csi300 counterpart of the sp500 Wikipedia-GICS attach: labels come
    from tushare ``index_member_all`` (point-in-time via in_date/out_date),
    align to the price panel and inherit its PIT membership mask through
    ``.where(close.notna())`` — the same trick the ``val:*`` attach uses.
    Attached here, not in ``_load_csi300_panel``, so the labels never enter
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
    if coverage < _CSI300_MIN_SECTOR_COVERAGE:
        logger.warning(
            "csi300: sector coverage %.1f%% below %.0f%% — leaving the tag off so "
            "industry-neutralized alphas skip rather than z-score one bucket",
            coverage * 100,
            _CSI300_MIN_SECTOR_COVERAGE * 100,
        )
    else:
        enriched["sector"] = sector
    enriched["_meta"] = {
        **enriched.get("_meta", {}),
        "sector_source": "tushare index_member_all SW2021 L1" if "sector" in enriched else None,
        "sector_coverage": round(coverage, 4),
    }
    return enriched


def _prepare_bench_panel(registry: Any, alpha_ids: list[str], panel: dict, universe: str, period: str) -> dict:
    """Load only the declared PIT fundamental inputs for the selected factors.

    Args:
        registry: Registry holding the factors being evaluated.
        alpha_ids: Selected factor identifiers.
        panel: Observed price panel; never mutated or filled with invented values.
        universe: Stock universe; SEC fundamentals currently cover US stocks,
            ``val:*`` daily valuation columns and the PIT ``sector`` tag cover
            the CN universe only — other universes skip them and declaring
            alphas SkipAlpha.
        period: Requested historical period.

    Returns:
        A panel including the required fundamental columns and, when a
        selected csi300 alpha declares ``requires_sector``, the ``sector``
        label frame.

    Raises:
        ValueError: If SEC inputs are requested for a non-US universe, or a
            ``val:`` field is outside the daily_basic whitelist.
        RuntimeError: If fewer than two stocks have the required financial inputs.
    """
    columns = [column for column in _validate_bench_data_requirements(registry, alpha_ids, universe) if column not in panel]
    val_columns = _val_columns_required(registry, alpha_ids, panel) if universe == "csi300" else []
    needs_sector = (
        universe == "csi300"
        and "sector" not in panel
        and any((registry.get(aid).meta or {}).get("requires_sector") for aid in alpha_ids)
    )
    if not columns and not val_columns and not needs_sector:
        return panel

    start, end = _parse_period(period)
    close = panel["close"]
    enriched = dict(panel)
    if columns:
        from backtest.loaders.fundamentals_loader import load_fundamental_panel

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
    if val_columns:
        enriched = _attach_valuation_columns(enriched, panel, val_columns, start, end)
    if needs_sector:
        enriched = _attach_sector_column(enriched, panel, start, end)
    return enriched


# Cap for the tool-level bench horizon parameter: 252 bars ≈ one trading year.
# Beyond that a typical bench period leaves almost no non-overlapping IC
# samples, so the t-stat stops meaning anything.
_MAX_HORIZON = 252


def _validate_horizon(value: Any) -> int:
    """Validate the bench ``horizon`` parameter (integer, 1.._MAX_HORIZON).

    ``None`` is treated as "not supplied" and defaults to 1, matching how
    ``run_alpha_bench`` tolerates absent optional kwargs.
    """
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"horizon must be an integer between 1 and {_MAX_HORIZON}, got {value!r}"
        )
    if not 1 <= value <= _MAX_HORIZON:
        raise ValueError(
            f"horizon must be an integer between 1 and {_MAX_HORIZON}, got {value}"
        )
    return value


def _compute_forward_returns(panel: dict[str, pd.DataFrame], horizon: int = 1) -> pd.DataFrame:
    """Forward simple returns over ``horizon`` bars, aligned to the factor timestamp.

    ``horizon=1`` keeps the historical next-bar formula byte-for-byte. For
    ``horizon=h > 1`` the return at row t is ``close[t+h]/close[t] - 1``,
    sampled non-overlapping and end-anchored (see the inline comment) so the
    naive-iid t-stat downstream stays honest.
    """
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:
        raise ValueError(f"horizon must be an integer >= 1, got {horizon!r}")
    close = panel.get("close")
    if close is None:
        raise ValueError("panel missing 'close' — cannot derive forward returns")
    if horizon == 1:
        # Next-period return aligned to current row (use t+1 close, shift back).
        fwd = close.pct_change(fill_method=None).shift(-1)
        return fwd
    # h-bar return aligned to row t: close[t+h]/close[t] - 1. Deliberately no
    # pct_change/ffill anywhere: a NaN close at t or t+h must yield a NaN
    # return, so halted names never bridge a return across a missing bar.
    fwd = (close.shift(-horizon) / close) - 1
    # Sample non-overlapping windows anchored to the END of the frame: keep
    # row t iff (n_rows - 1 - t) % h == 0, so the most recent complete window
    # is always sampled. Overlapping h-bar windows share h-1 bars of price
    # data, which autocorrelates consecutive ICs and inflates the naive-iid
    # t-stat by ~sqrt(h); keeping every h-th row removes that dominant
    # mechanical inflation, so the existing t_stat/categorise math is a
    # defensible approximation (standard monthly-IC practice). Residual
    # autocorrelation from persistent factor exposures is not modeled.
    n_rows = len(fwd.index)
    if n_rows:
        positions = np.arange(n_rows)
        drop = ((n_rows - 1 - positions) % horizon) != 0
        if drop.any():
            fwd.iloc[drop] = np.nan
    return fwd


def _bench_one_alpha(
    registry: Any,
    alpha_id: str,
    panel: dict[str, pd.DataFrame],
    return_df: pd.DataFrame,
) -> dict[str, Any]:
    """Compute IC stats for one alpha. Returns a dict, may raise SkipAlpha / RegistryError."""
    from src.factors.factor_analysis_core import compute_ic_series  # local import

    factor_df = registry.compute(alpha_id, panel)
    ic_series = compute_ic_series(factor_df, return_df)
    if len(ic_series) < 2:
        raise RuntimeError(
            f"{alpha_id}: insufficient IC observations (need at least 2)"
        )
    ic_mean = float(ic_series.mean())
    ic_std = float(ic_series.std())
    ir = ic_mean / ic_std if ic_std > 0 else 0.0
    ic_pos = float((ic_series > 0).mean())
    alpha = registry.get(alpha_id)
    meta = alpha.meta or {}
    return {
        "id": alpha_id,
        "zoo": alpha.zoo,
        "theme": meta.get("theme", []),
        "formula_latex": meta.get("formula_latex", ""),
        "ic_mean": round(ic_mean, 6),
        "ic_std": round(ic_std, 6),
        "ir": round(ir, 4),
        "ic_positive_ratio": round(ic_pos, 4),
        "ic_count": int(len(ic_series)),
    }


def _select_alpha_ids(
    registry: Any, *, alpha_id: str | None, zoo: str | None
) -> list[str]:
    if alpha_id and zoo:
        raise ValueError("alpha_id and zoo are mutually exclusive")
    if alpha_id:
        registry.get(alpha_id)  # raises KeyError if unknown
        return [alpha_id]
    if zoo:
        return registry.list(zoo=zoo)
    return registry.list()


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

_CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" "
    "content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'none'\">"
)

_REPORT_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 2em;
       color: #222; background: #fafafa; }
h1, h2 { color: #111; }
table { border-collapse: collapse; width: 100%; background: #fff; }
th, td { padding: .5em .75em; border-bottom: 1px solid #e5e5e5; text-align: left; }
th { background: #f0f0f0; }
.meta { color: #666; font-size: .9em; margin-bottom: 1.5em; }
.formula { font-family: monospace; background: #f4f4f4; padding: .25em .5em; }
.skipped { color: #a33; font-size: .9em; }
.bias-warning { background: #fff4e5; border: 1px solid #e0a800; border-left-width: 4px;
       color: #7a4d00; padding: .75em 1em; margin-bottom: 1.5em; font-size: .95em; }
"""

_JINJA_TEMPLATE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
{{ csp | safe }}
<title>Alpha Bench Report</title>
<style>{{ css }}</style>
</head><body>
<h1>Alpha Bench Report</h1>
<div class="meta">
  Generated {{ generated_at }} &middot; Universe {{ universe }} &middot;
  Period {{ period }} &middot; {{ n_alphas_tested }} tested, {{ n_skipped }} skipped
</div>
{% if meta and meta.survivorship_bias %}
<div class="bias-warning">
  <strong>Survivorship bias:</strong> universe membership is the current constituent
  list{% if meta.constituent_source %} ({{ meta.constituent_source }}{% if meta.constituent_source_date %}, as of {{ meta.constituent_source_date }}{% endif %}){% endif %},
  so delisted and removed names are absent. IC statistics in this report are biased upward.
</div>
{% endif %}

<h2>Top {{ top|length }} by IR</h2>
<table>
<tr><th>#</th><th>Alpha ID</th><th>Zoo</th><th>Theme</th>
    <th>IC mean</th><th>IC std</th><th>IR</th><th>IC+ ratio</th><th>N</th></tr>
{% for row in top %}
<tr>
  <td>{{ loop.index }}</td>
  <td>{{ row.id }}</td>
  <td>{{ row.zoo }}</td>
  <td>{{ row.theme | join(", ") }}</td>
  <td>{{ "%.4f"|format(row.ic_mean) }}</td>
  <td>{{ "%.4f"|format(row.ic_std) }}</td>
  <td>{{ "%.4f"|format(row.ir) }}</td>
  <td>{{ "%.4f"|format(row.ic_positive_ratio) }}</td>
  <td>{{ row.ic_count }}</td>
</tr>
{% endfor %}
</table>

{% if strict %}
<h2>Strict gate</h2>
<div class="meta">
  Alpha t-stats against the same-universe random control. The strict gate
  decides on these, not on IC.
</div>
<table>
<tr><th>Alpha ID</th><th>alpha_t full</th><th>alpha_t train</th>
    <th>alpha_t test</th><th>random IC mean</th><th>Category</th></tr>
{% for row in top %}
<tr>
  <td>{{ row.id }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_full')) if row.get('alpha_t_full') is not none else "n/a" }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_train')) if row.get('alpha_t_train') is not none else "n/a" }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_test')) if row.get('alpha_t_test') is not none else "n/a" }}</td>
  <td>{{ "%.6f"|format(row.get('random_ic_mean')) if row.get('random_ic_mean') is not none else "n/a" }}</td>
  <td>{{ row.category }}</td>
</tr>
{% endfor %}
</table>
{% endif %}

<h2>Formulas</h2>
<table>
<tr><th>Alpha ID</th><th>Formula (LaTeX source)</th></tr>
{% for row in top %}
<tr><td>{{ row.id }}</td><td class="formula">{{ row.formula_latex }}</td></tr>
{% endfor %}
</table>

{% if failures %}
<h2 class="skipped">Skipped / Failed ({{ failures|length }} shown)</h2>
<table>
<tr><th>Alpha ID</th><th>Reason</th></tr>
{% for f in failures %}
<tr><td>{{ f.alpha_id }}</td><td>{{ f.reason }}</td></tr>
{% endfor %}
</table>
{% endif %}
</body></html>
"""


def _render_html(context: dict[str, Any]) -> str:
    """Render with Jinja2 autoescape if available; else manual ``html.escape``."""
    try:
        from jinja2 import Environment, select_autoescape

        env = Environment(autoescape=select_autoescape(["html", "xml"]))
        return env.from_string(_JINJA_TEMPLATE).render(**context)
    except ImportError:
        return _render_html_manual(context)


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _render_html_manual(ctx: dict[str, Any]) -> str:
    """Hand-rolled fallback. Every interpolated value goes through html.escape."""
    parts: list[str] = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        _CSP,
        f"<title>Alpha Bench Report</title><style>{_REPORT_CSS}</style></head><body>",
        "<h1>Alpha Bench Report</h1>",
        "<div class=\"meta\">Generated ",
        _esc(ctx["generated_at"]),
        " &middot; Universe ",
        _esc(ctx["universe"]),
        " &middot; Period ",
        _esc(ctx["period"]),
        f" &middot; {int(ctx['n_alphas_tested'])} tested, {int(ctx['n_skipped'])} skipped",
        "</div>",
    ]
    _meta = ctx.get("meta") or {}
    if _meta.get("survivorship_bias"):
        source = _meta.get("constituent_source")
        as_of = _meta.get("constituent_source_date")
        provenance = ""
        if source:
            provenance = f" ({_esc(source)}"
            provenance += f", as of {_esc(as_of)})" if as_of else ")"
        parts.append(
            "<div class=\"bias-warning\"><strong>Survivorship bias:</strong> universe "
            f"membership is the current constituent list{provenance}, so delisted and "
            "removed names are absent. IC statistics in this report are biased upward."
            "</div>"
        )
    parts += [
        f"<h2>Top {len(ctx['top'])} by IR</h2><table>",
        "<tr><th>#</th><th>Alpha ID</th><th>Zoo</th><th>Theme</th>"
        "<th>IC mean</th><th>IC std</th><th>IR</th><th>IC+ ratio</th><th>N</th></tr>",
    ]
    for i, row in enumerate(ctx["top"], start=1):
        ic_mean = _esc(f"{row['ic_mean']:.4f}")
        ic_std = _esc(f"{row['ic_std']:.4f}")
        ir = _esc(f"{row['ir']:.4f}")
        ic_pos = _esc(f"{row['ic_positive_ratio']:.4f}")
        parts.append(
            f"<tr><td>{i}</td>"
            f"<td>{_esc(row['id'])}</td>"
            f"<td>{_esc(row['zoo'])}</td>"
            f"<td>{_esc(', '.join(row['theme']))}</td>"
            f"<td>{ic_mean}</td>"
            f"<td>{ic_std}</td>"
            f"<td>{ir}</td>"
            f"<td>{ic_pos}</td>"
            f"<td>{_esc(row['ic_count'])}</td></tr>"
        )
    parts.append("</table>")
    if ctx.get("strict"):
        parts.append(
            "<h2>Strict gate</h2>"
            "<div class=\"meta\">Alpha t-stats against the same-universe random "
            "control. The strict gate decides on these, not on IC.</div><table>"
            "<tr><th>Alpha ID</th><th>alpha_t full</th><th>alpha_t train</th>"
            "<th>alpha_t test</th><th>random IC mean</th><th>Category</th></tr>"
        )

        def _fmt(value: Any, places: int = 4) -> str:
            return "n/a" if value is None else _esc(f"{value:.{places}f}")

        for row in ctx["top"]:
            parts.append(
                f"<tr><td>{_esc(row['id'])}</td>"
                f"<td>{_fmt(row.get('alpha_t_full'))}</td>"
                f"<td>{_fmt(row.get('alpha_t_train'))}</td>"
                f"<td>{_fmt(row.get('alpha_t_test'))}</td>"
                f"<td>{_fmt(row.get('random_ic_mean'), 6)}</td>"
                f"<td>{_esc(row.get('category'))}</td></tr>"
            )
        parts.append("</table>")
    parts.append("<h2>Formulas</h2><table>")
    parts.append("<tr><th>Alpha ID</th><th>Formula (LaTeX source)</th></tr>")
    for row in ctx["top"]:
        parts.append(
            f"<tr><td>{_esc(row['id'])}</td>"
            f"<td class=\"formula\">{_esc(row['formula_latex'])}</td></tr>"
        )
    parts.append("</table>")
    failures = ctx.get("failures") or []
    if failures:
        parts.append(
            f"<h2 class=\"skipped\">Skipped / Failed ({len(failures)} shown)</h2><table>"
        )
        parts.append("<tr><th>Alpha ID</th><th>Reason</th></tr>")
        for f in failures:
            parts.append(
                f"<tr><td>{_esc(f['alpha_id'])}</td><td>{_esc(f['reason'])}</td></tr>"
            )
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _default_output_dir() -> Path:
    return get_runtime_root() / "reports"


def resolve_report_dir(output_dir: str, run_dir: str | None, *, roots: FileRoots) -> Path:
    """Resolve a caller-chosen report directory inside the authorized write roots.

    Args:
        output_dir: Relative (to ``run_dir``) or absolute report directory.
        run_dir: The run directory of the call, if it has one.
        roots: File roots authorized by the host; the report roots
            ``~/.vibe-trading/reports`` are added unless writes are confined.

    Returns:
        The resolved report directory.

    Raises:
        ValueError: The directory is outside ``run_dir`` and every allowed root.
    """
    report_roots = (roots.home / ".vibe-trading" / "reports", roots.runtime_root / "reports")
    return resolve_output_dir(output_dir, run_dir, roots=roots, tool_roots=report_roots)


def run_alpha_bench(**kwargs: Any) -> dict[str, Any]:
    """Run the bench and return a parsed envelope (dict, not JSON string)."""
    universe = kwargs.get("universe")
    period = kwargs.get("period")
    if not universe or not isinstance(universe, str):
        return {"status": "error", "error": "universe is required (string)"}
    if not period or not isinstance(period, str):
        return {"status": "error", "error": "period is required (string)"}

    research_mode = kwargs.get("research_mode", "explore")
    research_stage = kwargs.get("research_stage", "single_factor_evaluation")
    if research_mode not in RESEARCH_MODES:
        return {
            "status": "error",
            "error": f"research mode must be one of {RESEARCH_MODES}",
        }
    if research_stage not in RESEARCH_STAGES:
        return {
            "status": "error",
            "error": f"research stage must be one of {RESEARCH_STAGES}",
        }

    try:
        _parse_period(period)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    top_raw = kwargs.get("top")
    if top_raw is None:
        top_n = 20
    else:
        try:
            if isinstance(top_raw, bool) or (isinstance(top_raw, float) and not top_raw.is_integer()):
                raise ValueError
            top_n = int(top_raw)
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "top must be an integer > 0"}
        if top_n <= 0:
            return {"status": "error", "error": "top must be > 0"}

    try:
        horizon = _validate_horizon(kwargs.get("horizon", 1))
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    output_dir_raw = kwargs.get("output_dir") or str(_default_output_dir())
    output_dir = Path(output_dir_raw).expanduser().resolve()

    try:
        from src.factors.registry import (
            RegistryError,
            SkipAlpha,
            get_default_registry,
        )
    except Exception as exc:
        return {"status": "error", "error": f"registry import failed: {exc}"}

    try:
        registry = get_default_registry()
    except Exception as exc:
        logger.exception("Registry construction failed")
        return {"status": "error", "error": f"registry init failed: {exc}"}

    try:
        alpha_ids = _select_alpha_ids(
            registry, alpha_id=kwargs.get("alpha_id"), zoo=kwargs.get("zoo")
        )
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}

    if not alpha_ids:
        return {
            "status": "error",
            "error": "no alphas matched the selection (registry empty or filters too narrow)",
        }

    alpha_ids, universe_excluded = _split_alphas_by_universe_support(registry, alpha_ids, universe)
    if not alpha_ids:
        return {
            "status": "error",
            "error": (
                f"all {len(universe_excluded)} selected alphas require SEC US filings "
                f"(fund:* inputs); the {universe!r} universe cannot serve them. "
                "Choose the S&P 500 universe."
            ),
            "universe_excluded": universe_excluded,
        }
    if universe_excluded:
        logger.info(
            "alpha_bench: %d alpha(s) excluded on %s — fund:* inputs need SEC US filings (sp500): %s",
            len(universe_excluded),
            universe,
            ", ".join(universe_excluded[:10]),
        )

    # Load panel — the universe loader attaches the membership appropriate to
    # the market and fetches OHLCV (plus amount and vwap where available).
    try:
        _validate_bench_data_requirements(registry, alpha_ids, universe)
        panel = _load_universe_panel(universe, period)
    except (ValueError, NotImplementedError, RuntimeError) as exc:
        return {
            "status": "error",
            "error": str(exc),
            "n_alphas_tested": 0,
            "n_skipped": 0,
            "selected_alphas": alpha_ids[:50],
            "selected_total": len(alpha_ids),
        }

    try:
        panel = _prepare_bench_panel(registry, alpha_ids, panel, universe, period)
        return_df = _compute_forward_returns(panel, horizon=horizon)
    except Exception as exc:
        return {"status": "error", "error": f"forward returns failed: {exc}"}

    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for aid in alpha_ids:
        try:
            results.append(_bench_one_alpha(registry, aid, panel, return_df))
        except (SkipAlpha, RegistryError, RuntimeError, KeyError, ValueError) as exc:
            failures.append({"alpha_id": aid, "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 — isolate per-alpha failure
            logger.exception("alpha_bench unexpected failure on %s", aid)
            failures.append({"alpha_id": aid, "reason": f"unexpected: {exc}"})

    results.sort(key=lambda r: r["ir"], reverse=True)
    top = results[:top_n]

    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = output_dir / f"alpha_bench_{ts}_{secrets.token_hex(16)}.html"

    required_fields = sorted(
        {
            str(column)
            for aid in alpha_ids
            for column in (registry.get(aid).meta or {}).get("columns_required", [])
        }
    )
    panel_meta = panel.get("_meta") if isinstance(panel, dict) else None
    universe_meta = dict(panel_meta) if isinstance(panel_meta, dict) else {}
    universe_meta["data_availability"] = build_availability_contract(
        panel,
        universe=universe,
        period=period,
        required_fields=required_fields,
    )
    try:
        universe_meta["research"] = build_bench_research_contract(
            mode=research_mode,
            stage=research_stage,
            universe=universe,
            period=period,
            factor_ids=alpha_ids,
            zoo=kwargs.get("zoo"),
            horizon=horizon,
            method="rank_ic",
        )
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    context = {
        "csp": _CSP,
        "css": _REPORT_CSS,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe": universe,
        "period": period,
        "n_alphas_tested": len(results),
        "n_skipped": len(failures),
        "top": top,
        "failures": failures[:10],
        "meta": universe_meta,
    }

    try:
        report_html = _render_html(context)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        report_fd = os.open(report_path, flags, 0o666)
        with os.fdopen(report_fd, "w", encoding="utf-8") as report_file:
            report_file.write(report_html)
    except OSError as exc:
        return {"status": "error", "error": f"failed to write report: {exc}"}

    envelope: dict[str, Any] = {
        "status": "ok",
        "report_path": str(report_path),
        "n_alphas_tested": len(results),
        "n_skipped": len(failures),
        "horizon": horizon,
        "forward_return_sampling": "non_overlapping" if horizon > 1 else "daily",
        "top": top,
        "meta": universe_meta,
    }
    if universe_excluded:
        envelope["universe_excluded"] = universe_excluded
    return envelope


class AlphaBenchTool(FileBoundTool, BaseTool):
    """Bench one alpha or a whole zoo on a universe and emit an HTML IC report."""

    name = "alpha_bench"
    description = (
        "Bench a single alpha (alpha_id) or a whole zoo (zoo) on a universe over "
        "a period; computes IC mean/std/IR/positive-ratio per alpha and writes an "
        "HTML report. Returns aggregate stats only — no per-stock per-date payloads."
    )
    parameters = {
        "type": "object",
        "properties": {
            "alpha_id": {
                "type": "string",
                "description": "Bench a single alpha (mutually exclusive with zoo).",
            },
            "zoo": {
                "type": "string",
                "description": "Bench every alpha in a zoo (mutually exclusive with alpha_id).",
            },
            "universe": {
                "type": "string",
                "description": (
                    "csi300 | sp500 | nifty100 | hsi. btc-usdt is single-asset and is rejected before "
                    "data loading. Alphas requiring fund:* SEC filings need sp500; "
                    "elsewhere they are excluded."
                ),
            },
            "period": {
                "type": "string",
                "description": "YYYY-YYYY or YYYY-MM-DD/YYYY-MM-DD.",
            },
            "top": {
                "type": "integer",
                "default": 20,
                "description": "Report the top-N alphas ranked by IR.",
            },
            "horizon": {
                "type": "integer",
                "default": 1,
                "description": (
                    "Forward-return horizon in bars. 1 = next-bar (default). "
                    "h>1 computes h-bar forward returns and samples IC rows "
                    "non-overlapping (end-anchored); 21 ≈ monthly, the "
                    "conventional horizon for fundamental factors. Range 1-252."
                ),
            },
            "research_stage": {
                "type": "string",
                "enum": list(RESEARCH_STAGES),
                "default": "single_factor_evaluation",
                "description": "Stage recorded in the factor-research contract.",
            },
            "research_mode": {
                "type": "string",
                "enum": list(RESEARCH_MODES),
                "default": "explore",
                "description": "Declared research mode; metadata only, does not enforce locked evaluation.",
            },
            "output_dir": {
                "type": "string",
                "description": (
                    "Where to write the HTML report, relative to run_dir; it must stay inside run_dir, "
                    "~/.vibe-trading/reports/ or the write roots. Default ~/.vibe-trading/reports/."
                ),
            },
        },
        "required": ["universe", "period"],
    }
    repeatable = True
    is_readonly = False

    def execute(self, **kwargs: Any) -> str:
        """Run the bench with its report held to the authorized write roots.

        Args:
            **kwargs: The parameters above, plus the injected run_dir.

        Returns:
            The bench envelope as JSON, or an ``outside_write_roots`` error
            naming the allowed roots when output_dir resolves outside them.
            A confined child without output_dir writes into its workspace.
        """
        if kwargs.get("output_dir"):
            try:
                output_dir = resolve_report_dir(str(kwargs["output_dir"]), kwargs.get("run_dir"), roots=self.roots)
            except ValueError as exc:
                return json.dumps(
                    {"status": "error", "error_code": OUTSIDE_WRITE_ROOTS, "error": str(exc)}, ensure_ascii=False,
                )
            kwargs = {**kwargs, "output_dir": str(output_dir)}
        elif self.roots.confined_writes is not None:
            kwargs = {**kwargs, "output_dir": str(self.roots.confined_writes)}
        envelope = run_alpha_bench(**kwargs)
        return json.dumps(envelope, ensure_ascii=False)
