"""Reproduce a learned rule in the canonical backtest and explicit transfer variants."""

from copy import deepcopy
import json
import math
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd

from backtest.runner import _AutoLoader, _create_market_engine
from src.config.paths import get_runs_dir
from src.paper.ledger import encode
from src.paper.prices import normalize
from src.quantlib.personal import generate

from .study import RULES
from .validation import strategy_for


class _Signal:
    def __init__(self, model):
        self.model = model

    def generate(self, data_map):
        return generate(data_map, self.model)


def _metrics(config, frames, destination):
    codes = config["codes"]
    engine = _create_market_engine(config["source"], config, codes)
    signal = _Signal(config["signal_parameters"]["model"])
    result = engine.run_backtest(config, _AutoLoader(frames), signal, destination, emit_metrics=False)
    metrics = {
        key: float(result[key])
        for key in ("total_return", "max_drawdown", "sharpe", "rebalance_realized_turnover")
        if key in result and result[key] is not None and math.isfinite(float(result[key]))
    }
    with (destination / "artifacts/fills.jsonl").open(encoding="utf-8") as stream:
        fills = [json.loads(line) for line in stream if line.strip()]
    metrics.update(
        total_trades=len(fills),
        fees=sum(f["fee"] for f in fills),
        gross_turnover=sum(abs(f["notional"]) for f in fills) / config["initial_cash"],
    )
    return metrics


def experiment(
    model, frames, start, end, amount, *, target=None, robustness=False, hk_lot_sizes=None
) -> dict:
    """Evaluate a historical window without modifying the source strategy.

    Args:
        model: Model fitted before the first requested test session.
        frames: Point-in-time OHLCV histories including warmup.
        start: First evaluation date.
        end: Last evaluation date.
        amount: Starting cash in target currency.
        target: Explicit target symbol universe for a derived strategy.
        hk_lot_sizes: Explicit board lots for each mapped Hong Kong instrument.
        robustness: Also evaluate holding-period perturbations and time slices.

    Returns:
        Backtest run ID, source fingerprints, assumptions and actual metrics.

    Raises:
        ValueError: Missing history, ambiguous universe or incompatible dates.
    """
    if start <= model["train_end"] or start >= end:
        raise ValueError("out_of_sample_dates_required")
    parent = sha256(encode(model).encode()).hexdigest()
    model = deepcopy(model)
    if target is not None:
        if not target:
            raise ValueError("target_pool_required")
        mapped = [normalize(symbol) for symbol in target]
        if len({m for _, m in mapped}) != 1 or len(set(mapped)) != len(mapped):
            raise ValueError("distinct_single_market_target_required")
        model.pop("hk_lot_sizes", None)
        if mapped[0][1] == "hk":
            from .store import board_lots

            model["hk_lot_sizes"] = board_lots([s for s, _ in mapped], hk_lot_sizes)
        model["benchmark"] = RULES["benchmark"][mapped[0][1]]
        model["universe"] = {symbol: start for symbol, _ in mapped}
    market = normalize(model["benchmark"])[1]
    codes = set(model["universe"]) | {model["benchmark"]}
    if not codes.issubset(frames):
        raise ValueError("missing_target_inputs")
    data = {s: frames[s].loc[:end].copy() for s in sorted(codes)}
    dates = data[model["benchmark"]].index
    i = int(dates.searchsorted(pd.Timestamp(start)))
    if len(dates) - i < 2 or any(len(frame[frame.index < start]) < 260 for frame in data.values()):
        raise ValueError("insufficient_target_history")
    model["signal_start"] = dates[i - 1].date().isoformat()
    if target is not None:
        model["universe"] = {symbol: model["signal_start"] for symbol in model["universe"]}
    strategy = strategy_for(model, dates[0].date().isoformat(), end, amount)
    config = strategy.config
    config.update(
        evaluation_start_date=start, source={"cn_a": "tencent", "hk": "tencent", "us": "yfinance"}[market]
    )
    run_id = "personal-" + uuid4().hex
    destination = get_runs_dir() / run_id
    (destination / "code").mkdir(parents=True)
    (destination / "code/signal_engine.py").write_text(strategy.source, encoding="utf-8")
    (destination / "config.json").write_text(encode(config), encoding="utf-8")
    results = _metrics(deepcopy(config), data, destination)
    report = {
        "run_id": run_id,
        "parent": parent,
        "benchmark": model["benchmark"],
        "derived": target is not None,
        "market": market,
        "hk_lot_sizes": model.get("hk_lot_sizes"),
        "start": start,
        "end": end,
        "sessions": len(dates) - i,
        "metrics": results,
        "configuration": sha256(encode(config).encode()).hexdigest(),
        "variants": [],
    }
    if robustness:
        for hold in sorted({max(1, model["hold"] - 1), model["hold"] + 1} - {model["hold"]}):
            variant = deepcopy(config)
            variant["signal_parameters"]["model"]["hold"] = hold
            with TemporaryDirectory() as tmp:
                report["variants"].append({"hold": hold, "metrics": _metrics(variant, data, Path(tmp))})
        equity = pd.read_csv(destination / "artifacts/equity.csv", index_col=0)
        report["periods"] = _periods(equity, data[model["benchmark"]], amount)
    (destination / "artifacts/personal_validation.json").write_text(encode(report), encoding="utf-8")
    return report


def _periods(equity, reference, amount):
    equity.index = pd.to_datetime(equity.index)
    results = []
    before = amount
    prices = reference.reindex(equity.index)
    base = float(prices["open"].iloc[0])
    if (
        not math.isfinite(base)
        or base <= 0
        or not prices["close"].map(lambda x: math.isfinite(x) and x > 0).all()
    ):
        raise ValueError("missing_benchmark_prices")
    for period, frame in equity.groupby(equity.index.to_period("Q")):
        values = frame["equity"]
        last = float(prices.at[frame.index[-1], "close"])
        change = last / base - 1
        base = last
        results.append(
            {
                "quarter": str(period),
                "bars": len(frame),
                "market_return": change,
                "return": float(values.iloc[-1] / before - 1) if before else None,
            }
        )
        before = values.iloc[-1]
    return results
