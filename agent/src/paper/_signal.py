"""One isolated invocation of the backtest SignalEngine protocol."""

import json
import os
import sys
from pathlib import Path

import pandas as pd

from src.config.accessor import get_env_value


def _main(fd):
    payload = json.loads(Path("inputs.json").read_text(encoding="utf-8"))
    if "strategy_runtime" in payload:
        from backtest.strategy_replay import CHILD_ENV, verify_runtime

        if sys.flags.ignore_environment or any(get_env_value(k, None) != v for k, v in CHILD_ENV.items()):
            raise ValueError("strategy_runtime_mismatch: restore the strategy process environment")
        verify_runtime({"_strategy_runtime": payload["strategy_runtime"]},
                       Path("signal_engine.py").read_text(encoding="utf-8"))
    from signal_engine import SignalEngine

    from src.paper.matching.strategy_api import StrategyExecutor
    from src.paper.matching.schema import AccountState, Position

    rows, state = payload["bars"], payload.get("state")
    frames = {}
    for code in payload.get("symbols", rows):
        bars = rows[code]
        frame = pd.DataFrame(
            bars, columns=["date", "open", "high", "low", "close", "volume", *payload.get("fields", [])]
        )
        if payload.get("fields"):
            frame[payload["fields"]] = frame[payload["fields"]].astype(float)
        frame["date"] = pd.to_datetime(frame["date"])
        frames[code] = frame.set_index("date")
    if payload.get("align_universe"):
        # Missing inactive observations stay NaN. The strategy rejects any
        # such gap on an eligible day before cross-sectional ranking.
        dates = pd.DatetimeIndex(sorted(set().union(*(frame.index for frame in frames.values()))))
        if dates.empty:
            raise ValueError("missing_strategy_history")
        frames = {code: frame.astype(float).reindex(dates) for code, frame in frames.items()}
    account = None
    if state is not None:
        account = AccountState(state["cash"], tuple(Position(**p) for p in state["positions"]))
    from contextlib import nullcontext
    from backtest.strategy_replay import strategy_inputs

    with strategy_inputs() if payload.get("custom") else nullcontext():
        executor = StrategyExecutor(SignalEngine, orders=state is not None, parameters=payload["parameters"])
        values = executor.execute(payload["day"], frames, account=account)
    with os.fdopen(fd, "wb") as output:
        output.write(json.dumps(values, allow_nan=False).encode())


if __name__ == "__main__":
    _main(sandbox_stdout_fd)  # noqa: F821 - supplied by the trusted bootstrap
