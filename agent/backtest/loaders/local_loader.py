"""Local data loader: reads CSV, Parquet, and DuckDB files from user config.

Configuration lives at ``~/.vibe-trading/data-bridge/config.yaml``.
Each entry maps a symbol to a data file with optional column-name overrides,
date format, timestamp basis, and (for DuckDB) an SQL query.

Example config::

    sources:
      - symbol: "AAPL.US"
        type: csv
        path: "~/data/aapl_2024.csv"
        columns:
          date: "Date"
          open: "Open"
          high: "High"
          low: "Low"
          close: "Close"
          volume: "Volume"
        date_format: "%Y-%m-%d"
        timestamp_basis: session_date  # optional, for daily exchange date labels
        exchange_timezone: America/New_York  # optional; intraday zone of a symbol no market rule names

      - symbol: "BTC-USDT"
        type: parquet
        path: "~/data/btc.parquet"

      - symbol: "MYINDEX"
        type: duckdb
        db_path: "~/data/market.duckdb"
        query: "SELECT * FROM prices WHERE ticker = 'MYINDEX'"
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import yaml

from backtest.loaders.base import (
    cached_loader_fetch,
    is_intraday_interval,
    label_intraday_bars,
    validate_date_range,
    validate_ohlc,
)
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

_CONFIG_DIR = Path.home() / ".vibe-trading" / "data-bridge"
_CONFIG_PATH = _CONFIG_DIR / "config.yaml"

_DEFAULT_COLUMNS = {
    "date": "date",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "volume": "volume",
}

# Map the project's bar intervals (see ``backtest.runner._VALID_INTERVALS``) to
# pandas offset aliases used for resampling. All entries are fixed-duration so
# ``pd.Timedelta`` of the alias is well defined.
_RESAMPLE_RULES = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1H": "1h",
    "1h": "1h",
    "4H": "4h",
    "4h": "4h",
    "1D": "1D",
    "1d": "1D",
}

_OHLCV_AGG = {
    "open": "first",
    "high": "max",
    "low": "min",
    "close": "last",
    "volume": "sum",
}

# Numeric labels with the year last, such as "02.01.2024" or "2/1/24 09:30".
_NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](?:\d{4}|\d{2})(?!\d)")
# Raised when date inference changes, so that bars cached by the old one expire.
# 2: day-first files are no longer read month-first.
_DATE_INFERENCE_VERSION = 2


def _resample_to_interval(df: pd.DataFrame, interval: str, symbol: str) -> pd.DataFrame:
    """Resample an OHLCV frame to the requested bar ``interval``.

    Local files can hold any native granularity, so a requested interval the
    file does not already match must be honored explicitly. Previously
    ``interval`` was passed only to the cache key, so requesting e.g. ``4H``
    against hourly data silently returned the file's native bars.

    Coarser-than-source requests are downsampled with the standard OHLCV
    aggregation. A finer-than-source request cannot be fabricated from a file,
    so the source bars are returned unchanged with a warning. Requests that
    already match the source granularity are returned unchanged.
    """
    rule = _RESAMPLE_RULES.get(interval)
    if df.empty:
        return df
    if rule is None:
        logger.warning(
            "local loader: unsupported interval %r for %s; returning source bars",
            interval,
            symbol,
        )
        return df

    target = pd.Timedelta(rule)
    if len(df.index) >= 2:
        source = df.index.to_series().diff().dropna().median()
        if pd.notna(source):
            if target < source:
                logger.warning(
                    "local loader: cannot upsample %s source bars to %s for %s; "
                    "returning source bars",
                    source,
                    interval,
                    symbol,
                )
                return df
            if target == source:
                return df

    resampled = df.resample(rule).agg(_OHLCV_AGG)
    resampled = resampled.dropna(subset=["open", "high", "low", "close"])
    resampled.index.name = df.index.name
    return resampled


def _source_cache_identity(entry: dict[str, Any]) -> str:
    """Hash reader settings while excluding unrelated YAML annotations."""
    identity = {
        key: entry.get(key)
        for key in ("type", "path", "db_path", "query", "date_format")
    }
    if not entry.get("date_format"):
        identity["date_inference"] = _DATE_INFERENCE_VERSION
    if entry.get("timestamp_basis", "utc") != "utc":
        identity["timestamp_basis"] = entry["timestamp_basis"]
    if entry.get("exchange_timezone"):
        identity["exchange_timezone"] = entry["exchange_timezone"]
    columns = entry.get("columns")
    identity["columns"] = (
        sorted(
            (str(key), value)
            for key, value in columns.items()
            if isinstance(value, str)
        )
        if isinstance(columns, dict)
        else None
    )
    payload = json.dumps(identity, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _source_file_revision(entry: dict[str, Any]) -> str:
    # A local source can be corrected or replaced without changing its YAML.
    # Identify filesystem revisions as well as reader declarations so settled
    # cached bars cannot hide the updated file. DuckDB writes may reside in WAL.
    source_type = str(entry.get("type") or "csv").strip().lower()
    source_path = (
        entry.get("db_path") if source_type == "duckdb" else entry.get("path")
    )
    revisions = []
    if isinstance(source_path, str) and source_path.strip():
        reader_path = source_path if source_type == "duckdb" else source_path.strip()
        path = Path(reader_path).expanduser()
        paths = [path, Path(str(path) + ".wal")] if source_type == "duckdb" else [path]
        for file in paths:
            try:
                stat = file.stat()
                revisions.append(
                    (str(file), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                )
            except OSError:
                revisions.append((str(file), None))
    payload = json.dumps(revisions).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()

def _load_config() -> dict[str, Any] | None:
    if not _CONFIG_PATH.exists():
        return None
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _is_day_first(dates: pd.Series) -> bool:
    """Decide the day/month order of a date column that has no ``date_format``.

    pandas infers one format from the first value and reads an ambiguous one
    as month-first, so "02.01.2024" would turn the whole column into
    month-first. A field above 12 anywhere settles the order instead. A
    column without that evidence stays month-first.

    Args:
        dates: Raw date column.

    Returns:
        True when the column must be parsed with ``dayfirst``. The first value
        must then be numeric with the year last, because ``dayfirst`` would
        also swap day and month of an ISO label.

    Raises:
        ValueError: If some rows can only be day-first and others only
            month-first.
    """
    present = dates.dropna()
    if present.empty or not _NUMERIC_DATE.match(str(present.iloc[0])):
        return False
    # Only the date part matters, and intraday files repeat it on every bar.
    labels = pd.Series(present.astype(str).str.lstrip().str[:10].unique())
    parts = labels.str.extract(_NUMERIC_DATE).dropna().astype(int)
    day_leads = ((parts[0] > 12) & (parts[1] <= 12)).any()
    month_leads = ((parts[1] > 12) & (parts[0] <= 12)).any()
    if day_leads and month_leads:
        raise ValueError(
            "date column mixes day-first and month-first values; set date_format"
        )
    if not (day_leads or month_leads) and (parts[0] != parts[1]).any():
        logger.warning(
            "local loader: day/month order of dates such as %r is ambiguous; "
            "reading month-first, set date_format to override",
            labels.iloc[0],
        )
    return bool(day_leads)


def _normalize_columns(
    df: pd.DataFrame,
    col_map: dict[str, str],
    date_fmt: str | None,
    timestamp_basis: str = "utc",
) -> pd.DataFrame | None:
    date_col = col_map.get("date", "date")
    # Use index dates directly so a same-named column cannot shadow them.
    index_dates = (
        df.index.to_series()
        if isinstance(df.index, pd.DatetimeIndex) and date_col not in df.columns
        else None
    )
    rename: dict[str, str] = {}
    for std_name, src_name in col_map.items():
        if std_name == "date":
            continue
        if src_name in df.columns:
            rename[src_name] = std_name
    df = df.rename(columns=rename)

    required = {"open", "high", "low", "close"}
    if not required.issubset(df.columns):
        return None

    if index_dates is None and date_col not in df.columns:
        return None

    # Rows without prices are not bars. Drop them first, so that a units row or
    # footer cannot steer the date inference.
    prices = df[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
    priced = prices.notna().all(axis=1).to_numpy()
    df = df[priced].copy()
    dates = index_dates[priced] if index_dates is not None else df[date_col]
    day_first = date_fmt is None and _is_day_first(dates)
    if timestamp_basis == "session_date":
        # Parse each label before converting it to a date so mixed DST offsets
        # and timezone-aware Parquet indexes keep their written calendar day.
        date_labels = dates.map(
            lambda value: pd.Timestamp(
                pd.to_datetime(
                    value,
                    format=date_fmt,
                    errors="coerce",
                    dayfirst=day_first and bool(_NUMERIC_DATE.match(str(value))),
                )
            ).date()
        )
        df["trade_date"] = pd.to_datetime(date_labels)
        if df["trade_date"].dropna().duplicated().any():
            raise ValueError("session_date sources require one bar per calendar date")
    else:
        parsed_dates = pd.to_datetime(
            dates, format=date_fmt, errors="coerce", utc=True, dayfirst=day_first
        )
        if date_fmt is None and parsed_dates.isna().any():
            # Preserve column-wide date inference, recovering only ISO rows
            # rejected because their timestamp precision differs.
            iso_dates = pd.to_datetime(dates, format="ISO8601", errors="coerce", utc=True)
            parsed_dates = parsed_dates.fillna(iso_dates)
        df["trade_date"] = parsed_dates.dt.tz_convert(None)
    unreadable = df["trade_date"].isna().to_numpy()
    if unreadable.any():
        logger.warning(
            "local loader: dropped %d row(s) with an unreadable date, first %r; "
            "check date_format",
            int(unreadable.sum()),
            dates.iloc[int(unreadable.argmax())],
        )
    df = df.dropna(subset=["trade_date"])
    df = df.set_index("trade_date").sort_index()

    ohlcv_cols: list[str] = ["open", "high", "low", "close"]
    if "volume" in df.columns:
        ohlcv_cols.append("volume")

    df = df[ohlcv_cols]
    for col in ohlcv_cols:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    df = validate_ohlc(df)
    for col in ohlcv_cols:
        df[col] = df[col].astype("float64")

    if "volume" not in df.columns:
        df["volume"] = 0.0

    return df


def _read_csv(
    path: str, col_map: dict[str, str], date_fmt: str | None, timestamp_basis: str = "utc",
) -> pd.DataFrame | None:
    df = pd.read_csv(path, float_precision="round_trip")
    return _normalize_columns(df, col_map, date_fmt, timestamp_basis)


def _read_parquet(
    path: str, col_map: dict[str, str], date_fmt: str | None, timestamp_basis: str = "utc",
) -> pd.DataFrame | None:
    df = pd.read_parquet(path)
    return _normalize_columns(df, col_map, date_fmt, timestamp_basis)


def _read_duckdb(
    db_path: str, query: str, col_map: dict[str, str], date_fmt: str | None,
    timestamp_basis: str = "utc",
) -> pd.DataFrame | None:
    import duckdb

    with duckdb.connect(db_path, read_only=True) as conn:
        df = conn.execute(query).df()
    return _normalize_columns(df, col_map, date_fmt, timestamp_basis)


_READERS = {
    "csv": _read_csv,
    "parquet": _read_parquet,
    "duckdb": _read_duckdb,
}


@register
class DataLoader:
    """Config-driven local data loader for CSV, Parquet, and DuckDB."""

    name = "local"
    markets = {"us_equity", "a_share", "hk_equity", "crypto", "futures", "forex", "macro", "fund"}
    requires_auth = False

    def __init__(self) -> None:
        self._config: dict[str, Any] | None = None
        self._source_by_symbol: dict[str, dict[str, Any]] = {}

    def is_available(self) -> bool:
        """Return True when the YAML config file exists and has sources."""
        config = _load_config()
        if config is None:
            return False
        sources = config.get("sources")
        return isinstance(sources, list) and len(sources) > 0

    def _ensure_config(self) -> None:
        if self._config is not None:
            return
        self._config = _load_config() or {}
        self._source_by_symbol = {}
        for entry in self._config.get("sources", []):
            symbol = entry.get("symbol", "").strip()
            if symbol:
                self._source_by_symbol[symbol] = entry

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV data for each code from configured local sources.

        Args:
            codes: Symbol list, optionally prefixed with ``local:``.
            start_date: YYYY-MM-DD.
            end_date: YYYY-MM-DD.
            interval: Bar size (all intervals supported if data contains them).
            fields: Ignored.

        Returns:
            Mapping clean_symbol -> OHLCV DataFrame.
        """
        from backtest.engines._market_hooks import strip_local_prefix

        validate_date_range(start_date, end_date)
        self._ensure_config()

        result: Dict[str, pd.DataFrame] = {}
        for code in codes:
            clean = strip_local_prefix(code)
            entry = self._source_by_symbol.get(clean)
            if entry is None:
                logger.warning("local loader: no config entry for symbol %s", clean)
                continue
            try:
                df = cached_loader_fetch(
                    source=self.name,
                    symbol=clean,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    # Local symbols are user-defined: the same name can point
                    # to another file/query/schema. Keep settled-data caching,
                    # but key it by reader settings as well as the range.
                    fields=[_source_cache_identity(entry)],
                    source_revision=_source_file_revision(entry),
                    fetch=lambda c=clean: self._fetch_one(
                        c, start_date, end_date, interval
                    ),
                )
                if df is not None and not df.empty:
                    result[clean] = df
            except Exception as exc:
                logger.warning("local loader failed for %s: %s", clean, exc)

        return result

    def _fetch_one(
        self, symbol: str, start_date: str, end_date: str, interval: str = "1D",
    ) -> pd.DataFrame | None:
        entry = self._source_by_symbol.get(symbol)
        if entry is None:
            return None

        src_type: str = entry.get("type", "csv").strip().lower()
        reader = _READERS.get(src_type)
        if reader is None:
            logger.warning("local loader: unsupported type %r for symbol %s", src_type, symbol)
            return None

        col_map: dict[str, str] = dict(_DEFAULT_COLUMNS)
        user_cols = entry.get("columns")
        if isinstance(user_cols, dict):
            for k, v in user_cols.items():
                if isinstance(v, str):
                    col_map[k] = v

        date_fmt: str | None = None
        user_fmt = entry.get("date_format")
        if isinstance(user_fmt, str) and user_fmt.strip():
            date_fmt = user_fmt.strip()

        timestamp_basis = entry.get("timestamp_basis", "utc")
        if timestamp_basis not in ("utc", "session_date"):
            raise ValueError(f"unknown timestamp_basis {timestamp_basis!r}; use utc or session_date")
        if timestamp_basis == "session_date" and interval not in ("1D", "1d", "1W", "1M"):
            raise ValueError("session_date sources require daily or coarser bars")

        if src_type == "duckdb":
            db_path = str(Path(entry.get("db_path", "")).expanduser())
            query = entry.get("query", "").strip()
            if not db_path or not query:
                logger.warning(
                    "local loader: missing db_path or query for duckdb symbol %s", symbol
                )
                return None
            df = _read_duckdb(db_path, query, col_map, date_fmt, timestamp_basis)
        else:
            path = entry.get("path", "").strip()
            if not path:
                logger.warning("local loader: missing path for symbol %s", symbol)
                return None
            expanded = str(Path(path).expanduser())
            df = reader(expanded, col_map, date_fmt, timestamp_basis)

        if df is None:
            return None

        spacing = df.index.to_series().diff().dropna().median() if len(df) >= 2 else None
        if is_intraday_interval(interval) and not (pd.notna(spacing) and spacing >= pd.Timedelta(days=1)):
            # File timestamps are UTC instants; the window is the exchange's
            # local days. Keep a day either side, put the bars on the
            # exchange clock (which clips exactly), then resample there so
            # 4H bins start at local midnight like every other source's.
            lower = pd.Timestamp(pd.Timestamp(start_date).date()) - pd.Timedelta(days=1)
            upper = pd.Timestamp(pd.Timestamp(end_date).date()) + pd.Timedelta(days=2)
            df = label_intraday_bars(
                df[(df.index >= lower) & (df.index < upper)],
                source=self.name, code=symbol, interval=interval,
                start_date=start_date, end_date=end_date,
                declared_timezone=entry.get("exchange_timezone"),
            )
            attrs = dict(df.attrs)
            df = _resample_to_interval(df, interval, symbol)
            df.attrs = attrs
            return df if not df.empty else None
        # Daily files stay session dates even under an intraday request:
        # ``_resample_to_interval`` warns that it cannot upsample them.
        start = pd.Timestamp(start_date)
        # Include the entire end day in the configured timestamp basis.
        end = pd.Timestamp(end_date) + pd.Timedelta(days=1)
        # A half-open boundary includes fractional seconds on the end day
        # without admitting the following midnight.
        df = df[(df.index >= start) & (df.index < end)]
        if df.empty:
            return None
        df = _resample_to_interval(df, interval, symbol)
        if df.empty:
            return None
        return df
