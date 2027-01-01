"""Check for a second execution delay on generated strategy outputs.

Indicator lookbacks are consumed by comparisons/rolling calculations; a shift
forwarded directly to the returned target series needs an explicit declaration
of intentional delay. This is a bounded source check, not a proof of arbitrary
Python strategy semantics.
"""

from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class ReplayStrategy:
    """Keep the inspected prototype separate from decisions in fresh modules."""

    prototype: object
    create: Callable[[], object]
    require_all_symbols: bool = False
    research_fields: tuple[str, ...] = ()


def decision_engine(engine):
    """Start a decision with an independent strategy state.

    Args:
        engine: Runner strategy factory or standalone engine instance.

    Returns:
        A new module and instance for user code, or a copy for direct callers.
    """
    return engine.create() if isinstance(engine, ReplayStrategy) else deepcopy(engine)


def verified_signals(engine, history, *, options=False):
    """Check repeated decisions on independent snapshots before consuming them.

    Args:
        engine: Runner factory or direct engine instance.
        history: Already truncated frames.
        options: Materialize an iterable of contract instructions.

    Returns:
        The first decision after checking user Python for replay drift.

    Raises:
        ValueError: Repeated strategy decisions disagree.
    """
    if not isinstance(engine, ReplayStrategy):
        return decision_engine(engine).generate(history)
    import pandas as pd
    from backtest.strategy_replay import strategy_inputs

    def evaluate():
        private = {}
        for code, frame in history.items():
            snapshot = frame.copy()
            snapshot.index = frame.index.copy(deep=True)
            snapshot.columns = frame.columns.copy(deep=True)
            # pandas copies an object array but shares its nested Python values.
            for i, dtype in enumerate(frame.dtypes):
                if dtype == object:
                    values = deepcopy(frame.iloc[:, i].tolist())
                    snapshot.isetitem(i, pd.Series(values, index=snapshot.index, dtype=object))
            snapshot.attrs.clear()
            if not options and isinstance(snapshot.index, pd.DatetimeIndex):
                snapshot.index.name = "date"
                snapshot.index.freq = None
                for key in ("open", "high", "low", "close", "volume"):
                    if key in snapshot:
                        snapshot[key] = snapshot[key].astype(float)
            private[code] = snapshot
        with strategy_inputs():
            result = decision_engine(engine).generate(private)
            return deepcopy(list(result) if options else result)

    first, second = evaluate(), evaluate()
    if options:
        same = first == second
    else:
        same = (isinstance(first, dict) and isinstance(second, dict) and first.keys() == second.keys()
                and all(isinstance(series, pd.Series) and series.equals(second[s]) for s, series in first.items()))
    if not same:
        raise ValueError("non_reproducible_strategy: repeated decisions differ")
    return first


_PRESERVE = frozenset({"astype", "fillna", "ffill", "bfill", "copy", "clip", "rename", "reindex"})


def _integer(node: ast.AST | None) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _integer(node.operand)
        return -value if value is not None else None
    return None


def output_delays(source: str) -> set[int]:
    """Find positive shifts forwarded to outputs of SignalEngine.generate.

    Args:
        source: Python strategy source, already subject to the runner sandbox.

    Returns:
        Positive bar delays seen on returned targets, excluding feature shifts
        consumed by comparisons or rolling indicators.
    """
    tree = ast.parse(source)
    methods = [m for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "SignalEngine"
               for m in c.body if isinstance(m, ast.FunctionDef) and m.name == "generate"]
    returned: set[int] = set()

    def value(node, env):
        if isinstance(node, ast.Name):
            return env.get(node.id, set())
        if isinstance(node, ast.Dict):
            return set().union(*(value(v, env) for v in node.values))
        if isinstance(node, ast.Attribute) and node.attr in {"iloc", "loc", "values"}:
            return value(node.value, env)
        if isinstance(node, ast.Subscript):
            previous = value(node.value, env)
            offset = node.slice
            delay = (_integer(offset.right) if isinstance(offset, ast.BinOp)
                     and isinstance(offset.op, ast.Sub) else None)
            if isinstance(offset, ast.Slice) and offset.lower is None:
                stop = _integer(offset.upper)
                delay = -stop if stop is not None and stop < 0 else None
            if delay is not None and delay > 0:
                return {d + delay for d in previous} if previous else {delay}
            return previous
        if isinstance(node, ast.UnaryOp):
            return value(node.operand, env)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Div)):
            if isinstance(node.right, ast.Constant):
                return value(node.left, env)
            if isinstance(node.left, ast.Constant):
                return value(node.right, env)
        if isinstance(node, ast.Call):
            method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if method == "shift":
                period = next((k.value for k in node.keywords if k.arg == "periods"),
                              node.args[0] if node.args else ast.Constant(1))
                delay = _integer(period)
                previous = value(node.func.value, env)
                if delay is not None and delay > 0:
                    return {d + delay for d in previous} if previous else {delay}
                return previous
            if method in _PRESERVE:
                return value(node.func.value, env)
            if method == "Series" or isinstance(node.func, ast.Name) and node.func.id == "Series":
                data = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "data"), None)
                return value(data, env)
        return set()

    def assign(target, delays, env):
        if isinstance(target, ast.Name):
            env[target.id] = set(delays)
        elif isinstance(target, ast.Subscript):
            root = target.value
            while isinstance(root, (ast.Attribute, ast.Subscript)):
                root = root.value
            if isinstance(root, ast.Name):
                env[root.id] = env.get(root.id, set()) | delays

    def walk(statements, env, guard=frozenset()):
        for node in statements:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    assign(target, value(node.value, env) | guard, env)
            elif isinstance(node, ast.AnnAssign):
                assign(node.target, value(node.value, env) | guard, env)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                if isinstance(call.func, ast.Attribute) and call.func.attr == "append" and call.args:
                    container = call.func.value
                    if isinstance(container, ast.Name):
                        env[container.id] = env.get(container.id, set()) | value(call.args[0], env) | guard
            elif isinstance(node, ast.Return):
                returned.update(value(node.value, env))
            elif isinstance(node, (ast.For, ast.While, ast.If, ast.With)):
                branches = [node.body]
                if hasattr(node, "orelse"):
                    branches.append(node.orelse)
                for branch in branches:
                    local = {k: set(v) for k, v in env.items()}
                    branch_guard = guard | value(node.test, env) if isinstance(node, ast.If) else guard
                    walk(branch, local, branch_guard)
                    for key, delays in local.items():
                        env[key] = env.get(key, set()) | delays

    for method in methods:
        walk(method.body, {})
    return returned


def validate_signal_timing(path: Path, intentional_delay: int = 0) -> None:
    """Reject undeclared output shifts before executing generated daily code.

    Args:
        path: Strategy source path.
        intentional_delay: Extra bars explicitly intended by the strategy.

    Raises:
        ValueError: A returned target has an unacknowledged extra delay.
    """
    try:
        delays = output_delays(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        raise ValueError(f"Invalid signal_engine.py syntax: {exc}") from exc
    if delays and delays != {intentional_delay}:
        raise ValueError(
            f"signal_timing_double_delay: returned targets contain shift(s) of {sorted(delays)} bar(s). "
            "The engine already executes close-of-bar targets at the next open. "
            "Remove the extra target shift and rerun. Keep indicator lookbacks. "
            "Only if the strategy explicitly intends an additional delay, set "
            "intentional_signal_delay_bars to that number in config.json; this does not remove the engine delay."
        )


def _trailing_loop(method, body, frames):
    """Run an audited loop of elementwise and trailing pandas operations once.

    No indexing into history, reducers over an entire Series, custom calls,
    branching, implicit globals or future shifts are admitted. Anything else
    stays on independent prefixes.
    """
    import numpy as np
    import pandas as pd

    match body:
        case [ast.FunctionDef(decorator_list=[], args=args, body=[
            ast.Assign(targets=[ast.Name(id=result)], value=ast.Dict(keys=[])),
            ast.For(target=ast.Tuple(elts=[ast.Name(id=symbol), ast.Name(id=frame)]),
                    iter=ast.Call(func=ast.Attribute(value=ast.Name(id=data), attr="items"),
                                  args=[], keywords=[]), body=steps, orelse=[]),
            ast.Return(value=ast.Name(id=returned)),
        ])]:
            if (result != returned or len(args.args) != 2 or args.args[1].arg != data
                    or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg
                    or len({result, symbol, frame, data, args.args[0].arg, "float"}) != 6):
                return None
        case _:
            return None
    match steps[-1]:
        case ast.Assign(targets=[ast.Subscript(value=ast.Name(id=dest), slice=ast.Name(id=key))], value=output):
            if dest != result or key != symbol:
                return None
        case _:
            return None
    variables = set()
    fields = set()

    def vector(node):
        match node:
            case ast.Name(id=name):
                return name in variables
            case (ast.Attribute(value=ast.Name(id=name), attr=col)
                  | ast.Subscript(value=ast.Name(id=name), slice=ast.Constant(value=col))):
                if name != frame or col not in ("open", "high", "low", "close", "volume"):
                    return False
                fields.add(col)
                return True
            case ast.BinOp(left=a, op=ast.Add() | ast.Sub() | ast.Mult() | ast.BitAnd() | ast.BitOr(), right=b):
                return vector(a) and (vector(b) or number(b))
            case ast.Compare(left=a, ops=[ast.Lt() | ast.Gt() | ast.LtE() | ast.GtE()], comparators=[b]):
                return vector(a) and (vector(b) or number(b))
            case ast.Call(func=ast.Attribute(value=x, attr="astype"), args=[ast.Name(id="float")], keywords=[]):
                return vector(x) and method.__globals__.get("float", float) is float and (
                    method.__func__.__builtins__.get("float") is float)
            case ast.Call(func=ast.Attribute(value=ast.Call(func=ast.Attribute(value=x, attr=op),
                                                           args=pos, keywords=kw), attr="mean"),
                          args=[], keywords=[]):
                if op == "rolling" and len(pos) == 1 and not kw:
                    return (_integer(pos[0]) or 0) > 0 and vector(x)
                if op == "ewm" and not pos and len(kw) == 2:
                    params = {k.arg: k.value for k in kw}
                    return (set(params) == {"span", "adjust"} and (_integer(params["span"]) or 0) > 0
                            and isinstance(params["adjust"], ast.Constant)
                            and type(params["adjust"].value) is bool and vector(x))
        return False

    def number(node):
        return isinstance(node, ast.Constant) and type(node.value) in (int, float)

    for step in steps[:-1]:
        match step:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                if name in {frame, result, symbol, data, "float", args.args[0].arg} or not vector(value):
                    return None
                variables.add(name)
            case _:
                return None
    if not vector(output):
        return None
    dates = next(iter(frames.values())).index
    for df in frames.values():
        if (type(df) is not pd.DataFrame or not df.index.equals(dates) or not df.columns.is_unique
                or any(c not in df or df[c].dtype not in (np.dtype("float64"), np.dtype("int64")) for c in fields)):
            return None
    signals = method(frames)
    values = {}
    for symbol, series in signals.items():
        weights = series.fillna(0).astype(float).rename(None)
        if not np.isfinite(weights).all():
            return None
        values[symbol] = weights
    return values


def _window_signals(engine, frames):
    """Recognize pure per-symbol window comparisons without running Python on future bars."""
    import inspect
    import operator
    import textwrap

    import numpy as np
    import pandas as pd

    method = getattr(engine, "generate", None)
    if not inspect.ismethod(method) or method.__func__.__closure__ or hasattr(method, "__wrapped__"):
        return None
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
    except (OSError, TypeError, SyntaxError):
        return None
    loop = _trailing_loop(method, tree.body, frames)
    if loop is not None:
        return loop
    # Accept only a direct return of {symbol: expr for symbol, frame
    # in frames.items()}. Anything with other statements stays on prefixes.
    match tree.body:
        case [ast.FunctionDef(decorator_list=[], args=args, body=[ast.Return(value=comp)])]:
            if (len(args.args) != 2 or args.posonlyargs or args.kwonlyargs
                    or any(a.arg == "float" for a in args.args)):
                return None
        case _:
            return None
    match comp:
        case ast.DictComp(key=ast.Name(id=key), value=expr, generators=[ast.comprehension(
            ifs=[], is_async=0, target=ast.Tuple(elts=[ast.Name(id=s), ast.Name(id=f)]),
            iter=ast.Call(func=ast.Attribute(value=ast.Name(id=data), attr="items"), args=[], keywords=[]),
        )]):
            if key != s or data != args.args[1].arg or len({s, f, "float"}) != 3:
                return None
        case _:
            return None
    scale = 1.0
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mult) and isinstance(expr.right, ast.Constant):
        scale = expr.right.value
        if type(scale) not in (int, float) or not 0 <= scale <= 1:
            return None
        expr = expr.left
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "astype"
            and not expr.keywords and len(expr.args) == 1 and isinstance(expr.args[0], ast.Name)
            and expr.args[0].id == "float" and method.__globals__.get("float", float) is float
            and method.__func__.__builtins__.get("float") is float):
        expr = expr.func.value
    if not isinstance(expr, ast.Compare) or len(expr.ops) != 1:
        return None
    compare = {ast.Gt: operator.gt, ast.Lt: operator.lt, ast.GtE: operator.ge, ast.LtE: operator.le}.get(type(expr.ops[0]))
    if not compare:
        return None

    def window(node):
        if (isinstance(node, ast.Call) and not node.args and not node.keywords
                and isinstance(node.func, ast.Attribute) and node.func.attr == "mean"):
            match node.func.value:
                case ast.Call(func=ast.Attribute(value=base, attr="rolling"), args=[ast.Constant(value=n)], keywords=[]) if type(n) is int and n > 0:
                    return base, n
                case ast.Call(func=ast.Attribute(value=base, attr="expanding"), args=[], keywords=[]):
                    return base, "expanding"
                case base:
                    return base, "prefix"
        return node, None

    left, lhs = window(expr.left)
    right, rhs = window(expr.comparators[0])
    if ast.dump(left) != ast.dump(right):
        return None
    match left:
        case ast.Attribute(value=ast.Name(id=name), attr=field) | ast.Subscript(value=ast.Name(id=name), slice=ast.Constant(value=field)):
            if name != f or field not in ("open", "high", "low", "close", "volume"):
                return None
        case _:
            return None

    def mean(series, kind):
        if kind is None:
            return series
        if isinstance(kind, int):
            return series.rolling(kind).mean()
        return series.expanding().mean()

    results = {}
    dates = next(iter(frames.values())).index
    for symbol, frame in frames.items():
        if (type(frame) is not pd.DataFrame or frame.empty or not frame.index.equals(dates)
                or not frame.columns.is_unique or field not in frame or frame[field].dtype != np.dtype("float64")):
            return None
        series = frame[field]
        if not np.isfinite(series).all() or series.abs().max() > np.finfo(float).max / len(series):
            return None
        a, b = mean(series, lhs), mean(series, rhs)
        signals = compare(a, b)
        if "prefix" in (lhs, rhs) and lhs != rhs:
            # Series.mean and expanding.mean use different summation orders.
            # Resolve close decisions via the exact original prefix reduction.
            tolerance = series.abs().cummax() * (8 * np.finfo(float).eps * np.arange(1, len(series) + 1))
            for i in np.flatnonzero((a - b).abs() <= tolerance):
                value = series.iloc[:i + 1].mean()
                signals.iloc[i] = compare(value if lhs == "prefix" else a.iloc[i],
                                          value if rhs == "prefix" else b.iloc[i])
        results[symbol] = (signals.astype(float) * scale).rename(None)
    return results


def causal_daily_signals(engine, frames):
    """Evaluate a Python strategy on completed prefixes, as in daily Paper.

    Args:
        engine: Initialized SignalEngine before its first generate call.
        frames: Native bar histories keyed by signal symbol.

    Returns:
        Signal series indexed by decision day. The engine still applies its
        one-bar execution delay. No earlier decision is revised by later data.

    Raises:
        ValueError: The strategy omits a decision or returns invalid weights.
    """
    import math

    import pandas as pd

    if not frames:
        return {}
    dates = next(iter(frames.values())).index
    for frame in frames.values():
        index = frame.index
        if not index.is_monotonic_increasing or not index.is_unique or index.hasnans:
            raise ValueError("Signal history needs unique, increasing decision dates")
        if not index.equals(dates):
            dates = dates.union(index)
    if isinstance(engine, ReplayStrategy) and engine.require_all_symbols:
        # Paper serializes daily OHLCV only, in this order. A vendor's
        # additional columns and index resolution must not change a decision.
        columns = ("open", "high", "low", "close", "volume", *engine.research_fields)
        aligned = {}
        for code, frame in frames.items():
            view = frame.loc[:, [k for k in columns if k in frame]].copy()
            view.columns.name = None
            if isinstance(view.index, pd.DatetimeIndex):
                view.index = view.index.as_unit("ns")
            aligned[code] = view
        frames = aligned
    prototype = engine.prototype if isinstance(engine, ReplayStrategy) else engine
    # Fast trailing expressions must see the same numeric types as isolated
    # decisions. In particular integer volume products can otherwise overflow.
    fast_inputs = frames
    if isinstance(engine, ReplayStrategy):
        fast_inputs = {
            s: f.astype({key: float for key in ("open", "high", "low", "close", "volume") if key in f})
            for s, f in frames.items()
        }
    fast = _window_signals(prototype, fast_inputs)
    if fast is not None:
        return fast
    # Resolve the cutoffs once. Each symbol keeps its own sessions and the
    # strategy still sees a private copy, even when it mutates its input.
    ends = {s: f.index.searchsorted(dates, side="right") for s, f in frames.items()}
    values = {}
    for i, day in enumerate(dates):
        if any(end[i] == 0 for end in ends.values()):
            continue
        history = {}
        for s, f in frames.items():
            prefix = f.iloc[:ends[s][i]].copy()
            prefix.index = prefix.index.copy(deep=True)
            history[s] = prefix
        result = verified_signals(engine, history)
        if not isinstance(result, dict) or not result or not set(result) <= frames.keys():
            raise ValueError("SignalEngine.generate must return series keyed by input symbol")
        if isinstance(engine, ReplayStrategy) and engine.require_all_symbols and result.keys() != frames.keys():
            raise ValueError(f"Cash SignalEngine must return a series for each symbol on {day}")
        for symbol, series in result.items():
            end = ends[symbol]
            if i and end[i] == end[i - 1]:
                continue
            if not isinstance(series, pd.Series) or not series.index.is_unique or day not in series.index:
                raise ValueError(f"Missing or duplicate signal for {symbol} on {day}")
            value = series.at[day]
            weight = 0.0 if pd.isna(value) else float(value)
            if not math.isfinite(weight):
                raise ValueError(f"Nonfinite signal for {symbol} on {day}")
            if symbol not in values:
                values[symbol] = [math.nan] * len(frames[symbol])
            values[symbol][end[i] - 1] = weight
    return {s: pd.Series(rows, index=frames[s].index, dtype=float) for s, rows in values.items()}
