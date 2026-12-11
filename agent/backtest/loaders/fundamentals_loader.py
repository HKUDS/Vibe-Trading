"""Translate sparse SEC facts into PIT-safe daily fundamental panels.

The loader's core invariant is point-in-time safety: values become visible on
their SEC ``filed`` date, never on ``period_end``. Phase 1 implements the SEC
branch only. ``freq="ttm"`` uses a pragmatic Phase-1 approximation: known
income-statement and cash-flow concepts are rolling four-quarter sums keyed by
``period_end`` and anchored by the latest ``filed`` date in the rolling window;
balance-sheet and share-count concepts use the latest quarterly value. SEC
companyfacts can mix true-quarter, year-to-date, and annual facts, so upstream
schema normalization may still be needed for issuer-specific precision.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterable
from typing import Any

import pandas as pd

from backtest.loaders import sec_edgar_client
from backtest.loaders.base import cached_loader_fetch, validate_date_range
from backtest.loaders.sec_frames import ANNUAL_SPAN_DAYS, QUARTER_SPAN_DAYS, is_currency_unit

logger = logging.getLogger(__name__)

# Names what the cached per-symbol frame holds; change it whenever the selection
# rules or the frame's shape change, so an older entry is never served.
_CACHE_REVISION = "q4-first-available-v5"
# Each raw field travels with the SEC unit key of the fact it shows, in a
# column named ``<field>`` + this suffix.
_UNIT_SUFFIX = ":unit"

_VALID_FREQS = {"annual", "quarterly", "ttm"}
_ANNUAL_FORMS = {"10-K"}
_QUARTERLY_FORMS = {"10-Q", "10-K"}

_FLOW_CONCEPTS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "CostOfGoodsAndServicesSold",
    "CostOfRevenue",
    "GrossProfit",
    "OperatingIncomeLoss",
    "NetIncomeLoss",
    "ProfitLoss",
    "NetCashProvidedByUsedInOperatingActivities",
    "PaymentsToAcquirePropertyPlantAndEquipment",
}


def _extract_concept_series(
    facts: dict[str, Any],
    concepts: list[str],
    freq: str,
    *,
    pit: bool = True,
) -> pd.DataFrame:
    """Extract a sparse ``period_end``/``filed``/``value``/``unit`` series.

    Args:
        facts: SEC companyfacts payload.
        concepts: Ordered us-gaap concept aliases to union.
        freq: ``"annual"``, ``"quarterly"``, or ``"ttm"``.
        pit: When true, duplicate ``period_end`` rows keep the earliest filing;
            when false, they keep the latest filing for research mode. Facts
            sharing the kept filing date resolve to the highest-priority alias
            in both modes.

    Returns:
        DataFrame with ``period_end``, ``filed``, ``value`` and ``unit``
        columns. A row whose value is NaN is an unavailable observation: its
        operands were filed in different units, so the value stops being
        carried forward on that filing date.

    Raises:
        ValueError: If ``freq`` is unsupported.
    """
    if freq not in _VALID_FREQS:
        raise ValueError(f"unsupported fundamental freq: {freq}")

    rows: list[dict[str, Any]] = []
    us_gaap = facts.get("facts", {}).get("us-gaap", {})
    for concept_order, concept in enumerate(concepts):
        concept_node = us_gaap.get(concept, {})
        units = concept_node.get("units", {}) if isinstance(concept_node, dict) else {}
        if not isinstance(units, dict):
            continue
        for unit, unit_items in units.items():
            if not isinstance(unit_items, list):
                continue
            for item in unit_items:
                if not isinstance(item, dict):
                    continue
                if not _form_allowed(str(item.get("form", "")), freq):
                    continue
                rows.append(
                    {
                        "period_start": item.get("start"),
                        "period_end": item.get("end"),
                        "filed": item.get("filed"),
                        "value": item.get("val"),
                        "unit": str(unit),
                        "_concept_order": concept_order,
                    }
                )

    columns = ["period_end", "filed", "value", "unit"]
    if not rows:
        return pd.DataFrame(columns=columns)

    df = pd.DataFrame(rows)
    df["period_start"] = pd.to_datetime(df["period_start"], errors="coerce").dt.normalize()
    df["period_end"] = pd.to_datetime(df["period_end"], errors="coerce").dt.normalize()
    df["filed"] = pd.to_datetime(df["filed"], errors="coerce").dt.normalize()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df.dropna(subset=["period_end", "filed", "value"])
    if df.empty:
        return pd.DataFrame(columns=columns)

    # Rows are deduplicated keeping the first (PIT) or last (research) filing,
    # so alias rank sorts the same way: whichever row is kept on a shared
    # filing date is the highest-priority alias, never the lowest.
    keep = "first" if pit else "last"
    rank_ascending = pit
    if _is_flow_concept_series(concepts):
        # Duration entries mix true quarters, year-to-date frames sharing the
        # same end date, and full-year frames; summing them blindly double
        # counts. Select by (start, end) span before any dedupe or rolling.
        df = df.dropna(subset=["period_start"])
        df = df.sort_values(
            ["period_start", "period_end", "filed", "_concept_order"],
            ascending=[True, True, True, rank_ascending],
        )
        df = df.drop_duplicates(subset=["period_start", "period_end"], keep=keep)
        duration = (df["period_end"] - df["period_start"]).dt.days
        if freq == "annual":
            df = df[duration.between(*ANNUAL_SPAN_DAYS)]
        else:
            df = _quarterly_flow_frames(df, duration, pit=pit)
    else:
        # A duration concept that is not summed (a weighted-average share
        # count) still files the quarter, a year-to-date span and the full
        # year under one end date and filing date; keep only the span the
        # cadence asks for, so row order never decides which average is served.
        # Instant facts carry no start and are kept as filed.
        duration = (df["period_end"] - df["period_start"]).dt.days
        span = ANNUAL_SPAN_DAYS if freq == "annual" else QUARTER_SPAN_DAYS
        df = df[df["period_start"].isna() | duration.between(*span)]
        df = df.sort_values(
            ["period_end", "filed", "_concept_order"],
            ascending=[True, True, rank_ascending],
        )

    df = df.drop_duplicates(subset=["period_end"], keep=keep).sort_values("period_end")

    if freq == "ttm" and _is_flow_concept_series(concepts):
        df = _to_ttm_flow_series(df)

    return df.loc[:, columns].sort_values("period_end").reset_index(drop=True)


def _quarterly_flow_frames(df: pd.DataFrame, duration: pd.Series, *, pit: bool) -> pd.DataFrame:
    """Return true-quarter flow frames, deriving fiscal Q4 from 10-K full years.

    Filers like AAPL report Q4 only inside the 10-K full-year frame, so a
    missing quarter ending at the fiscal year end is synthesized as
    ``FY - (Q1 + Q2 + Q3)``. The synthesized row is anchored on the latest
    input ``filed`` date, which keeps it PIT-safe. When the inputs were filed
    in different units the row is kept with a NaN value, an unavailable
    observation, rather than subtracting one currency from another.

    A directly filed Q4 normally takes precedence. In PIT mode, though, each
    period keeps its first observation, so a same-unit estimate whose last
    input was filed strictly before the first direct Q4 is that observation
    and replaces the direct row; otherwise a direct Q4 filed a year later as a
    comparative would erase a quarter that was knowable all along.

    Args:
        df: Deduplicated duration rows with ``period_start``, ``period_end``,
            ``filed``, ``value`` and ``unit`` columns.
        duration: Day span of each row of ``df``.
        pit: Whether the panel is point-in-time (first filed) or research.

    Returns:
        True-quarter rows plus any synthesized fiscal Q4 rows.
    """
    quarters = df[duration.between(*QUARTER_SPAN_DAYS)].copy()
    annuals = df[duration.between(*ANNUAL_SPAN_DAYS)]
    first_direct_filed = quarters.groupby("period_end")["filed"].min()
    synthesized: list[dict[str, Any]] = []
    superseded: set[pd.Timestamp] = set()
    for annual in annuals.to_dict("records"):
        direct_filed = first_direct_filed.get(annual["period_end"])
        if direct_filed is not None and not pit:
            continue
        inside = quarters[
            (quarters["period_start"] >= annual["period_start"])
            & (quarters["period_end"] < annual["period_end"])
        ]
        if len(inside) != 3:
            continue
        same_unit = set(inside["unit"]) == {annual["unit"]}
        filed = max(annual["filed"], inside["filed"].max())
        if direct_filed is not None:
            if not (same_unit and filed < direct_filed):
                continue
            superseded.add(annual["period_end"])
        synthesized.append(
            {
                "period_start": inside["period_end"].max(),
                "period_end": annual["period_end"],
                "filed": filed,
                "value": annual["value"] - inside["value"].sum() if same_unit else float("nan"),
                "unit": annual["unit"] if same_unit else None,
                "_concept_order": annual["_concept_order"],
            }
        )
    quarters = quarters[~quarters["period_end"].isin(superseded)]
    if synthesized:
        quarters = pd.concat([quarters, pd.DataFrame(synthesized)], ignore_index=True)
    return quarters


def _ffill_pit(series: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Carry each observation forward from its ``filed`` date onto ``index``.

    Observations, not values, are carried: an unavailable observation (NaN
    value) replaces the previous value from its filing date on instead of
    being skipped. Of several observations filed on one day, the one with the
    latest ``period_end`` wins.

    Args:
        series: DataFrame containing ``period_end``, ``filed``, ``value`` and
            ``unit`` columns.
        index: Sorted target dates.

    Returns:
        DataFrame indexed like ``index`` with ``value`` and ``unit`` columns.
    """
    target_index = pd.DatetimeIndex(index)
    sparse = series.copy()
    sparse["filed"] = pd.to_datetime(sparse["filed"], errors="coerce").dt.normalize()
    sparse["value"] = pd.to_numeric(sparse["value"], errors="coerce")
    sparse = sparse.dropna(subset=["filed"]).sort_values(["filed", "period_end"], kind="stable")
    if sparse.empty:
        return pd.DataFrame({"value": float("nan"), "unit": None}, index=target_index)

    observations = sparse.set_index("filed")[["value", "unit"]]
    observations = observations[~observations.index.duplicated(keep="last")]
    return observations.reindex(target_index, method="ffill")


def load_fundamental_panel(
    symbols: list[str],
    fields: list[str],
    start: str,
    end: str,
    freq: str = "ttm",
    pit: bool = True,
    source: str = "auto",
    index: pd.DatetimeIndex | None = None,
) -> dict[str, pd.DataFrame]:
    """Load SEC fundamental fields as dense date-by-symbol panels.

    Args:
        symbols: Tickers to load.
        fields: Unified schema field names, raw or derived.
        start: Inclusive start date.
        end: Inclusive end date.
        freq: ``"annual"``, ``"quarterly"``, or ``"ttm"``.
        pit: True keeps first filed facts per period; false keeps latest filed.
        source: ``"auto"`` or ``"sec"``. Phase 1 routes both to SEC.
        index: Optional target date index. When omitted, calendar days from
            ``start`` through ``end`` are used. SEC filing dates carry no time
            or zone, so each label is matched on its local calendar date; a
            zoned, intraday, repeated or unordered index is returned exactly
            as given.

    Returns:
        Mapping ``field -> DataFrame(index=dates, columns=symbols)``.

    Raises:
        ValueError: If source or frequency is unsupported.
        RuntimeError: If the fundamental schema module is unavailable.
    """
    validate_date_range(start, end)
    if freq not in _VALID_FREQS:
        raise ValueError(f"unsupported fundamental freq: {freq}")
    if source not in {"auto", "sec"}:
        raise ValueError("Phase 1 fundamentals loader supports source='auto' or 'sec' only")

    target_index = _target_index(start, end, index)
    dates = _local_dates(target_index)
    schema = _load_schema()
    requested_fields = [_resolve_field_name(schema, field) for field in fields]
    raw_fields = sorted(_collect_raw_fields(schema, requested_fields))
    symbol_list = list(symbols)
    # Derived fields look back LOOKBACK_DAYS from each requested date, so they
    # are computed on a grid holding those lookback dates too, never only the
    # requested window. Filings are aligned once on a daily calendar spanning
    # the grid; that calendar, not the caller's index, keys the cache.
    lookback = pd.Timedelta(days=int(getattr(schema, "LOOKBACK_DAYS", 0)))
    grid = dates.append(dates - lookback).dropna().unique().sort_values()
    calendar = pd.date_range(
        min([pd.Timestamp(start).normalize() - lookback, *grid[:1]]),
        max([pd.Timestamp(end).normalize(), *grid[-1:]]),
        freq="D",
    )

    ciks = _resolve_ciks(symbol_list)
    symbol_raw_frames = {
        symbol: _load_symbol_raw_frame(
            symbol=symbol,
            cik=ciks.get(symbol),
            raw_fields=raw_fields,
            schema=schema,
            start=start,
            end=end,
            freq=freq,
            pit=pit,
            calendar=calendar,
        ).reindex(grid)
        for symbol in symbol_list
    }

    panels: dict[str, pd.DataFrame] = {}
    units: dict[str, pd.DataFrame] = {}
    for field in raw_fields:
        panels[field] = pd.DataFrame(
            {symbol: symbol_raw_frames[symbol][field] for symbol in symbol_list},
            index=grid,
            columns=symbol_list,
        ).astype("float64")
        units[field] = pd.DataFrame(
            {symbol: symbol_raw_frames[symbol][field + _UNIT_SUFFIX] for symbol in symbol_list},
            index=grid,
            columns=symbol_list,
        ).astype("object")

    # Raw fields may declare a fallback derivation (e.g. gross_profit =
    # revenue - cogs). Fill only cells where the directly-reported concept was
    # absent; reported values win.
    for field in raw_fields:
        spec = _raw_field_spec(schema, field)
        if spec is None:
            continue
        deps = [str(dep) for dep in _spec_get(spec, "dependencies") or ()]
        compute = _spec_get(spec, "compute")
        if not callable(compute) or not deps:
            continue
        dep_frames = {dep: panels.get(dep) for dep in deps}
        if any(frame is None for frame in dep_frames.values()):
            continue
        fallback = _compute_derived(spec, dep_frames).reindex(index=grid, columns=symbol_list)
        fallback = _without_currency_mix(fallback, spec, [units[dep] for dep in deps])
        filled = panels[field].isna() & fallback.notna()
        panels[field] = panels[field].where(~filled, fallback)
        units[field] = units[field].where(~filled, units[deps[0]])

    def panel_for(field: str) -> pd.DataFrame:
        if field in panels:
            return panels[field]
        derived = _derived_field(schema, field)
        if derived is None:
            panels[field] = _empty_panel(grid, symbol_list)
            return panels[field]
        deps = {
            _resolve_field_name(schema, dep): panel_for(_resolve_field_name(schema, dep))
            for dep in _derived_dependencies(derived)
        }
        computed = _compute_derived(derived, deps).reindex(index=grid, columns=symbol_list)
        dep_units = [units[dep] for dep in deps if dep in units]
        panels[field] = _without_currency_mix(computed, derived, dep_units)
        return panels[field]

    def on_requested_index(frame: pd.DataFrame) -> pd.DataFrame:
        requested = frame.reindex(index=dates)
        requested.index = target_index
        return requested

    return {field: on_requested_index(panel_for(field)) for field in requested_fields}


def _without_currency_mix(
    values: pd.DataFrame, spec: Any, unit_frames: list[pd.DataFrame]
) -> pd.DataFrame:
    """Blank cells whose operands were filed in more than one currency.

    Every operand's unit is compared on the date the formula samples it: the
    date itself, plus the lagged date when the spec declares a ``unit_lag``
    (the same lag its ``compute`` applies, e.g. a 365-day growth lookback).
    Non-currency units such as ``shares`` or ``pure`` are not compared.

    Args:
        values: Computed result, aligned with every unit panel.
        spec: Derived-field or raw-fallback schema entry.
        unit_frames: Unit panels of the operands that carry a filed unit.

    Returns:
        ``values`` with NaN wherever the operands' currencies differ.
    """
    lag = _spec_get(spec, "unit_lag")
    samples = [*unit_frames, *(lag(frame) for frame in unit_frames if callable(lag))]
    conflict = pd.DataFrame(False, index=values.index, columns=values.columns)
    seen = None
    for sample in samples:
        codes = [unit for unit in pd.unique(sample.to_numpy().ravel()) if is_currency_unit(unit)]
        currency = sample.where(sample.isin(codes))
        if seen is None:
            seen = currency
            continue
        conflict |= seen.notna() & currency.notna() & (seen != currency)
        seen = seen.where(seen.notna(), currency)
    return values.mask(conflict)


def _form_allowed(form: str, freq: str) -> bool:
    if freq == "annual":
        return form in _ANNUAL_FORMS
    if freq in {"quarterly", "ttm"}:
        return form in _QUARTERLY_FORMS
    return False


def _is_flow_concept_series(concepts: Iterable[str]) -> bool:
    return any(concept in _FLOW_CONCEPTS for concept in concepts)


def _to_ttm_flow_series(df: pd.DataFrame) -> pd.DataFrame:
    """Sum four adjacent quarters into trailing-twelve-month rows.

    Args:
        df: True-quarter rows with ``period_start``, ``period_end``,
            ``filed``, ``value`` and ``unit`` columns.

    Returns:
        One row per complete four-quarter window, filed on the latest input
        filing date. A window over quarters filed in different units, or over
        an unavailable quarter, is kept with a NaN value as an unavailable
        observation.
    """
    ttm = df.sort_values("period_end").copy()
    ttm["value"] = ttm["value"].rolling(window=4, min_periods=4).sum()
    # Four rows are a trailing year only when they are four adjacent quarters;
    # a quarter missing from the facts would otherwise sum a 15-month window.
    window_days = (ttm["period_end"] - ttm["period_start"].shift(3)).dt.days
    complete = window_days.between(*ANNUAL_SPAN_DAYS)
    units = list(ttm["unit"])
    one_unit = pd.Series(
        [pos >= 3 and len(set(units[pos - 3 : pos + 1])) == 1 for pos in range(len(units))],
        index=ttm.index,
    )
    ttm["value"] = ttm["value"].where(one_unit)
    ttm["unit"] = ttm["unit"].where(one_unit & ttm["value"].notna(), None)
    filed_values = list(ttm["filed"])
    ttm["filed"] = [
        pd.NaT if pos < 3 else max(filed_values[pos - 3 : pos + 1])
        for pos in range(len(filed_values))
    ]
    return ttm[complete].dropna(subset=["filed"])


def _target_index(
    start: str,
    end: str,
    index: pd.DatetimeIndex | None,
) -> pd.DatetimeIndex:
    if index is not None:
        return pd.DatetimeIndex(index)
    return pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="D")


def _local_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Return each label's local calendar date, tz-naive, in the same order.

    Args:
        index: Requested dates, tz-aware or naive, possibly intraday.

    Returns:
        Midnight-normalized naive dates; a zoned label keeps its wall-clock day.
    """
    if index.tz is not None:
        index = index.tz_localize(None)
    return index.normalize()


def _load_schema() -> Any:
    try:
        return importlib.import_module("backtest.loaders._fundamental_schema")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "backtest.loaders._fundamental_schema is required for fundamentals loading"
        ) from exc


def _resolve_field_name(schema: Any, field: str) -> str:
    normalized = str(field).removeprefix("fund:")
    resolver = getattr(schema, "resolve_field", None)
    if not callable(resolver):
        return normalized
    resolved = resolver(normalized)
    if isinstance(resolved, str):
        return resolved.removeprefix("fund:")
    name = getattr(resolved, "name", None)
    if isinstance(name, str):
        return name.removeprefix("fund:")
    return normalized


def _collect_raw_fields(schema: Any, fields: Iterable[str]) -> set[str]:
    raw: set[str] = set()
    visiting: set[str] = set()

    def visit(field: str) -> None:
        if field in visiting:
            raise ValueError(f"cyclic derived fundamental field: {field}")
        visiting.add(field)
        derived = _derived_field(schema, field)
        if derived is None:
            raw.add(field)
            spec = _raw_field_spec(schema, field)
            if spec is not None:
                for dep in _spec_get(spec, "dependencies") or ():
                    visit(_resolve_field_name(schema, str(dep)))
        else:
            for dep in _derived_dependencies(derived):
                visit(_resolve_field_name(schema, dep))
        visiting.remove(field)

    for field in fields:
        visit(field)
    return raw


def _derived_field(schema: Any, field: str) -> Any | None:
    return getattr(schema, "DERIVED_FIELDS", {}).get(field)


def _raw_field_spec(schema: Any, field: str) -> Any | None:
    raw_fields = getattr(schema, "RAW_FIELDS", {})
    if isinstance(raw_fields, dict):
        return raw_fields.get(field)
    return getattr(raw_fields, field, None)


def _spec_get(derived: Any, key: str) -> Any:
    """Read a derived-field spec entry from either a mapping or an object."""
    if isinstance(derived, dict):
        return derived.get(key)
    return getattr(derived, key, None)


def _derived_dependencies(derived: Any) -> list[str]:
    deps = _spec_get(derived, "dependencies") or ()
    return [str(dep) for dep in deps]


def _compute_derived(derived: Any, dependencies: dict[str, pd.DataFrame]) -> pd.DataFrame:
    compute = _spec_get(derived, "compute")
    if not callable(compute):
        raise ValueError(f"derived field has no callable compute: {derived!r}")
    try:
        result = compute(dependencies)
    except TypeError:
        result = compute(**dependencies)
    if not isinstance(result, pd.DataFrame):
        result = pd.DataFrame(result)
    return result


def _resolve_ciks(symbols: list[str]) -> dict[str, str | None]:
    """Map each symbol to its SEC CIK.

    Args:
        symbols: Requested symbols.

    Returns:
        A symbol -> CIK mapping; the value is ``None`` for a symbol the SEC
        ticker table does not carry.

    Raises:
        ValueError: If no symbol resolves. Returning an all-null panel here
            reads as "this issuer reports nothing" rather than "this loader
            cannot serve this market", which is the more damaging of the two.
    """
    ciks: dict[str, str | None] = {}
    missing: list[str] = []
    for symbol in symbols:
        cik = sec_edgar_client.cik_for(symbol)
        ciks[symbol] = cik
        if cik is None:
            missing.append(symbol)
    if missing:
        logger.warning("No SEC CIK for symbols: %s", ", ".join(missing))
    if symbols and len(missing) == len(symbols):
        raise ValueError(
            f"no SEC CIK resolved for any of: {', '.join(missing)}. The "
            "fundamentals loader is US-only (SEC XBRL); pass a US ticker with "
            "or without a .US suffix, e.g. 'AAPL' or 'AAPL.US'."
        )
    return ciks


def _load_symbol_raw_frame(
    *,
    symbol: str,
    cik: str | None,
    raw_fields: list[str],
    schema: Any,
    start: str,
    end: str,
    freq: str,
    pit: bool,
    calendar: pd.DatetimeIndex,
) -> pd.DataFrame:
    """Return one symbol's raw fields aligned to every day of ``calendar``.

    Args:
        symbol: Requested symbol.
        cik: Its SEC CIK, or ``None`` when unresolved.
        raw_fields: Raw schema fields to extract.
        schema: The fundamental schema module.
        freq: ``"annual"``, ``"quarterly"``, or ``"ttm"``.
        pit: Point-in-time (first filed) or research (latest filed) selection.
        calendar: Consecutive daily dates; its bounds key the cache entry.

    Returns:
        DataFrame indexed by ``calendar`` with one value column and one unit
        column (see :data:`_UNIT_SUFFIX`) per raw field.
    """
    if cik is None:
        return _empty_field_frame(calendar, raw_fields)

    def fetch() -> pd.DataFrame:
        return _fetch_symbol_raw_frame(
            symbol=symbol,
            cik=cik,
            raw_fields=raw_fields,
            schema=schema,
            freq=freq,
            pit=pit,
            index=calendar,
        )

    cached = cached_loader_fetch(
        source="sec_fundamentals",
        symbol=symbol,
        timeframe=f"{freq}:pit={int(pit)}",
        start_date=calendar[0].strftime("%Y-%m-%d"),
        end_date=calendar[-1].strftime("%Y-%m-%d"),
        fields=raw_fields,
        fetch=fetch,
        source_revision=_CACHE_REVISION,
    )
    if cached is None:
        return _empty_field_frame(calendar, raw_fields)
    return cached.reindex(index=calendar, columns=_frame_columns(raw_fields))


def _fetch_symbol_raw_frame(
    *,
    symbol: str,
    cik: str,
    raw_fields: list[str],
    schema: Any,
    freq: str,
    pit: bool,
    index: pd.DatetimeIndex,
) -> pd.DataFrame:
    try:
        facts = sec_edgar_client.get_company_facts(cik)
    except Exception as exc:  # noqa: BLE001 - one bad symbol should not abort the panel
        logger.warning("SEC companyfacts failed for %s: %s", symbol, exc)
        return _empty_field_frame(index, raw_fields)

    frame = _empty_field_frame(index, raw_fields)
    concept_map = getattr(schema, "SEC_CONCEPT_MAP", {})
    for field in raw_fields:
        concepts = list(concept_map.get(field, ()))
        if not concepts:
            logger.warning("SEC concept miss for %s field %s: no aliases configured", symbol, field)
            continue
        sparse = _extract_concept_series(facts, concepts, freq, pit=pit)
        if sparse.empty:
            logger.warning(
                "SEC concept miss for %s field %s: aliases=%s",
                symbol,
                field,
                ",".join(concepts),
            )
            continue
        aligned = _ffill_pit(sparse, index)
        frame[field] = aligned["value"]
        frame[field + _UNIT_SUFFIX] = aligned["unit"]
    return frame


def _frame_columns(fields: list[str]) -> list[str]:
    return [*fields, *(field + _UNIT_SUFFIX for field in fields)]


def _empty_field_frame(index: pd.DatetimeIndex, fields: list[str]) -> pd.DataFrame:
    frame = pd.DataFrame(index=index, columns=fields, dtype="float64")
    for field in fields:
        frame[field + _UNIT_SUFFIX] = pd.Series(None, index=index, dtype="object")
    return frame


def _empty_panel(index: pd.DatetimeIndex, symbols: list[str]) -> pd.DataFrame:
    return pd.DataFrame(index=index, columns=symbols, dtype="float64")
