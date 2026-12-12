"""Immutable strategy inputs shared by ordinary and comparison accounts."""

import ast
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import pandas as pd

from src.config.paths import get_runs_dir, get_swarm_runs_dir

from .ledger import encode
from .prices import normalize
from .sandbox import run_strategy


@dataclass(frozen=True)
class Strategy:
    """A canonical source/config pair, independent of the original run directory."""

    source: str
    config_json: str

    @property
    def digest(self) -> str:
        """Identify both the program and the parameters used to run it."""
        return sha256(encode([self.source, self.config_json]).encode()).hexdigest()

    @property
    def config(self) -> dict:
        """Return an independent copy of the frozen configuration."""
        return json.loads(self.config_json)

    @property
    def symbols(self) -> dict[str, str]:
        """Map signal engine identifiers to execution symbols."""
        return {code: normalize(code.removeprefix("local:"))[0] for code in self.config["codes"]}


    @property
    def differences(self) -> dict:
        """Explain execution differences before the account is created."""
        cfg = self.config
        market = normalize(next(iter(self.symbols.values())))[1]
        return {
            "source": cfg.get("source", "tushare"),
            "paper_source": "raw",
            "paper_slippage": 0,
            "backtest_slippage": cfg.get("slippage" if market == "cn_a" else f"slippage_{market}",
                                         0.0005 if market == "us" else 0.001),
            "whole_shares": market == "us",
            "long_only": True,
            "market": market,
        }


def _validate_source(source):
    from backtest.runner import _validate_signal_engine_source
    from backtest.signal_timing import validate_signal_timing

    with TemporaryDirectory() as directory:
        path = Path(directory) / "signal_engine.py"
        path.write_text(source, encoding="utf-8")
        _validate_signal_engine_source(path)
        validate_signal_timing(path)
    tree = ast.parse(source)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SignalEngine"]
    if len(classes) != 1 or not any(isinstance(n, ast.FunctionDef) and n.name == "generate"
                                    for n in classes[0].body):
        raise ValueError("Expected SignalEngine.generate(data_map)")
    allowed = ("src.quantlib", "src.factors.base", "src.factors.registry",
               "src.factors.zoo", "src.factors.factor_analysis_core")
    numeric = {"numpy", "pandas", "scipy", "math", "statistics", "decimal", "datetime",
               "collections", "functools", "typing", "itertools", "dataclasses", "operator",
               "warnings", "re", "copy", "__future__", "numbers", "enum", "bisect"}
    forbidden = {"sys", "importlib", "builtins", "modules", "environ", "getenv",
                 "__import__", "__dict__", "os", "subprocess", "socket"}
    imported = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for name in node.names:
            if isinstance(node, ast.ImportFrom):
                if node.level or name.name in forbidden or name.name == "*":
                    raise ValueError("unsupported_strategy_import")
                module = node.module or ""
            else:
                module = name.name
            if (module.split(".")[0] not in numeric
                    and not any(module == m or module.startswith(m + ".") for m in allowed)):
                raise ValueError(f"unsupported_strategy_import: {module}")
            imported.add(name.asname or name.name.split(".")[0])
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in forbidden:
            root = node.value
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in imported:
                raise ValueError("unsupported_strategy_attribute")


def load_run(run_dir: str | Path) -> Strategy:
    """Freeze a daily, single-market backtest without importing user code.

    Args:
        run_dir: Existing backtest under the configured run or swarm run root.

    Returns:
        An immutable strategy with canonical JSON configuration.

    Raises:
        ValueError: The files escape the run or require unsupported semantics.
    """
    from backtest.runner import BacktestConfigSchema

    candidate = Path(run_dir).expanduser()
    root = (candidate if candidate.is_absolute() else get_runs_dir() / candidate).resolve()
    if not any(base.resolve() in root.parents for base in (get_runs_dir(), get_swarm_runs_dir())):
        raise ValueError("outside_run_roots")

    def read(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"invalid_strategy_file: {name}")
        return path.read_text(encoding="utf-8")

    config = json.loads(read("config.json"))
    schema = BacktestConfigSchema.model_validate(config)
    if schema.engine != "daily" or schema.interval != "1D":
        raise ValueError("daily_strategy_required")
    for key in ("rebalance_mask", "intentional_signal_delay_bars", "fundamental_fields",
                "event_feeds", "optimizer", "extra_slippage_bps", "extra_fields",
                "selected_factors", "factors", "alpha_metas"):
        if config.get(key):
            raise ValueError(f"unsupported_strategy_option: {key}")
    if schema.execution_cost_multiplier != 1 or not 0 < float(config.get("leverage", 1)) <= 1:
        raise ValueError("unsupported_strategy_cost_or_leverage")
    codes = [normalize(c.removeprefix("local:")) for c in schema.codes]
    if len(set(codes)) != len(codes) or len({market for _, market in codes}) != 1:
        raise ValueError("single_market_distinct_symbols_required")
    source = read("code/signal_engine.py")
    _validate_source(source)
    return Strategy(source, encode(config))


def compute_weights(strategy: Strategy, bars: dict, day: date, timeout: float) -> tuple[dict, str]:
    """Compute a target from previous sessions, keeping strategy code in a child.

    Args:
        strategy: Frozen run.
        bars: Execution symbol to dated daily bars.
        day: Market-local execution date, excluded from the input.
        timeout: Subprocess timeout in seconds.

    Returns:
        Normalized long-only weights by execution symbol and isolation status.

    Raises:
        ValueError: Missing history, malformed protocol or invalid weights.
    """
    from backtest.engines.base import normalize_weights

    inputs = {}
    for name, symbol in strategy.symbols.items():
        rows = [[when.isoformat(), *[float(getattr(bar, k)) for k in ("open", "high", "low", "close", "volume")]]
                for when, bar in sorted(bars[symbol].items()) if when < day]
        if not rows:
            raise ValueError(f"missing_strategy_history: {symbol}")
        inputs[name] = rows
    with TemporaryDirectory(prefix="paper-signal-") as directory:
        path = Path(directory)
        (path / "signal_engine.py").write_text(strategy.source, encoding="utf-8")
        (path / "inputs.json").write_text(encode([strategy.config.get("signal_parameters", {}), inputs]),
                                          encoding="utf-8")
        raw, level = run_strategy(path, sys.executable, Path(__file__).with_name("_signal.py"), timeout)
    values = json.loads(raw)
    if not isinstance(values, dict) or set(values) != set(inputs) or any(
        type(v) not in (float, int) or not math.isfinite(v) for v in values.values()
    ):
        raise ValueError("invalid_strategy_weights")
    frame = pd.DataFrame([values]).clip(-1, 1)
    weights = normalize_weights(frame).clip(lower=0).iloc[0]
    return {symbol: float(weights[name]) for name, symbol in strategy.symbols.items()}, level
