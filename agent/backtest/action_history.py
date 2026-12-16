"""Cash equity timelines. Signals see ex-date history, fills always use native bars."""

from datetime import date, timedelta

import pandas as pd

from src.paper.binding import _history
from src.paper.fees import decimal
from src.paper.ledger import Ledger
from src.paper.prices import Bar

_FIELDS = ["open", "high", "low", "close", "volume"]


def native_bars(frames):
    """Convert native OHLCV panels into dated Paper bars.

    Args:
        frames: Symbol to raw DataFrame.

    Returns:
        The historical input for the Paper ledger.
    """
    return {
        symbol: {
            d.date(): Bar(d.date(), *map(decimal, values), "historical")
            for d, *values in frame[_FIELDS].itertuples(name=None)
        }
        for symbol, frame in frames.items()
    }


def load_actions(db, config):
    """Seed only an isolated historical ledger.

    Args:
        db: In-memory Paper connection.
        config: Validated native-bar strategy configuration.
    """
    db.executemany(
        "INSERT INTO corporate_events VALUES(?,?,?,?,?,?)",
        [
            (a["symbol"], a["day"], str(a["ratio"]), str(a["cash"]), "frozen", a["day"])
            for a in config.get("corporate_actions", [])
            if not a["delist"]
        ],
    )


def generate_history(engine, frames, config):
    """Stitch causal scores across ex-dates and build separate total-return prices.

    Args:
        engine: Pinned builtin Alpha adapter.
        frames: Original raw execution history.
        config: Dated terms and strategy settings.

    Returns:
        Signal map and synthetic prices exclusively for benchmark and IC labels.

    Raises:
        ValueError: Inconsistent or missing action history.
    """
    from src.quantlib.combination import _mean_rank_correlation

    data = native_bars(frames)
    calendar = sorted(set().union(*(bars.keys() for bars in data.values())))
    last = calendar[-1] + timedelta(days=1)
    boundaries = {calendar[0], last}
    analysis = {symbol: frame.copy() for symbol, frame in frames.items()}
    for a in sorted(config["corporate_actions"], key=lambda row: row["day"]):
        day = date.fromisoformat(a["day"])
        if not calendar[0] <= day < last:
            continue
        symbol = a["symbol"]
        if day not in calendar:
            raise ValueError(f"Missing session on action date {day}")
        frame = analysis[symbol]
        if a["delist"]:
            # A terminal distribution is a valuation, never a tradable quote.
            frame = frame.loc[frame.index < pd.Timestamp(day)].copy()
            frame.loc[pd.Timestamp(day), _FIELDS] = [float(a["cash"])] * 4 + [0]
            analysis[symbol] = frame
            continue
        if day not in data[symbol]:
            raise ValueError(f"Missing ex-date bar for {symbol} on {day}")
        boundaries.add(day)
        close = data[symbol][day].close
        multiplier = decimal(a["ratio"]) + decimal(a["cash"]) / close
        frame.loc[a["day"] :, _FIELDS[:4]] *= float(multiplier)
    slices = []
    with Ledger.open(":memory:") as ledger:
        load_actions(ledger.connection, config)
        start = calendar[0]
        for stop in sorted(boundaries)[1:]:
            history = _history(ledger.connection, data, frames, stop)
            adjusted = {}
            for symbol, bars in history.items():
                prefix = frames[symbol].loc[frames[symbol].index < pd.Timestamp(stop)].copy()
                for key in _FIELDS:
                    prefix[key] = [float(getattr(bars[t.date()], key)) for t in prefix.index]
                adjusted[symbol] = prefix
            def segment(frame):
                return frame.loc[pd.Timestamp(start) :].copy()

            if "alpha_portfolio" not in config:
                from backtest.signal_timing import causal_daily_signals

                scores = causal_daily_signals(engine, adjusted)
                slices.append(segment(pd.DataFrame(scores)))
                start = stop
                continue
            # Early ex-dates can precede the first eligible factor observation.
            targets = engine.generate(adjusted, allow_empty=True)
            slices.append(
                (
                    segment(pd.DataFrame(targets)),
                    segment(engine.scores),
                    segment(engine.weights),
                    {k: segment(v) for k, v in engine.raw.items()},
                )
            )
            start = stop
    if "alpha_portfolio" not in config:
        return dict(pd.concat(slices).items()), analysis
    targets, engine.scores, engine.weights = [pd.concat([s[i] for s in slices]) for i in range(3)]
    engine.raw = {k: pd.concat([s[3][k] for s in slices]) for k in engine.raw}
    if len(engine.raw) > 1:
        engine.correlation = _mean_rank_correlation(engine.raw, min(5, len(frames)))
    if not targets.any().any():
        raise ValueError("No eligible scores. Supply more history or check cross-sectional variation.")
    return dict(targets.items()), analysis


def validate_sessions(config, frames):
    """Check the requested window against the same native sessions as Paper.

    Args:
        config: Daily backtest configuration, including the warmup window.
        frames: Native price frames. Membership eligibility is checked by the factor panel.

    Raises:
        ValueError: An exchange session is absent, even across the whole universe.
    """
    from src.paper.calendar import require_sessions
    from backtest.engines._market_hooks import _detect_market

    start, end = (date.fromisoformat(str(config[k])[:10]) for k in ("start_date", "end_date"))
    venues = {"us_equity": "us", "hk_equity": "hk", "a_share": "cn_a"}
    observed = {}
    for symbol, frame in frames.items():
        market = venues.get(_detect_market(symbol.removeprefix("local:")))
        if market:
            observed.setdefault(market, set()).update(frame.index.date)
    for market, days in observed.items():
        require_sessions(market, start, end, days)
