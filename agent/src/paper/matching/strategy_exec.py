"""pt-v1.1 ``strategy_path`` execution for paper simulation (Step 7 / T7).

Deterministic strategy replay (REQUIREMENTS R2 / AM-8): the strategy file is
resolved once, AST-validated by the EXISTING backtest sandbox
(``backtest.runner._validate_signal_engine_source`` — import whitelist +
runtime-reachable scrubber, E10), then loaded and executed **in a spawned
child process**, never in the MCP server process.  No raw import: the child
``compile``/``exec``s the single source read the parent validated (no second
I/O ⇒ no TOCTOU between validation and execution); a rejected source never
runs.  The child is killed with SIGKILL on a per-day timeout, so a hung day
is really interrupted (busy loops and blocked sleeps alike), not abandoned.

Strategy contract (R2 "concrete shape is VT's call", VD-8 minimal ctx)::

    class SignalEngine:
        def generate_signals(self, ctx, trade_date):
            return [{"symbol": ..., "side": "buy" | "sell", "qty": ...,
                     "limit": ... | None, "reason": ... | None}, ...]

The class MUST be named ``SignalEngine``: that is the entry the runner's
runtime-reachable scrubber scans (its methods + transitively called module
helpers), so reusing the name reuses the hardened deep pass verbatim — no
second, weaker scanner.  ``ctx`` (:class:`StrategyContext`) exposes exactly
the read-only ledger after preceding days' fills, ``symbols``, and
``history(symbol)`` containing only bars strictly before the execution date.
Orders fill at the execution day's close. The parent advances a private
ledger between calls; failure discards the entire result.

Optional universe declaration: a strategy file MAY declare a module-level
literal ``UNIVERSE = ("SYM-A", "SYM-B")`` (a list/tuple of non-empty
strings).  :func:`strategy_universe` extracts it under the SAME path policy
via a pure AST literal read — the file is never executed or imported on that
path, so no top-level side effect can fire — and the T6 tool unions the
declared symbols into the market-data fetch universe (a cash-only account
carries no position symbols and strategy_path mode has no orders, so without
the declaration the served universe would be empty).  Any convention
violation — absent, non-literal, non-list/tuple, a non-string or empty-string
entry, an unreadable or syntactically invalid source, a path-policy rejection
— degrades to an empty declaration: the served universe (positions ∪ fetched
symbols) is the fallback, and a genuinely unusable universe stays owned by
the B1 whole-call failure semantics below.

B1 frozen failure semantics (VD-8): every strategy-side failure — path
policy, source syntax, validator rejection, load/discovery, a malformed
order list, a per-day exception, a per-day timeout, a child crash — returns
the WHOLE call as in-band ``INVALID_REQUEST`` material with the frozen
message ``strategy_execution_timeout:{YYYY-MM-DD}`` or
``strategy_execution_error:{YYYY-MM-DD}:{ExceptionClassName}`` and empty
fills/rejected/nav/skipped; a day-k failure never returns days 1..k-1.
Pre-execution failures anchor the date at the first matching day (the
range's ``from_date`` when the range holds none); the AM-9 readiness gate
runs BEFORE validation/execution so a retryable data fact is never masked
by a non-retryable strategy failure.  Rejection details go to the module
logger — the wire message is the frozen string, verbatim.

Determinism (R2): same strategy file + same ledger state + same trading day
= same orders.  No clock, no randomness, no network in the ctx; every input
is injected; each call spawns a fresh child (no cross-call state).

Path policy: the file must resolve (symlinks followed) INSIDE
``<runtime_root>/strategies`` (``VIBE_TRADING_HOME`` or ``~/.vibe-trading``),
end in ``.py``, be an existing regular file under the 1 MB cap, and read as
UTF-8 — rejections happen before any read/execute where possible, and syntax
errors never echo source text (the target may be a non-strategy file).
"""

from __future__ import annotations

import ast
import logging
import math
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Mapping

import pandas as pd

from . import calendar, data
from .engine import (
    EngineError, MatchOutcome, build_day_plan, error_outcome, readiness_error, run_day_loop)
from .limits_cn_a import CnALimitsClient
from .schema import AccountState, Order, PaperTradeStepRequest
from .strategy_api import StrategyContext, StrategyContractError, StrategyExecutor, StrategyOrderError, parse_orders
from .strategy_process import start_strategy_process

__all__ = [
    "DEFAULT_DAY_TIMEOUT_SECONDS", "StrategyContext", "StrategyContractError", "StrategyOrder",
    "StrategyOrderError", "StrategyPathError", "StrategyProcessError", "run_strategy_path",
    "strategy_universe",
]

logger = logging.getLogger(__name__)

#: Per-day execution budget when the caller passes no ``timeout_seconds``.
DEFAULT_DAY_TIMEOUT_SECONDS = 30.0
# Child startup (spawn + package imports + strategy load + entry discovery)
# gets its own grace so a slow environment never reads as a day-1 timeout.
_STARTUP_TIMEOUT_SECONDS = 120.0
_JOIN_TIMEOUT_SECONDS = 10.0
_MAX_STRATEGY_BYTES = 1_000_000
_STRATEGIES_DIRNAME = "strategies"
_STRATEGY_MODULE_NAME = "paper_trade_strategy"
_UNIVERSE_NAME = "UNIVERSE"


class StrategyPathError(ValueError):
    """strategy_path violated the path policy, or the source is not valid Python."""


class StrategyProcessError(RuntimeError):
    """The execution child died or broke the protocol (a crash, not a strategy exception)."""


@dataclass(frozen=True, slots=True)
class StrategyOrder(Order):
    # Order + the strategy's reason text (VD-15/B2).  The engine truncates via
    # wire.strategy_fill_reason at the fill boundary; plain orders-mode Orders
    # lack the attribute and keep "".
    reason: str = ""


class _SourceView:
    # Duck-typed Path view handing the runner validator THE SINGLE READ the
    # parent performed: no second I/O ⇒ no TOCTOU between validation and the
    # source the child executes.  _validate_signal_engine_source only calls
    # .read_text(encoding=...) and str(); a future validator using more Path
    # surface fails loud (AttributeError), never open.
    def __init__(self, path: Path, source: str) -> None:
        self._path = path
        self._source = source

    def read_text(self, encoding: str = "utf-8") -> str:
        return self._source

    def __str__(self) -> str:
        return str(self._path)

    def __fspath__(self) -> str:
        return str(self._path)


def _resolve_strategy_source(strategy_path: str) -> tuple[Path, str]:
    # Path policy BEFORE any read (lazy imports: parent-only path, keeps the
    # spawned child's module import off the config/tool chain until needed).
    from src.config.paths import get_runtime_root
    from src.tools.path_utils import safe_path

    if not strategy_path.strip():
        raise StrategyPathError("strategy_path must be a non-empty path")
    root = get_runtime_root() / _STRATEGIES_DIRNAME
    try:
        resolved = safe_path(strategy_path, root)
    except ValueError as exc:
        raise StrategyPathError(
            f"strategy_path {strategy_path!r} is outside the strategies root {root}: {exc}"
        ) from exc
    if resolved.suffix != ".py":
        raise StrategyPathError(f"strategy_path must be a .py file, got {resolved.name!r}")
    if not resolved.is_file():
        raise StrategyPathError(f"strategy_path {strategy_path!r} is not an existing regular file")
    size = resolved.stat().st_size
    if size > _MAX_STRATEGY_BYTES:
        raise StrategyPathError(
            f"strategy file exceeds the {_MAX_STRATEGY_BYTES}-byte cap ({size} bytes)")
    try:
        source = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise StrategyPathError(
            f"strategy file is not readable UTF-8 text ({type(exc).__name__})") from exc
    return resolved, source


def _declared_universe(source: str) -> tuple[str, ...]:
    # The optional module-level ``UNIVERSE`` literal, sorted and deduped.
    # PURE AST read (ast.parse + ast.literal_eval): the source is never
    # executed or imported here, so a top-level side effect cannot fire on
    # this path.  Only a literal list/tuple of non-empty strings is a
    # declaration; every other shape (absent, computed/non-literal, bare
    # string, dict/set, a non-string or empty-string entry, invalid syntax)
    # degrades to () — the served universe is the fallback (module docstring).
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ()
    value_node: ast.expr | None = None
    for statement in tree.body:  # module level only; last binding wins (Python semantics)
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == _UNIVERSE_NAME
            for target in statement.targets
        ):
            value_node = statement.value
        elif (
            isinstance(statement, ast.AnnAssign)
            and statement.value is not None
            and isinstance(statement.target, ast.Name)
            and statement.target.id == _UNIVERSE_NAME
        ):
            value_node = statement.value
    if value_node is None:
        return ()
    try:
        value = ast.literal_eval(value_node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return ()  # non-literal declaration (a call, an expression, a name)
    if not isinstance(value, (list, tuple)):
        return ()
    if not all(isinstance(item, str) and item for item in value):
        return ()
    return tuple(sorted(set(value)))


def strategy_universe(strategy_path: str) -> tuple[str, ...]:
    """The strategy file's declared ``UNIVERSE`` literal, sorted and deduped.

    Reads the source under the SAME path policy as execution
    (:func:`_resolve_strategy_source` — strategies-root containment, ``.py``
    suffix, regular file, size cap, UTF-8) and extracts ONLY the module-level
    literal via :func:`_declared_universe`; the strategy is never executed or
    imported here.  Every rejection — path policy, unreadable file, invalid
    syntax, a convention-violating declaration — degrades to ``()`` so the
    caller falls back to the served universe; this helper never raises for a
    bad strategy and never weakens the execution-time validation (which runs
    unchanged in :func:`run_strategy_path`).
    """
    try:
        _path, source = _resolve_strategy_source(strategy_path)
    except (StrategyPathError, OSError):
        return ()
    return _declared_universe(source)


def _validate_source(path: Path, source: str) -> None:
    # Reuse the existing hardened validator verbatim (AM-8 / E10 anchor:
    # backtest/runner.py _validate_signal_engine_source — structural
    # import-time pass + runtime-reachable scrubber keyed on SignalEngine).
    from backtest.runner import _validate_signal_engine_source

    try:
        ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        # Sanitized: never echo source text into the wire message — the target
        # may be a non-strategy file whose contents must not leak.
        raise StrategyPathError(
            f"strategy source is not valid Python (line {exc.lineno}, column {exc.offset})"
        ) from None
    _validate_signal_engine_source(_SourceView(path, source))


def _load_validated_source(source: str, filename: str) -> types.ModuleType:
    # Child-side load of the ALREADY-VALIDATED source text: compile+exec into
    # a fresh module — no raw import machinery on an untrusted path (AM-8).
    module = types.ModuleType(_STRATEGY_MODULE_NAME)
    module.__file__ = filename
    sys.modules[_STRATEGY_MODULE_NAME] = module
    try:
        exec(compile(source, filename, "exec", dont_inherit=True), module.__dict__)
    except BaseException:
        sys.modules.pop(_STRATEGY_MODULE_NAME, None)
        raise
    return module


def _child_main(conn: Any, payload: dict[str, Any]) -> None:
    # Runs in the spawned child: the strategy's top-level code and every
    # generate_signals call execute HERE, never in the MCP server process
    # (AM-8).  Protocol: ("ready",) → ("day", day, orders)* → ("done",);
    # any Exception → ("error", day, class name) and exit.  KeyboardInterrupt
    # /SystemExit deliberately propagate (operator signals, not strategy
    # errors) — the parent reads the dead pipe as StrategyProcessError.
    from copy import deepcopy
    from backtest.strategy_replay import strategy_inputs

    def fresh():
        module = _load_validated_source(payload["source"], payload["filename"])
        with strategy_inputs():
            return StrategyExecutor(getattr(module, "SignalEngine", None), orders=True)

    days = payload["days"]
    try:
        executor = fresh()
    except Exception as exc:
        conn.send(("error", days[0], type(exc).__name__))
        return
    conn.send(("ready",))
    for index, day in enumerate(days):
        try:
            state, frames = conn.recv()
            # Preserve ledger state only, so splitting a multiday call at a
            # restart cannot change an order through Python object lifetime.
            if index:
                executor = fresh()
            repeated = fresh()
            with strategy_inputs():
                orders = executor.execute(day, deepcopy(frames), account=deepcopy(state), symbols=payload["symbols"])
            with strategy_inputs():
                if orders != repeated.execute(day, frames, account=state, symbols=payload["symbols"]):
                    raise StrategyContractError("non_reproducible_strategy: repeated orders differ")
        except Exception as exc:
            conn.send(("error", day, type(exc).__name__))
            return
        conn.send(("day", day, orders))
    conn.send(("done",))


_TIMEOUT = object()
_EOF = object()


def _recv(conn: Any, budget: float) -> Any:
    if not conn.poll(budget):
        return _TIMEOUT
    try:
        return conn.recv()
    except Exception:
        # EOFError/OSError/unpickling: a dead or corrupt child is a crash.
        return _EOF


class _StrategyDayFailure(RuntimeError):
    # Internal carrier from _execute_days to run_strategy_path;
    # class_name None ⇒ the per-day budget expired (timeout).
    def __init__(self, day: str, class_name: str | None) -> None:
        super().__init__(f"strategy execution failed on {day}")
        self.day = day
        self.class_name = class_name


class _UniverseViolation(RuntimeError):
    # Internal carrier from _execute_days to run_strategy_path; a strategy
    # order outside the declared 5m UNIVERSE is an authoring error, not a
    # suspended symbol.  The whole call fails in-band before any fill.
    def __init__(self, day: str, symbols: tuple[str, ...], allowed: Collection[str]) -> None:
        super().__init__(f"strategy order outside the 5m universe on {day}")
        self.day = day
        self.symbols = tuple(symbols)
        self.allowed = tuple(sorted(allowed))


def _execute_days(
    market_data: data.MarketDataResult,
    days: tuple[str, ...],
    path: Path,
    source: str,
    day_timeout: float,
    ctx_symbols: tuple[str, ...],
    run_loop: Any,
    allowed_five: frozenset[str] | None = None,
) -> MatchOutcome:
    payload = {
        "source": source,
        "filename": str(path),
        "days": days,
        "symbols": ctx_symbols,
    }
    # A fresh interpreter with private stdin/stdout pipes never inherits the
    # MCP transport's blocked stdin read (Windows #2089). Never fork a threaded
    # server, and never run a user's strategy in the server process.
    try:
        proc, parent_conn = start_strategy_process(payload)
    except OSError as exc:
        raise _StrategyDayFailure(days[0], StrategyProcessError.__name__) from exc
    try:
        msg = _recv(parent_conn, max(_STARTUP_TIMEOUT_SECONDS, day_timeout))
        if msg is _TIMEOUT:
            raise _StrategyDayFailure(days[0], None)
        if msg is not _EOF and msg[0] == "error":
            raise _StrategyDayFailure(msg[1], msg[2])
        if msg is _EOF or msg[0] != "ready":
            raise _StrategyDayFailure(days[0], StrategyProcessError.__name__)
        def provide_orders(day: str, state: AccountState) -> tuple[StrategyOrder, ...]:
            frames = {symbol: item.frame.loc[item.frame.index < pd.Timestamp(day)].copy()
                      for symbol, item in market_data.data.items()}
            try:
                parent_conn.send((state, frames))
            except (BrokenPipeError, EOFError, OSError) as exc:
                raise _StrategyDayFailure(day, StrategyProcessError.__name__) from exc
            msg = _recv(parent_conn, day_timeout)
            if msg is _TIMEOUT:
                raise _StrategyDayFailure(day, None)
            if msg is _EOF:
                raise _StrategyDayFailure(day, StrategyProcessError.__name__)
            if msg[0] == "error":
                raise _StrategyDayFailure(msg[1], msg[2])
            if msg[0] != "day" or msg[1] != day:
                raise _StrategyDayFailure(day, StrategyProcessError.__name__)
            orders = tuple(StrategyOrder(**item) for item in parse_orders(msg[2], day))
            if allowed_five is not None:
                outside = sorted({order.symbol for order in orders} - allowed_five)
                if outside:
                    raise _UniverseViolation(day, tuple(outside), allowed_five)
            return orders
        return run_loop(order_provider=provide_orders)
    finally:
        if proc.poll() is None:
            proc.kill()  # Really interrupts a hung day; no cooperative unwind.
        proc.wait(timeout=_JOIN_TIMEOUT_SECONDS)
        parent_conn.close()


def _resolve_timeout(timeout_seconds: float | None) -> float:
    if timeout_seconds is None:
        return DEFAULT_DAY_TIMEOUT_SECONDS
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError(
            f"timeout_seconds must be a finite positive number, got {timeout_seconds!r}")
    value = float(timeout_seconds)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(
            f"timeout_seconds must be a finite positive number, got {timeout_seconds!r}")
    return value


def _strategy_error(request: PaperTradeStepRequest,
                    market_data: data.MarketDataResult, message: str) -> MatchOutcome:
    # B1: the WHOLE call fails in-band — untouched input state, empty arrays.
    return error_outcome(EngineError("INVALID_REQUEST", message),
                         request.account_state, market_data, request.market, request.fee_model)


def run_strategy_path(
    *,
    request: PaperTradeStepRequest,
    market_data: data.MarketDataResult,
    calendar_client: calendar.TradeCalendarClient | None = None,
    limits_client: CnALimitsClient | None = None,
    corporate_action_unresolved_by_day: Mapping[str, Collection[str]] | None = None,
    hk_lot_sizes: Mapping[str, int] | None = None,
    timeout_seconds: float | None = None,
) -> MatchOutcome:
    """Generate and match each day against a private ledger; publish only success."""
    if request.strategy_path is None:
        raise ValueError(
            "run_strategy_path requires request.strategy_path "
            "(the orders XOR strategy_path gate is the tool's, Step 6)")
    if request.orders is not None:
        raise ValueError(
            "run_strategy_path is the strategy_path seam; orders must be absent")
    if market_data.market != request.market:
        raise ValueError(
            f"market_data was fetched for {market_data.market!r}, "
            f"request says {request.market!r}")
    day_timeout = _resolve_timeout(timeout_seconds)
    plan = build_day_plan(request.market, request.from_date, request.to_date,
                          market_data, calendar_client)
    # AM-9 first: a retryable data fact outranks any strategy-side failure.
    if (error := readiness_error(request.to_date, market_data, plan)) is not None:
        return error_outcome(error, request.account_state, market_data,
                             request.market, request.fee_model)
    days = tuple(entry.date for entry in plan if entry.skip_reason is None)
    anchor = days[0] if days else request.from_date
    try:
        path, source = _resolve_strategy_source(request.strategy_path)
        _validate_source(path, source)
    except Exception as exc:
        # StrategyPathError / the validator's ValueError / any parse-adjacent
        # fault: rejected BEFORE execution — the source never runs.
        logger.warning("paper_trade strategy rejected before execution (%s): %s",
                       type(exc).__name__, exc)
        return _strategy_error(request, market_data,
                               f"strategy_execution_error:{anchor}:{type(exc).__name__}")
    def run_loop(**kwargs: Any) -> MatchOutcome:
        return run_day_loop(
            market=request.market, account_state=request.account_state,
            from_date=request.from_date, to_date=request.to_date, market_data=market_data,
            orders_by_day={}, fee_model=request.fee_model,
            calendar_client=calendar_client, limits_client=limits_client,
            corporate_action_unresolved_by_day=corporate_action_unresolved_by_day,
            hk_lot_sizes=hk_lot_sizes,
            path_model=request.path_model, fill_model=request.fill_model,
            order_volume_ratio=request.order_volume_ratio, **kwargs)
    allowed_five = (
        frozenset(market_data.five_minute_symbols)
        if request.interval == "5m" else None)
    if days:
        # The declared UNIVERSE joins the child's ctx.symbols (sorted union
        # with the served universe), extracted from THE SAME single source
        # read — no second I/O, no TOCTOU.  A declared symbol with no served
        # data reads an empty history: the child never fetches per symbol.
        ctx_symbols = tuple(sorted(set(market_data.symbols) | set(_declared_universe(source))))
        try:
            return _execute_days(
                market_data, days, path, source, day_timeout, ctx_symbols, run_loop,
                allowed_five=allowed_five)
        except _UniverseViolation as violation:
            message = (
                f"strategy orders on {', '.join(violation.symbols)} are outside the 5m UNIVERSE "
                f"({', '.join(violation.allowed) or 'empty'}); declare them in UNIVERSE "
                "or use interval=1d")
            logger.warning("paper_trade strategy 5m universe violation on %s: %s",
                           violation.day, message)
            return _strategy_error(request, market_data, message)
        except _StrategyDayFailure as failure:
            message = (f"strategy_execution_timeout:{failure.day}"
                       if failure.class_name is None
                       else f"strategy_execution_error:{failure.day}:{failure.class_name}")
            logger.warning("paper_trade strategy failed on %s (%s)", failure.day, message)
            return _strategy_error(request, market_data, message)
    return run_loop()
