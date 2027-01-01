"""SignalEngine contract shared by the two isolated paper transports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

import pandas as pd

from . import schema, wire
from .schema import AccountState

_OHLCV_COLUMNS = ("open", "high", "low", "close", "volume")


class StrategyContractError(ValueError):
    """The loaded module does not expose the paper-trade strategy contract."""


class StrategyOrderError(ValueError):
    """generate_signals returned a malformed order list."""


@dataclass(frozen=True, eq=False)
class StrategyContext:
    """Read-only current ledger and prior completed bars for close execution.

    History is copied and excludes the execution day. The child receives no
    current or future bars, including through the private frame mapping.
    """

    account_state: AccountState
    trade_date: str
    symbols: tuple[str, ...]
    _frames: Mapping[str, pd.DataFrame] = field(repr=False)

    def history(self, symbol: str) -> pd.DataFrame:
        frame = self._frames.get(symbol)
        if frame is None or frame.empty:
            return _empty_history()
        return frame.loc[frame.index < pd.Timestamp(self.trade_date)].copy()

    def sma(self, close: pd.Series, period: int) -> float | None:
        from src.tools.technical_indicator_tool import _compute_sma
        return _compute_sma(close, period)

    def ema(self, close: pd.Series, period: int) -> float | None:
        from src.tools.technical_indicator_tool import _compute_ema
        return _compute_ema(close, period)

    def rsi(self, close: pd.Series, period: int | None = None) -> float | None:
        from src.tools.technical_indicator_tool import _compute_rsi
        return _compute_rsi(close) if period is None else _compute_rsi(close, period)

    def macd(self, close: pd.Series) -> dict[str, float | None] | None:
        from src.tools.technical_indicator_tool import _compute_macd
        return _compute_macd(close)

    def bollinger(self, close: pd.Series) -> dict[str, float | None] | None:
        from src.tools.technical_indicator_tool import _compute_bollinger
        return _compute_bollinger(close)


def _empty_history() -> pd.DataFrame:
    # Fresh frame per call (never a shared mutable constant), canonical shape
    # mirroring data._empty_frame.
    columns = {column: pd.Series(dtype="float64") for column in _OHLCV_COLUMNS}
    return pd.DataFrame(columns, index=pd.DatetimeIndex([], name="trade_date"))


def _convert_order(item: Any, day: str, index: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise StrategyOrderError(
            f"orders[{index}] on {day} must be an object, got {type(item).__name__}")
    try:
        # Same boundary parser as the tool input (schema.parse_request) — one
        # order-shape enforcement, not a second weaker one.
        order = schema._parse_order(item, f"strategy orders[{index}] ({day})", strategy=True)
    except schema.PaperTradeSchemaError as exc:
        raise StrategyOrderError(str(exc)) from exc
    reason = item.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise StrategyOrderError(
            f"orders[{index}].reason on {day} must be a string or null, "
            f"got {type(reason).__name__}")
    # Truncate in the child (bounded pipe payloads) AND at the engine's fill
    # boundary (single Fill.reason enforcement); strategy_fill_reason is
    # idempotent, so the double pass is safe.
    return {"symbol": order.symbol, "side": order.side, "qty": order.qty,
            "limit": order.limit, "reason": wire.strategy_fill_reason(reason)}


def parse_orders(raw, day):
    """Validate an order batch both in the child and at the transport boundary.

    Args:
        raw: Order collection returned by a strategy.
        day: Execution date.

    Returns:
        Orders in the paper wire format.

    Raises:
        StrategyOrderError: The result or one of its orders is malformed.
    """
    if not isinstance(raw, (list, tuple)):
        raise StrategyOrderError(
            f"generate_signals must return a list of order objects on {day}, "
            f"got {type(raw).__name__}")
    return [_convert_order(item, day, index) for index, item in enumerate(raw)]


class StrategyExecutor:
    """One strategy instance for a decision with the current ledger and prior history."""

    def __init__(self, engine_cls, *, orders: bool, parameters=None):
        method = "generate_signals" if orders else "generate"
        if not isinstance(engine_cls, type) or not callable(getattr(engine_cls, method, None)):
            raise StrategyContractError(f"SignalEngine must define a callable {method}")
        self._orders = orders
        self._generate = getattr(engine_cls(**(parameters or {})), method)

    def execute(self, day, frames, *, account=None, symbols=None):
        """Evaluate already time-filtered inputs inside the isolated process.

        Args:
            day: Market-local date, excluded from the supplied bars.
            frames: Prior history by strategy symbol.
            account: Pre-trade ledger for order strategies.
            symbols: Requested universe, including symbols without bars.

        Returns:
            Validated orders or the latest signal for each input symbol.

        Raises:
            ValueError: Inputs include future data or outputs violate the contract.
        """
        if any((frame.index >= pd.Timestamp(day)).any() for frame in frames.values()):
            raise ValueError("Strategy history must precede the execution day")
        if self._orders:
            if account is None:
                raise StrategyContractError("An order strategy requires account state")
            ctx = StrategyContext(account, day, tuple(frames) if symbols is None else tuple(symbols), frames)
            return parse_orders(self._generate(ctx, day), day)
        dates = {code: frame.index[-1] for code, frame in frames.items()}
        signals = self._generate(frames)
        if not isinstance(signals, dict) or set(signals) != set(dates):
            raise ValueError("SignalEngine must return a series for each symbol")
        values = {}
        for code, last in dates.items():
            series = signals[code]
            if not isinstance(series, pd.Series) or not series.index.is_unique or last not in series.index:
                raise ValueError("Missing or duplicate signal date")
            value = series.loc[last]
            values[code] = 0.0 if pd.isna(value) else float(value)
        return values
