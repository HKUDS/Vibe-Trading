"""Capture the cn_a limit/ST/suspension values the engine actually applied.

The legacy engine resolves each symbol-day band through ``get_limit_status``
but only exposes provenance tokens on its outcome. To fingerprint the applied
values without those tokens, the composition seam wraps the injected cn_a
client in :class:`RecordingCnALimitsClient`, which delegates every lookup and
caches the exact frames the engine consumed. :func:`applied_limit_snapshot`
then re-resolves those cached frames through the same ``get_limit_status``
primitive (with the engine's own previous close), yielding the resolved
up/down band, ST and suspension flags as fixed-point values for the execution
fingerprint. The default ``None`` client records nothing and adds no rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd

from .. import engine
from ..limits_cn_a import CnALimitsClient, get_limit_status
from .data import PreparedPortfolioData
from .numeric import MONEY_SPEC, canonical_decimal


class RecordingCnALimitsClient:
    """Delegate every cn_a lookup and cache the frames the engine consumed."""

    def __init__(self, delegate: CnALimitsClient) -> None:
        self.delegate = delegate
        self._frames: dict[tuple[str, str, str], pd.DataFrame] = {}

    def _serve(
        self, table: str, trade_date: str, ts_code: str, method: str
    ) -> pd.DataFrame:
        key = (table, trade_date, ts_code)
        if key not in self._frames:
            self._frames[key] = getattr(self.delegate, method)(trade_date, ts_code)
        return self._frames[key]

    def get_stk_limit(self, trade_date: str, ts_code: str) -> pd.DataFrame:
        return self._serve("stk_limit", trade_date, ts_code, "get_stk_limit")

    def get_stk_st_daily(self, trade_date: str, ts_code: str) -> pd.DataFrame:
        return self._serve("stk_st_daily", trade_date, ts_code, "get_stk_st_daily")

    def get_stk_suspend(self, trade_date: str, ts_code: str) -> pd.DataFrame:
        return self._serve("stk_suspend", trade_date, ts_code, "get_stk_suspend")

    def get_stk_limit_list(self, trade_date: str, ts_code: str) -> pd.DataFrame:
        return self._serve("stk_limit_list_d", trade_date, ts_code, "get_stk_limit_list")

    def symbol_days(self) -> tuple[tuple[str, str], ...]:
        return sorted({(ts_code, day) for _, day, ts_code in self._frames})


def _limit_price(value: float | None, path: str) -> str | None:
    if value is None:
        return None
    return canonical_decimal(Decimal(str(value)), MONEY_SPEC, path)


def applied_limit_snapshot(
    recorder: RecordingCnALimitsClient | None,
    prepared: PreparedPortfolioData,
    trade_date: date,
) -> tuple[Mapping[str, Any], ...]:
    """Resolved limit/ST/suspension values per cn_a symbol-day, no provenance."""
    if recorder is None:
        return ()
    day = trade_date.isoformat()
    cn_entries = tuple(
        entry for entry in prepared.preflight if entry.market == "cn_a"
    )
    rows: list[Mapping[str, Any]] = []
    for symbol, recorded_day in recorder.symbol_days():
        if recorded_day != day:
            continue
        prev_close: float | None = None
        for entry in cn_entries:
            sym_data = entry.market_data.data.get(symbol)
            if sym_data is not None:
                prev_close = engine._prev_close(sym_data, day)
                break
        status = get_limit_status(recorder, symbol, day, prev_close)
        rows.append(
            {
                "symbol": symbol,
                "trade_date": day,
                "up_limit": _limit_price(status.up_limit, f"applied_limits.{symbol}.up_limit"),
                "down_limit": _limit_price(status.down_limit, f"applied_limits.{symbol}.down_limit"),
                "is_st": status.is_st,
                "is_suspended": status.is_suspended,
                "limit_list_flag": status.limit_list_flag,
            }
        )
    return tuple(sorted(rows, key=lambda row: row["symbol"]))
