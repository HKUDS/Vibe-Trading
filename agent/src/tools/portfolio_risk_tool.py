"""Agent tool: portfolio risk x-ray (Portfolio Studio slice).

Wraps ``backtest.risk_xray.compute_risk_xray`` with data fetching through the
standard loader fallback chain (``src.market_data.fetch_market_data``), so the
agent can ask "how risky is this basket" without caring which source serves
the prices. The computation itself is pure and unit-tested directly; this
file only does argument handling, panel shaping, and the JSON envelope.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import pandas as pd

from backtest.loaders.base import is_intraday_interval
from backtest.metrics import calc_bars_per_year
from backtest.runner import _detect_source
from backtest.risk_xray import MIN_HISTORY_DAYS, PERIODS_PER_YEAR, compute_risk_xray
from src.agent.tools import BaseTool
from src.market_data import fetch_market_data

logger = logging.getLogger(__name__)

_DEFAULT_LOOKBACK_DAYS = 365
_MAX_SYMBOLS = 50

# Candidate record keys that may carry the bar's date/timestamp after
# ``DataFrame.reset_index().to_dict("records")`` — loaders name the index
# differently ("date", "datetime", "trade_date", ...).
_DATE_KEYS = ("date", "datetime", "trade_date", "time", "timestamp")


def _bar_times(times: list[Any]) -> Any:
    """Index bar labels so series from different sources join on the instant.

    Intraday labels arrive as ISO strings carrying their exchange's offset;
    as text, two spellings of one instant would never meet. They become
    instants on UTC; labels without an offset (session dates) stay as given.

    Args:
        times: One symbol's bar labels in loader order.

    Returns:
        A ``DatetimeIndex`` on UTC when every label carries an offset,
        otherwise ``times`` unchanged.
    """
    try:
        stamps = [pd.Timestamp(value) for value in times]
    except (TypeError, ValueError):
        return times
    if stamps and all(stamp.tzinfo is not None for stamp in stamps):
        return pd.DatetimeIndex(pd.to_datetime(stamps, utc=True))
    return times


class PortfolioRiskXrayTool(BaseTool):
    """Compute concentration, volatility, drawdown, tail risk, and
    co-movement for a weighted basket of symbols."""

    name = "portfolio_risk_xray"
    description = (
        "Risk x-ray of a weighted basket of symbols: fetch "
        "recent closes through the data fallback chain and compute "
        "concentration (HHI/effective N), annualized volatility and signed per-asset volatility contributions, max drawdown "
        "and observed drawdown periods, historical VaR/expected shortfall, "
        "diversification ratio, and correlation/beta. Drawdown periods use a "
        "constant-weight return model and observed bar durations, not account NAV. "
        "Long-only baskets are normalized to sum to 1; "
        "baskets with short positions preserve their signed exposure scale."
    )
    catalog_summary = "Risk X-ray of a weighted basket: concentration, volatility, drawdown, VaR/ES, correlation; pairs with portfolio_summary."
    parameters = {
        "type": "object",
        "properties": {
            "symbols": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Symbols in the basket, e.g. [\"AAPL\", \"MSFT\", \"SPY\"].",
            },
            "weights": {
                "type": "object",
                "additionalProperties": {"type": "number"},
                "description": "Optional symbol → weight map. Equal weights when omitted.",
            },
            "start_date": {
                "type": "string",
                "description": (
                    "YYYY-MM-DD. Defaults to one year before end_date; monthly "
                    "bars use enough calendar months to meet the minimum history."
                ),
            },
            "end_date": {
                "type": "string",
                "description": "YYYY-MM-DD. Defaults to today (UTC).",
            },
            "source": {
                "type": "string",
                "description": "Data source preference; 'auto' (default) walks the fallback chain.",
            },
            "interval": {
                "type": "string",
                "description": "Bar interval passed to the loaders; defaults to '1D'.",
            },
        },
        "required": ["symbols"],
    }

    def __init__(self, data_fetcher: Callable[..., dict[str, Any]] | None = None) -> None:
        # Injectable for tests; production uses the real fallback chain.
        self._fetch = data_fetcher or fetch_market_data

    def execute(self, **kwargs: Any) -> str:
        try:
            return self._run(**kwargs)
        except Exception as exc:  # noqa: BLE001 — tool must always return JSON
            logger.warning("portfolio_risk_xray failed: %s", exc)
            return json.dumps(
                {"status": "error", "error": str(exc)}, ensure_ascii=False, allow_nan=False
            )

    # ------------------------------------------------------------------
    def _run(self, **kwargs: Any) -> str:
        symbols = kwargs.get("symbols")
        if not isinstance(symbols, list) or not symbols or not all(
            isinstance(s, str) and s.strip() for s in symbols
        ):
            raise ValueError("symbols must be a non-empty list of strings")
        symbols = [s.strip() for s in symbols]
        if len(symbols) > _MAX_SYMBOLS:
            raise ValueError(f"too many symbols ({len(symbols)}); cap is {_MAX_SYMBOLS}")

        weights, excluded_zero_weight_symbols = self._parse_weights(
            kwargs.get("weights"), symbols
        )
        symbols = [symbol for symbol in symbols if symbol in weights]
        source = str(kwargs.get("source") or "auto")
        interval = str(kwargs.get("interval") or "1D").strip()
        start_date, end_date = self._parse_dates(
            kwargs.get("start_date"), kwargs.get("end_date"), interval
        )

        raw = self._fetch(
            codes=symbols,
            start_date=start_date,
            end_date=end_date,
            source=source,
            interval=interval,
            # Volatility, VaR/ES and drawdown need consecutive bars; the
            # shared row cap would sample the series down on longer windows.
            max_rows=0,
            include_provenance=True,
        )
        closes, observed = self._price_panel(raw, symbols)
        unresolved = raw.get("_unresolved") if isinstance(raw, Mapping) else None
        periods_per_year = self._periods_per_year(
            interval, source, raw, list(closes.columns)
        )
        report = compute_risk_xray(
            closes, weights, periods_per_year=periods_per_year, observed=observed
        )
        envelope = {
            "status": "ok",
            "data": report,
            "meta": {
                "start_date": start_date,
                "end_date": end_date,
                "interval": interval,
                "source": source,
                "periods_per_year": periods_per_year,
                "unresolved_symbols": list(unresolved or []),
                "excluded_zero_weight_symbols": excluded_zero_weight_symbols,
            },
        }
        return json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False)

    # ------------------------------------------------------------------
    @staticmethod
    def _parse_weights(
        raw: Any, symbols: list[str]
    ) -> tuple[dict[str, float], list[str]]:
        if raw is None:
            return {sym: 1.0 / len(symbols) for sym in symbols}, []
        if not isinstance(raw, Mapping):
            raise ValueError("weights must be an object mapping symbol → number")
        unknown = [sym for sym in raw if sym not in symbols]
        if unknown:
            raise ValueError(f"weights name symbols not in the basket: {sorted(unknown)}")
        missing = [sym for sym in symbols if sym not in raw]
        if missing:
            raise ValueError(f"weights missing basket symbols: {sorted(missing)}")
        weights = {}
        excluded = []
        for symbol in symbols:
            try:
                weight = float(raw[symbol])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"weight for {symbol!r} is not a number") from exc
            if not math.isfinite(weight):
                raise ValueError(f"weight for {symbol!r} is not finite")
            if weight == 0:
                excluded.append(symbol)
            else:
                weights[symbol] = weight
        if not weights:
            raise ValueError("weights must include at least one nonzero position")
        return weights, excluded

    @staticmethod
    def _periods_per_year(
        interval: str, source: str, raw: Any, symbols: list[str]
    ) -> int | None:
        """Return the annualization factor for the served bars.

        Weekly and monthly bars count calendar periods and daily bars keep the
        252-day convention. Intraday bars count a session's bars, which differ
        by market (78 five-minute bars on a US session, 48 on an A-share one),
        so they use the per-source table the backtest runner annualizes with,
        keyed by the source that actually served each symbol.

        Args:
            interval: Requested bar interval.
            source: Requested source, ``"auto"`` for the fallback chain.
            raw: Fetch envelope; its ``_provenance`` names each serving source.
            symbols: Symbols that returned prices.

        Returns:
            Bars per year, or ``None`` when the symbols' sessions hold
            different bar counts, which annualizes from the observed span like
            a cross-market backtest.
        """
        token = interval.strip()
        if token == "1M" or token.lower() == "1w":
            return calc_bars_per_year(token)
        if not is_intraday_interval(token):
            return PERIODS_PER_YEAR
        provenance = raw.get("_provenance") if isinstance(raw, Mapping) else None
        provenance = provenance if isinstance(provenance, Mapping) else {}
        counts = set()
        for symbol in symbols:
            entry = provenance.get(symbol)
            served = entry.get("source") if isinstance(entry, Mapping) else None
            if not served:
                served = source if source != "auto" else _detect_source(symbol)
            counts.add(calc_bars_per_year(token, served))
        return counts.pop() if len(counts) == 1 else None

    @staticmethod
    def _parse_dates(
        start_raw: Any, end_raw: Any, interval: str = "1D"
    ) -> tuple[str, str]:
        end = (
            datetime.strptime(end_raw, "%Y-%m-%d").date()
            if isinstance(end_raw, str) and end_raw
            else datetime.now(timezone.utc).date()
        )
        if isinstance(start_raw, str) and start_raw:
            start = datetime.strptime(start_raw, "%Y-%m-%d").date()
        elif interval == "1M":
            # Keep the same minimum sample gate for every interval. Include an
            # extra calendar month so a partial boundary month is not needed.
            start = (pd.Timestamp(end) - pd.DateOffset(months=MIN_HISTORY_DAYS + 1)).date()
        else:
            start = end - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
        if start >= end:
            raise ValueError(f"start_date {start} must be before end_date {end}")
        return start.isoformat(), end.isoformat()

    @staticmethod
    def _price_panel(
        raw: Mapping[str, Any], symbols: list[str]
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Shape the fetch envelope into a close panel and a reported-bar panel.

        Args:
            raw: Fetch envelope, symbol to bar records.
            symbols: Requested symbols, in order.

        Returns:
            ``(closes, observed)`` on one union-calendar index. ``closes`` is NaN
            where a symbol has no bar or a bar with an unusable close;
            ``observed`` is True only where the symbol reported a bar, so a
            calendar difference can be told apart from a bad price.

        Raises:
            ValueError: If no symbol returned any close.
        """
        series: dict[str, pd.Series] = {}
        for sym in symbols:
            records = raw.get(sym)
            if not records:
                continue
            times: list[Any] = []
            prices: list[float] = []
            for record in records:
                if not isinstance(record, Mapping):
                    continue
                when = next((record[k] for k in _DATE_KEYS if k in record), None)
                try:
                    price = float(record.get("close"))
                except (TypeError, ValueError):
                    # Keep this bar in the timeline: removing it would turn a
                    # multi-bar move across the gap into a one-bar return.
                    price = float("nan")
                times.append(when)
                prices.append(price)
            if not prices:
                continue
            # Mixed typed/untyped timestamps can't be sorted together; when any
            # bar lacks a date, trust loader order (chronological) instead.
            if any(when is None for when in times):
                series[sym] = pd.Series(prices, name=sym)
            else:
                series[sym] = pd.Series(prices, index=_bar_times(times), name=sym).sort_index()
        if not series:
            raise ValueError("no close prices returned for any requested symbol")
        closes = pd.DataFrame(series)
        observed = pd.DataFrame(
            {sym: pd.Series(1.0, index=values.index) for sym, values in series.items()}
        ).reindex(closes.index)
        provenance = raw.get("_provenance") if isinstance(raw, Mapping) else None
        zones = {
            (provenance or {}).get(sym, {}).get("timezone") for sym in series
        } if isinstance(provenance, Mapping) else {None}
        if getattr(closes.index, "tz", None) is not None and len(zones) == 1 and None not in zones:
            # One exchange clock: report its local labels, not UTC.
            zone = zones.pop()
            closes.index = closes.index.tz_convert(zone)
            observed.index = observed.index.tz_convert(zone)
        return closes, observed.notna()
