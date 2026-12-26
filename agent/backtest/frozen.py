"""Hash-verified, network-free input snapshots for reproducible experiments."""

from __future__ import annotations

from src.tools.path_utils import FileRoots

import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from backtest.loaders.base import validate_ohlc

BENCHMARK_PRICE_FILENAME = "benchmark_prices.csv"
BENCHMARK_PRICE_ARTIFACT = f"artifacts/{BENCHMARK_PRICE_FILENAME}"

# Canonical Binance USD-M fixed intraday bar opens are aligned to the UTC grid.
# Daily/coarser and non-perpetual calendars deliberately retain existing behavior.
_STRICT_PERPETUAL_STEPS = {
    "1m": "1min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1H": "1h",
    "4H": "4h",
}


@dataclass(frozen=True)
class FrozenBenchmarkInput:
    ticker: str
    prices: pd.DataFrame


def read_frozen_input(snapshot: Path, entry: dict, label: str) -> bytes:
    """Read the bytes described by a snapshot entry, or refuse changed input."""
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        raise ValueError(f"invalid frozen input entry: {label}")
    root = snapshot.resolve()
    path = (root / entry["path"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError("frozen frame escapes its snapshot")
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError(f"frozen input is missing: {label}") from exc
    if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
        raise ValueError(f"frozen input changed: {label}")
    return raw


class _MissingCalendarTimezone(Exception):
    """A legacy mixed-offset calendar lacks its original timezone."""


def read_calendar_csv(raw: bytes, timezone: str | None = None) -> pd.DataFrame:
    """Read a saved calendar without losing floats or inventing a source zone.

    Args:
        raw: CSV bytes containing a timestamp index.
        timezone: Original timezone, if recorded.

    Returns:
        The frame with its original calendar when recoverable.

    Raises:
        ValueError: If the calendar is invalid, or mixed offsets lack timezone
            metadata. Rerun the baseline backtest to record that metadata.
    """
    frame = pd.read_csv(io.BytesIO(raw), index_col=0, parse_dates=True, float_precision="round_trip")
    index = frame.index
    try:
        if timezone is not None and (not isinstance(timezone, str) or not timezone):
            raise ValueError("invalid calendar timezone")
        if not isinstance(index, pd.DatetimeIndex):
            # Re-read original text: a datetime intermediate can lose nanoseconds.
            text_index = pd.read_csv(io.BytesIO(raw), index_col=0, dtype={0: str}).index
            iso_aware = re.compile(
                r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}"
                r"(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})"
            )
            if not all(isinstance(value, str) and iso_aware.fullmatch(value) for value in text_index):
                raise ValueError("invalid calendar")
            timestamps = [pd.Timestamp(value) for value in text_index]
            offsets = {value.utcoffset() for value in timestamps}
            if timezone is None and len(offsets) > 1:
                raise _MissingCalendarTimezone
            index = pd.DatetimeIndex(pd.to_datetime(text_index, format="ISO8601", utc=True))
            if timezone is None and timestamps:
                index = index.tz_convert(timestamps[0].tz)

        if index.hasnans or not index.is_unique:
            raise ValueError("invalid calendar")
        if timezone is not None:
            if index.tz is None:
                raise ValueError("calendar timezone does not match its input")
            index = index.tz_convert(timezone)
        frame.index = index
    except _MissingCalendarTimezone as exc:
        raise ValueError("calendar timezone cannot be recovered; rerun the baseline backtest") from exc
    except (TypeError, ValueError, OverflowError, KeyError) as exc:
        raise ValueError("invalid calendar or timezone") from exc
    return frame


def serialize_calendar_timezone(tz) -> str | None:
    """Record a named zone or a portable representation of a fixed offset.

    Args:
        tz: Source timezone object.

    Returns:
        A timezone identifier, or None for an unsupported sub-minute offset.
    """
    zone = getattr(tz, "zone", None) or getattr(tz, "key", None)
    if zone:
        return str(zone)
    offset = tz.utcoffset(None)
    if offset is not None:
        total_seconds = offset.total_seconds()
        if total_seconds % 60:
            return None
        seconds = int(total_seconds)
        sign = "+" if seconds >= 0 else "-"
        hours, remainder = divmod(abs(seconds), 3600)
        minutes = remainder // 60
        return f"{sign}{hours:02d}:{minutes:02d}"
    filename = str(getattr(tz, "_filename", "")).replace("\\", "/")
    if "/zoneinfo/" in filename:
        return filename.split("/zoneinfo/", 1)[1]
    return str(tz)


def calendar_timezone_groups(frames: dict) -> dict[str, int]:
    """Preserve the engine's original timezone equality decisions.

    Args:
        frames: Price frames keyed by symbol.

    Returns:
        Group identifiers for symbols whose timezones compare equal.
    """
    zones = []
    groups = {}
    for code, frame in frames.items():
        tz = frame.index.tz
        for group, previous in enumerate(zones):
            if tz == previous:
                break
        else:
            group = len(zones)
            zones.append(tz)
        groups[code] = group
    return groups


def validate_calendar_groups(groups, codes):
    """Validate optional source timezone groups before applying them.

    Args:
        groups: Optional mapping of symbols to timezone group identifiers.
        codes: Symbols required in the mapping.

    Returns:
        The validated mapping, or None if it was absent.

    Raises:
        ValueError: If a required group is missing or invalid.
    """
    if groups is None:
        return None
    if not isinstance(groups, dict) or any(
        code not in groups or type(groups[code]) is not int or groups[code] < 0 for code in codes
    ):
        raise ValueError("invalid calendar timezone groups")
    return groups


def frame_attrs(entry: dict, code: str) -> dict:
    """Return the frame metadata a frozen manifest entry restores.

    Other writers of frozen manifests carry their own attributes (price
    caliber, source), which are restored as written. A declared quote
    currency must be a non-empty string, because an engine that books in a
    required currency trusts it (#2534).

    Args:
        entry: A frame entry from a frozen manifest.
        code: The entry's symbol, for error messages.

    Returns:
        The declared attributes, or an empty dict.

    Raises:
        ValueError: If the attributes are not a mapping, or the quote
            currency is not a non-empty string.
    """
    attrs = entry.get("attrs", {})
    if not isinstance(attrs, dict):
        raise ValueError(f"frozen input declares invalid attributes: {code}")
    if "quote_currency" in attrs and (
        not isinstance(attrs["quote_currency"], str) or not attrs["quote_currency"]
    ):
        raise ValueError(f"frozen input declares an invalid quote currency: {code}")
    return dict(attrs)


def calendar_timezone(entry: dict, key: str = "timezone") -> str | None:
    """Return optional metadata, rejecting invalid declarations.

    Args:
        entry: Mapping containing optional timezone metadata.
        key: Metadata key to inspect.

    Returns:
        The timezone identifier, or None when absent.

    Raises:
        ValueError: If the declared timezone is invalid.
    """
    if key not in entry:
        return None
    value = entry[key]
    if not isinstance(value, str) or not value:
        raise ValueError("invalid calendar timezone")
    return value


def slice_calendar(frame: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    """Apply bounds separately so offset-bearing endpoints can cross DST.

    Args:
        frame: Frame indexed by calendar timestamps.
        start: Inclusive lower bound.
        end: Inclusive upper bound.

    Returns:
        The frame restricted to the requested calendar window.
    """
    return frame.loc[start:].loc[:end]


def write_benchmark_prices(path: Path, prices: pd.DataFrame) -> None:
    """Use one UTC offset on disk; the reference entry retains the source zone."""
    if prices.index.tz is not None:
        prices = prices.tz_convert("UTC")
    prices.to_csv(path, index_label="timestamp")


def read_benchmark_prices(raw: bytes, timezone: str | None) -> pd.DataFrame:
    prices = pd.read_csv(io.BytesIO(raw), index_col=0, parse_dates=True, float_precision="round_trip")
    if prices.empty:
        prices.index = pd.DatetimeIndex(prices.index, tz="UTC" if timezone else None)
    if not isinstance(prices.index, pd.DatetimeIndex) or not prices.index.is_unique or prices.index.hasnans:
        raise ValueError("frozen benchmark needs distinct dated bars")
    if (prices.index.tz is None) != (timezone is None):
        raise ValueError("frozen benchmark timezone does not match its input")
    if timezone is not None:
        prices = prices.tz_convert(timezone)
    if set(prices.columns) not in ({"close"}, {"open", "close"}):
        raise ValueError("frozen benchmark needs closing prices and optional opening prices")
    if not prices.empty and (
        any(not pd.api.types.is_numeric_dtype(dtype) for dtype in prices.dtypes) or prices["close"].isna().any()
    ):
        raise ValueError("frozen benchmark prices are invalid")
    return prices.sort_index()


def frozen_benchmark_entry(manifest: dict) -> dict | None:
    """Distinguish old manifests from a declared reference that cannot be used."""
    if "benchmark_input" not in manifest:
        return None
    entry = manifest["benchmark_input"]
    if not isinstance(entry, dict) or entry.get("path") != BENCHMARK_PRICE_FILENAME:
        raise ValueError("invalid frozen benchmark input entry")
    if not isinstance(entry.get("ticker"), str) or not entry["ticker"]:
        raise ValueError("frozen benchmark needs a ticker")
    return entry


def load_frozen_benchmark(manifest_path: str, manifest: dict, config: dict) -> FrozenBenchmarkInput | None:
    """Read a reference separately from the strategy's instruments and calendar."""
    entry = frozen_benchmark_entry(manifest)
    if entry is None:
        return None
    raw = read_frozen_input(Path(manifest_path).expanduser().resolve().parent, entry, "benchmark")
    ticker = entry["ticker"]
    requested = config.get("benchmark")
    if requested and requested not in ("auto", ticker):
        raise ValueError("frozen benchmark differs from the requested ticker")
    prices = read_benchmark_prices(raw, entry.get("timezone"))
    visible = slice_calendar(prices, config["start_date"], config["end_date"]).copy()
    return FrozenBenchmarkInput(ticker, visible)


def _validate_strict_perpetual_coverage(
    frame: pd.DataFrame, code: str, config: dict
) -> None:
    """Reject incomplete sealed USD-M intraday grids before simulation.

    Strict perpetual accounting observes funding at the stored bar timestamps;
    a missing bar can silently remove a settlement even when the CSV hash is
    valid. Date-only bounds still refer to the frame's calendar, whereas a
    timed bound identifies an inclusive instant. Legacy naive USD-M bar labels
    are UTC, as in the CCXT loader before its intraday clock normalization.
    """
    interval = config.get("interval", "1D")
    if (
        not config.get("perpetual_strict")
        or config.get("engine", "daily") != "daily"
        or not re.fullmatch(r"[A-Z0-9]+-USDT-PERP", code, re.I)
        or interval not in _STRICT_PERPETUAL_STEPS
    ):
        return

    step = pd.Timedelta(_STRICT_PERPETUAL_STEPS[interval])
    index = frame.index
    # The frame is sorted, sliced, nonempty, and checked for distinct dates.
    # Check the venue's phase and every adjacent interval directly; don't
    # allocate a date_range proportional to untrusted requested dates.
    utc = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
    aligned = utc[0] == utc[0].floor(step)
    continuous = ((utc[1:] - utc[:-1]) == step).all()

    # Probe the immediately preceding and following grid openings using the
    # very same calendar selection as the real input. This catches truncated
    # leading/trailing coverage without reinterpreting partial date strings,
    # offset bounds, or local calendar days across DST. Timedelta arithmetic
    # on aware timestamps advances elapsed time, not local wall-clock time.
    adjacent = pd.DataFrame(index=pd.DatetimeIndex([index[0] - step, index[-1] + step]))
    uncovered = slice_calendar(adjacent, config["start_date"], config["end_date"])
    if not aligned or not continuous or len(uncovered.index):
        raise ValueError(
            f"incomplete strict perpetual frozen data coverage for {code}: "
            f"expected a continuous {interval} UTC grid over the requested window; "
            f"got {len(utc)} bars from {utc[0].isoformat()} to {utc[-1].isoformat()}. "
            "Provide the complete snapshot or request a covered window."
        )


def load_frozen_frames(
    manifest_path: str, config: dict, *, roots: FileRoots
) -> tuple[dict, dict]:
    """Read sealed price inputs, filtering before a strategy sees any rows.

    Args:
        manifest_path: Manifest inside an allowed run root.
        config: Requested symbols, date range, and bar interval.

    Returns:
        Frames and the original snapshot metadata.

    Raises:
        ValueError: If a file changed, escapes the snapshot, or lacks coverage.
    """
    from src.tools.path_utils import safe_run_dir

    path = Path(manifest_path).expanduser().resolve()
    safe_run_dir(str(path.parent), roots=roots)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise ValueError("unsupported frozen-data manifest")
    if manifest.get("interval") != config.get("interval", "1D"):
        raise ValueError("frozen data interval differs from the requested interval")
    frames = {}
    for code in config["codes"]:
        code = code.removeprefix("local:")
        entry = manifest.get("frames", {}).get(code)
        if entry is None:
            raise ValueError(f"frozen snapshot has no data for {code}")
        raw = read_frozen_input(path.parent, entry, code)
        frame = read_calendar_csv(raw, calendar_timezone(entry))
        if not isinstance(frame.index, pd.DatetimeIndex) or not frame.index.is_unique:
            raise ValueError(f"frozen input needs distinct dated bars: {code}")
        frame = frame.sort_index()
        frame = slice_calendar(frame, config["start_date"], config["end_date"]).copy()
        if frame.empty:
            raise ValueError(f"frozen input has no bars in the requested window: {code}")
        if not {"open", "high", "low", "close"}.issubset(frame.columns):
            raise ValueError(f"frozen input lacks OHLC fields: {code}")
        validate_ohlc(frame, strategy="raise", allow_nonpositive_prices=config.get("allow_nonpositive_prices", False))
        _validate_strict_perpetual_coverage(frame, code, config)
        frame.attrs.update(frame_attrs(entry, code))
        frames[code] = frame
    return frames, manifest
