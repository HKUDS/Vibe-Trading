"""Eastmoney loader: free, no-auth OHLCV across A-share, HK and US equities.

Eastmoney's ``push2his`` quote endpoints are free and require no token, but the
service rate-limits aggressively by source IP. All HTTP goes through the shared
:mod:`backtest.loaders.eastmoney_client`, which routes every call through the
per-host throttle in :mod:`backtest.loaders._http`. This loader only maps our
symbol/interval/DataFrame conventions onto that client; it owns no HTTP itself.

Symbol routing is delegated to :func:`eastmoney_client.resolve_secid`:

* A-share — ``600519.SH`` / ``000001.SZ`` / ``430139.BJ``
* Hong Kong — ``00700.HK`` (numeric code zero-padded to five digits)
* US — ``AAPL.US`` (market prefix discovered via Eastmoney search, cached)
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

import pandas as pd

from backtest.loaders import eastmoney_client
from backtest.loaders._symbol_utils import _is_etf_listed
from backtest.loaders.additive_conversion import convert_additive_to_multiplicative
from backtest.loaders.base import (
    RAW_CACHE_FIELDS,
    cached_loader_fetch,
    is_intraday_interval,
    label_intraday_bars,
    stamp_raw,
    validate_date_range,
    wants_raw,
)
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

# OHLCV columns the engine consumes, in canonical order.
_OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]


def _to_compact_date(value: str) -> str:
    """Convert a ``YYYY-MM-DD`` date into Eastmoney's ``YYYYMMDD`` form.

    Args:
        value: Date string in any pandas-parseable form.

    Returns:
        The date rendered as ``YYYYMMDD``.

    Raises:
        ValueError: ``value`` is not a parseable date.
    """
    try:
        return pd.Timestamp(value).strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001 - surfaced as a clear ValueError
        raise ValueError(f"Invalid date for eastmoney: {value!r}") from exc


@register
class DataLoader:
    """Eastmoney OHLCV loader (free, throttled HTTP, no auth)."""

    name = "eastmoney"
    markets = {"a_share", "hk_equity", "us_equity"}
    # Volume unit is market-dependent (HKUDS/Vibe-Trading#1062): the A-share
    # push2 endpoint reports board lots, the HK endpoint single shares —
    # empirically verified 2026-08-11 (600519.SH ratio 1.00 vs tencent;
    # 00700.HK ratio 1.00 vs tencent/yfinance). us_equity stays undeclared
    # until empirically verified.
    volume_units = {"a_share": "lots", "hk_equity": "shares"}
    # ``fetch(..., adjustment="raw")`` requests fqt=0 (unadjusted).
    raw_markets = frozenset({"a_share"})
    requires_auth = False

    def is_available(self) -> bool:
        """Always available — uses unauthenticated throttled HTTP."""
        return True

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
        adjustment: Optional[str] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV for each symbol; a single failure never aborts the batch.

        Args:
            codes: Symbols such as ``"600519.SH"``, ``"00700.HK"``, ``"AAPL.US"``.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Bar interval label (e.g. ``"1D"``, ``"1H"``, ``"5m"``).
            fields: Accepted for protocol parity; the OHLCV columns are fixed.
            adjustment: ``"raw"`` requests fqt=0 for A-shares (stamped
                ``raw``) and refuses any other symbol; ``None`` keeps fqt=1
                and its #1541 conversion.

        Returns:
            Mapping ``{symbol: DataFrame}`` for every symbol that yielded bars.
            Each DataFrame has a ``trade_date`` ``DatetimeIndex`` and float
            columns ``open/high/low/close/volume``. Symbols that resolve to no
            data are omitted.

        Raises:
            ValueError: ``start_date``/``end_date`` are malformed or inverted,
                or ``adjustment`` is unsupported.
        """
        validate_date_range(start_date, end_date)
        raw = wants_raw(adjustment)

        self.fetch_errors = {}
        result: Dict[str, pd.DataFrame] = {}
        for code in codes:
            from .acquisition import source_deadline
            import time

            until = source_deadline.get()
            if until is not None and time.monotonic() >= until:
                self.fetch_errors[code] = "request_deadline"
                continue
            if raw and not _is_a_share(code):
                self.fetch_errors[code] = "adjustment_unsupported"
                continue
            try:
                if raw:
                    # The same entry the #1541 companion below reads and writes.
                    unadjusted = stamp_raw(cached_loader_fetch(
                        source=self.name,
                        symbol=code,
                        timeframe=interval,
                        start_date=start_date,
                        end_date=end_date,
                        fields=list(RAW_CACHE_FIELDS),
                        fetch=lambda code=code: self._fetch_one(
                            code, start_date, end_date, interval, fqt=0
                        ),
                    ))
                    if unadjusted is not None:
                        result[code] = unadjusted
                    continue
                df = cached_loader_fetch(
                    source=self.name,
                    symbol=code,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    fields=None,
                    # Older US frames may contain bars for a fuzzy ticker match.
                    source_revision="us-exact-secid-v1" if code.rpartition(".")[2].strip().upper() == "US" else None,
                    fetch=lambda code=code: self._fetch_one(
                        code, start_date, end_date, interval
                    ),
                )
                if df is not None and not df.empty and _is_a_share(code) and not _is_etf_listed(code):
                    # #1541: fqt=1 is dividend-additive and cannot serve
                    # returns; convert to the multiplicative convention when
                    # the fqt=0 companion supports it.
                    raw_df = None
                    try:
                        raw_df = cached_loader_fetch(
                            source=self.name,
                            symbol=code,
                            timeframe=interval,
                            start_date=start_date,
                            end_date=end_date,
                            fields=["raw"],
                            fetch=lambda code=code: self._fetch_one(
                                code, start_date, end_date, interval, fqt=0
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001 - degrade to additive
                        logger.warning(
                            "eastmoney fqt=0 companion fetch failed for %s, serving additive: %s",
                            code,
                            exc,
                        )
                    converted = convert_additive_to_multiplicative(raw_df, df)
                    if converted is not None:
                        converted.attrs = {
                            **getattr(df, "attrs", {}),
                            "adjustment": "split_dividend",
                        }
                        result[code] = converted
                        continue
                if df is not None and not df.empty:
                    result[code] = df
            except Exception as exc:  # noqa: BLE001 - one bad symbol must not abort
                from .base import acquisition_error_kind

                self.fetch_errors[code] = acquisition_error_kind(exc)
                logger.warning("eastmoney failed for %s: %s", code, exc)
        return result

    def _fetch_one(
        self, code: str, start_date: str, end_date: str, interval: str, fqt: int = 1,
    ) -> Optional[pd.DataFrame]:
        """Resolve one symbol and build its OHLCV frame, or ``None`` on a miss.

        Args:
            code: A single Vibe-Trading symbol.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Bar interval label.
            fqt: Eastmoney adjustment mode (1 forward-adjusted, 0 raw).

        Returns:
            An OHLCV DataFrame, or ``None`` when the symbol/interval is
            unsupported or Eastmoney returns no bars.
        """
        klt = eastmoney_client.KLT_BY_INTERVAL.get(interval)
        if klt is None:
            logger.warning("eastmoney unsupported interval %r for %s", interval, code)
            return None

        secid = eastmoney_client.resolve_secid(code)
        if not secid:
            return None

        intraday = is_intraday_interval(interval)
        # Intraday labels are Beijing wall time for every market, so a US
        # session runs past Beijing midnight: fetch a day either side and let
        # label_intraday_bars clip to the exchange's own local days.
        margin = pd.Timedelta(days=1 if intraday else 0)
        rows = eastmoney_client.fetch_kline(
            secid,
            klt=klt,
            fqt=fqt,
            beg=_to_compact_date(str((pd.Timestamp(start_date) - margin).date())),
            end=_to_compact_date(str((pd.Timestamp(end_date) + margin).date())),
        )
        frame = self._frame_from_rows(rows)
        if frame is None or not intraday:
            return frame
        frame = label_intraday_bars(
            frame, source=self.name, code=code, interval=interval,
            start_date=start_date, end_date=end_date,
        )
        return frame if not frame.empty else None

    @staticmethod
    def _frame_from_rows(rows: List[dict]) -> Optional[pd.DataFrame]:
        """Assemble the canonical OHLCV DataFrame from client kline rows.

        Args:
            rows: Ascending ``{trade_date, open, high, low, close, volume, ...}``
                dicts from :func:`eastmoney_client.fetch_kline`.

        Returns:
            A DataFrame indexed by ``trade_date`` with float OHLCV columns, or
            ``None`` when ``rows`` is empty or fully unparseable.
        """
        if not rows:
            return None

        df = pd.DataFrame(rows)
        if df.empty or "trade_date" not in df.columns:
            return None

        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.set_index("trade_date").sort_index()
        df.index.name = "trade_date"

        for column in _OHLCV_COLUMNS:
            if column not in df.columns:
                return None
            df[column] = pd.to_numeric(df[column], errors="coerce").astype(float)

        df = df[_OHLCV_COLUMNS].dropna(subset=["open", "high", "low", "close"])
        if df.empty:
            return None
        return df


def _is_a_share(code: str) -> bool:
    return code.upper().endswith((".SZ", ".SH", ".BJ"))
