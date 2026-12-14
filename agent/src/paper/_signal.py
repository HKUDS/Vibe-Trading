"""One isolated invocation of the backtest SignalEngine protocol."""

import json
import os
from pathlib import Path

import pandas as pd


def _main(fd):
    from signal_engine import SignalEngine

    from src.paper.matching.strategy_api import StrategyExecutor
    from src.paper.matching.schema import AccountState, Position

    payload = json.loads(Path("inputs.json").read_text(encoding="utf-8"))
    rows, state = payload["bars"], payload.get("state")
    frames = {}
    for code, bars in rows.items():
        frame = pd.DataFrame(bars, columns=["date", "open", "high", "low", "close", "volume"])
        frame["date"] = pd.to_datetime(frame["date"])
        frames[code] = frame.set_index("date")
    account = None
    if state is not None:
        account = AccountState(state["cash"], tuple(Position(**p) for p in state["positions"]))
    executor = StrategyExecutor(SignalEngine, orders=state is not None, parameters=payload["parameters"])
    values = executor.execute(payload["day"], frames, account=account)
    with os.fdopen(fd, "wb") as output:
        output.write(json.dumps(values, allow_nan=False).encode())


if __name__ == "__main__":
    _main(sandbox_stdout_fd)  # noqa: F821 - supplied by the trusted bootstrap
