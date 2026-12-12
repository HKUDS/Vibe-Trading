"""One isolated invocation of the backtest SignalEngine protocol."""

import json
import os
from pathlib import Path

import pandas as pd


def _main(fd):
    from signal_engine import SignalEngine

    parameters, rows = json.loads(Path("inputs.json").read_text(encoding="utf-8"))
    frames = {}
    for code, bars in rows.items():
        frame = pd.DataFrame(bars, columns=["date", "open", "high", "low", "close", "volume"])
        frame["date"] = pd.to_datetime(frame["date"])
        frames[code] = frame.set_index("date")
    dates = {code: frame.index[-1] for code, frame in frames.items()}
    signals = SignalEngine(**parameters).generate(frames)
    if not isinstance(signals, dict) or set(signals) != set(dates):
        raise ValueError("SignalEngine must return a series for each symbol")
    values = {}
    for code, day in dates.items():
        series = signals[code]
        if not isinstance(series, pd.Series) or not series.index.is_unique or day not in series.index:
            raise ValueError("Missing or duplicate signal date")
        value = series.loc[day]
        values[code] = 0.0 if pd.isna(value) else float(value)
    with os.fdopen(fd, "wb") as output:
        output.write(json.dumps(values, allow_nan=False).encode())


if __name__ == "__main__":
    _main(sandbox_stdout_fd)  # noqa: F821 - supplied by the trusted bootstrap
