"""Fixed strategy parameters for a Desk backtest over sealed market data."""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

TOOL_NAME = "backtest_declarative"


class Strategy(BaseModel):
    """Select a built-in long-only strategy and its strictly typed parameters."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["buy_and_hold", "sma_cross"]
    fast_window: Annotated[int, Field(ge=1)] | None = None
    slow_window: Annotated[int, Field(ge=2)] | None = None

    @model_validator(mode="after")
    def check_windows(self) -> Strategy:
        """Require ordered SMA windows exclusively for the crossover strategy.

        Returns:
            The validated strategy.

        Raises:
            ValueError: If the selected strategy has incompatible windows.
        """
        if self.kind == "sma_cross":
            if self.fast_window is None or self.slow_window is None or self.fast_window >= self.slow_window:
                raise ValueError("sma_cross requires fast_window < slow_window")
        elif self.model_fields_set & {"fast_window", "slow_window"}:
            raise ValueError("buy_and_hold takes no window parameters")
        return self


class BacktestRequest(BaseModel):
    """Describe the requested market window, capital and strategy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    # Also used in engine artifact filenames. These are symbols, not paths.
    codes: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9^][A-Za-z0-9._=^-]{0,63}$")]] = Field(min_length=1)
    start_date: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    end_date: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    interval: Literal["1m", "5m", "15m", "30m", "1H", "4H", "1D", "1W", "1M"] = "1D"
    initial_cash: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    strategy: Strategy

    @model_validator(mode="after")
    def check_window(self) -> BacktestRequest:
        """Validate the calendar window and reject duplicate symbols.

        Returns:
            The validated request.

        Raises:
            ValueError: If dates or symbols are invalid.
        """
        if date.fromisoformat(self.start_date) > date.fromisoformat(self.end_date):
            raise ValueError("start_date must be on or before end_date")
        if len(set(self.codes)) != len(self.codes):
            raise ValueError("codes must be distinct")
        return self

    @classmethod
    def parse(cls, arguments: object) -> BacktestRequest:
        """Validate tool arguments without echoing rejected values.

        Args:
            arguments: Structured invocation payload.

        Returns:
            A validated request.

        Raises:
            ValueError: If the payload violates the request schema.
        """
        try:
            return cls.model_validate(arguments)
        except ValidationError as exc:
            reasons = "; ".join(sorted({error["msg"] for error in exc.errors()}))
            raise ValueError(f"Invalid declarative backtest parameters: {reasons}") from None


class _Signal:
    def __init__(self, strategy: Strategy) -> None:
        self.strategy = strategy

    def generate(self, data_map):
        import pandas as pd

        if self.strategy.kind == "buy_and_hold":
            return {code: pd.Series(1.0, index=frame.index) for code, frame in data_map.items()}

        from src.factors.base import ts_mean

        signals = {}
        for code, frame in data_map.items():
            close = frame[["close"]]
            fast = ts_mean(close, self.strategy.fast_window)
            slow = ts_mean(close, self.strategy.slow_window)
            signals[code] = fast["close"].gt(slow["close"]).astype(float)
        return signals


def _run_frozen(input_dir, run_dir):
    from src.tools.path_utils import FileRoots

    from backtest.runner import BacktestConfigSchema, _run_with_signal

    request = BacktestRequest.parse(json.loads((input_dir / "request.json").read_bytes()))
    config = request.model_dump(exclude_none=True, exclude={"strategy"})
    config.update(
        source="auto",
        engine="daily",
        signal_parameters=request.strategy.model_dump(exclude_none=True),
        frozen_data_manifest=str(input_dir / "manifest.json"),
    )
    BacktestConfigSchema(**config)
    (run_dir / "config.json").write_text(json.dumps(config, allow_nan=False), encoding="utf-8")
    roots = FileRoots(
        reads="", writes="", runs=str(input_dir), runtime_root=run_dir, swarm_runs_root=run_dir,
        home=run_dir, cwd=run_dir, confined_writes=run_dir,
    )
    metrics = _run_with_signal(config, run_dir, roots, lambda: _Signal(request.strategy))
    (run_dir / "metric_keys.json").write_text(json.dumps(sorted(metrics)), encoding="utf-8")
