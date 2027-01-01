"""Fixed backtest entrypoint: read config.json, select loader by source, import signal_engine, run engine.

Supports ``source="auto"`` to route codes to loaders by symbol format.
Supports ``interval`` for bar size (1m/5m/15m/30m/1H/4H/1D/1W/1M, default 1D;
1W and 1M are built from daily bars, see ``loaders.base.resample_bars``).
Supports ``engine`` for backtest engine (daily/options, default daily).

Usage: ``python -m backtest.runner <run_dir>``
"""

from src.tools.path_utils import FileRoots

import ast
import copy
import importlib.util
import inspect
import json
import logging
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Literal, Optional

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator

from backtest import progress
from backtest.loaders.registry import (
    FALLBACK_CHAINS,
    LOADER_REGISTRY,
    VALID_SOURCES,
    additive_caliber_warning,
    get_loader_cls_with_fallback,
    is_no_network_fallback_source,
    mixed_caliber_warning,
    frame_caliber,
    resolve_loader,
)
from backtest.loaders.base import (
    NoAvailableSourceError,
    ohlc_price_policy,
    resample_bars,
    source_interval,
    validate_ohlc,
)
# Symbol classification lives in ``_market_hooks`` so runner.py and
# composite.py share a single source of truth (audit-2026-05-18 B1+C1+C2).
# ``_detect_market`` is also re-exported here for back-compat with
# ``agent/src/desk/grounding.py`` and existing tests that import it
# from ``backtest.runner``.
from backtest.engines._market_hooks import (  # noqa: F401  (re-exported)
    _detect_market,
    _is_china_futures,
    matched_market,
    strip_local_prefix,
)
from backtest.rebalance_mask import RebalanceMask, validate_rebalance_mask

if TYPE_CHECKING:
    from backtest.frozen import FrozenBenchmarkInput

logger = logging.getLogger(__name__)

_VALID_INTERVALS = {"1m", "5m", "15m", "30m", "1H", "4H", "1D", "1W", "1M"}
_VALID_ENGINES = {"daily", "options"}
_PRICE_PANEL_COLUMNS = ("open", "high", "low", "close", "volume", "vwap", "amount")
_FUND_PREFIX = "fund:"
_VAL_PREFIX = "val:"


@dataclass(frozen=True)
class DataFetchResult:
    """Market data plus the routing metadata selected by the central registry."""

    data_map: Dict[str, pd.DataFrame]
    codes: List[str]
    source: str
    loader: Any
    effective_sources: List[str]
    # Mixed-caliber warning for the served basket (#1301), None when every
    # served symbol shares one comparable caliber (or none is measurable).
    caliber_warning: str | None = None


class BacktestConfigSchema(BaseModel):
    """Validates backtest config.json before execution."""

    model_config = ConfigDict(extra="allow")

    codes: List[str]
    start_date: str
    end_date: str
    source: str = "tushare"
    interval: str = "1D"
    engine: str = "daily"
    position_adjustment: Literal["hold", "rebalance"] = "hold"
    allow_nonpositive_prices: bool = Field(default=False, strict=True)
    intentional_signal_delay_bars: int = Field(default=0, ge=0, strict=True)
    rebalance_mask: RebalanceMask = None
    # Under "rebalance", a resize executes only once the held weight has
    # drifted further than this fraction of its target -- the tolerance band
    # practitioners describe as "rebalance when weights move more than X".
    # 0.0 is the historical behaviour and stays the default: without a band the
    # resize test is decided by the slippage width alone, which re-pins a
    # position on a one-basis-point move. A CHANGED target breaches any sane
    # band on its own, so target changes always execute whatever this is set to.
    rebalance_tolerance: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    # Returns divide by initial_cash, so a non-positive value yields inf/NaN
    # metrics (total_return, annual_return, ...). Reject it at the config
    # boundary instead of letting the run produce non-finite results.
    initial_cash: float = Field(default=1_000_000, gt=0, allow_inf_nan=False)
    fundamental_fields: Optional[Dict[str, List[str]]] = None
    event_feeds: Optional[List[Dict[str, Any]]] = None
    # An indicator with a long lookback needs bars from before the period the
    # user asked about. Declaring the boundary keeps those bars out of the
    # performance: either as a bar count, or as the date evaluation starts.
    # Only the shapes are checked here -- whether the boundary leaves anything
    # to evaluate depends on the loaded calendar, so the one rule that decides
    # it lives in `engines.base.evaluation_start_index`, which every engine and
    # every direct-API caller passes through.
    warmup_bars: Optional[int] = Field(default=None, ge=0)
    evaluation_start_date: Optional[str] = None
    signal_parameters: Dict[str, Any] = Field(default_factory=dict)
    frozen_data_manifest: Optional[str] = None
    history_job_id: Optional[str] = None
    execution_cost_multiplier: float = Field(default=1.0, ge=0, allow_inf_nan=False)
    extra_slippage_bps: float = Field(default=0.0, ge=0, lt=10000, allow_inf_nan=False)

    @field_validator("codes")
    @classmethod
    def codes_not_empty(cls, v: List[str]) -> List[str]:
        """Validate that every requested instrument has supported execution rules.

        Args:
            v: Instrument codes, optionally prefixed with ``local:``.

        Returns:
            The original code list when every entry is supported.

        Raises:
            ValueError: If the list is empty, contains blanks or lacks execution rules.
        """
        if not v:
            raise ValueError("codes must be a non-empty list")
        if any(not c.strip() for c in v):
            raise ValueError("codes must not contain empty strings")
        # The engine applies one market's trading rules, chosen from the code.
        # A code no routing rule recognises used to fall through to the A-share
        # default (T+1, price limits, 100-share lots, CNY) -- or to US rules
        # under yfinance -- and the run still succeeded. A bare six-digit code
        # and Yahoo's ``.SS`` Shanghai spelling are mainland listings that no
        # routing rule names; the loaders and the benchmark resolve both.
        if any(matched_market(c.strip()) == "jp_equity" for c in v):
            raise ValueError("Japan market data is supported, but Japanese backtest execution rules are not implemented")
        if any(matched_market(c.strip()) == "europe_equity" for c in v):
            raise ValueError(
                "European market data is supported, but European backtest execution rules are not implemented"
            )
        unrecognised = [
            c for c in v
            if matched_market(c.strip()) is None
            and not re.fullmatch(r"\d{6}(?:\.SS)?", strip_local_prefix(c.strip()), re.I)
        ]
        if unrecognised:
            raise ValueError(
                f"no market rule recognises {', '.join(unrecognised)}, so the backtest "
                "cannot tell which market's trading rules to apply. Write the code "
                "with its market suffix, e.g. 600519.SH / 000001.SZ, AAPL or BRK-B.US, "
                "00700.HK, VOD.L, TD.TO, RELIANCE.NS, 005930.KS, PETR4.SA, GGAL.BA, "
                "VNM.VN, BTC-USDT, EURUSD, ^GSPC or IF2406.CFFEX"
            )
        return v

    @field_validator("start_date", "end_date")
    @classmethod
    def valid_date(cls, v: str) -> str:
        try:
            pd.Timestamp(v)
        except Exception:
            raise ValueError(f"invalid date format: {v!r} (expected YYYY-MM-DD)")
        return v

    @field_validator("evaluation_start_date")
    @classmethod
    def valid_evaluation_start(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        try:
            pd.Timestamp(v)
        except Exception:
            raise ValueError(
                f"invalid evaluation_start_date: {v!r} (expected YYYY-MM-DD)"
            ) from None
        return v

    @field_validator("rebalance_mask")
    @classmethod
    def valid_rebalance_mask(cls, v: RebalanceMask) -> RebalanceMask:
        return validate_rebalance_mask(v)

    @field_validator("interval")
    @classmethod
    def valid_interval(cls, v: str) -> str:
        if v not in _VALID_INTERVALS:
            raise ValueError(f"unsupported interval {v!r}, must be one of {_VALID_INTERVALS}")
        return v

    @field_validator("engine")
    @classmethod
    def valid_engine(cls, v: str) -> str:
        if v not in _VALID_ENGINES:
            raise ValueError(
                f"unsupported engine {v!r}, must be one of {_VALID_ENGINES}; market rule "
                "engines (e.g. BYMA for .BA codes) are selected from `codes`, keep 'daily'"
            )
        return v

    @field_validator("source")
    @classmethod
    def valid_source(cls, v: str) -> str:
        if v not in VALID_SOURCES:
            raise ValueError(f"unsupported source {v!r}, must be one of {VALID_SOURCES}")
        return v

    @field_validator("fundamental_fields")
    @classmethod
    def valid_fundamental_fields(
        cls,
        v: Optional[Dict[str, List[str]]],
    ) -> Optional[Dict[str, List[str]]]:
        if v is None:
            return v
        for table, fields in v.items():
            if not table.strip():
                raise ValueError("fundamental_fields table names must be non-empty strings")
            if any(not field.strip() for field in fields):
                raise ValueError("fundamental_fields field names must be non-empty strings")
        return v

    @field_validator("event_feeds")
    @classmethod
    def valid_event_feeds(cls, v: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
        if v is None:
            return v
        for entry in v:
            if not isinstance(entry, dict):
                raise ValueError(
                    "each event_feeds entry must be an object with name/route_template/event_type"
                )
            for key in ("name", "route_template", "event_type"):
                if not str(entry.get(key, "")).strip():
                    raise ValueError(f"event_feeds entry missing required field: {key}")
        return v

    @model_validator(mode="after")
    def validate_run_configuration(self) -> "BacktestConfigSchema":
        if (("action_reference" in self.model_fields_set or getattr(self, "corporate_actions", None)) and not getattr(self, "alpha_portfolio", None)
                and not getattr(self, "cash_execution", None)):
            raise ValueError("Supply action_reference through an Alpha portfolio with native bars or use cash_execution for corporate actions")
        if self.engine == "daily" and source_interval(self.interval) != "1D":
            restricted = [
                code for code in self.codes
                if matched_market(code.strip()) in {"kr_equity", "taiwan_equity", "vietnam_equity"}
            ]
            if restricted:
                raise ValueError(
                    f"intraday backtests are unsupported for {', '.join(restricted)}. "
                    "Their execution rules use a daily price reference. Use interval='1D'."
                )
        if self.rebalance_mask is not None and self.position_adjustment != "rebalance":
            raise ValueError(
                "rebalance_mask requires position_adjustment='rebalance'"
            )
        start, end = pd.Timestamp(self.start_date), pd.Timestamp(self.end_date)
        if (start.tz is None) != (end.tz is None):
            date_bound = self.start_date if start.tz is None else self.end_date
            if self.frozen_data_manifest and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_bound):
                # A calendar date is relative to the frozen frame's source timezone,
                # which is not necessarily the UTC offset on the exact timestamp.
                # The frozen loader slices in that calendar and rejects empty windows.
                return self
            raise ValueError("start_date and end_date must both have timezones when using timed bounds")
        if start > end:
            raise ValueError(
                f"start_date ({self.start_date}) must be <= end_date ({self.end_date})"
            )
        return self


def _load_module_from_file(file_path: Path, module_name: str):
    """Load a Python module from a file path via importlib.

    Args:
        file_path: Path to the ``.py`` file.
        module_name: Logical module name.

    Returns:
        Loaded module object.
    """
    tree = _validate_signal_engine_source(file_path)
    # Run precisely the validated tree, even when the path has stale bytecode.
    code = compile(tree, str(file_path), "exec", dont_inherit=True)
    spec = importlib.util.spec_from_file_location(module_name, file_path)

    def instantiate():
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        exec(code, module.__dict__)
        return module

    module = instantiate()
    module._fresh_strategy_module = instantiate
    return module


def _is_literal_node(node: ast.AST) -> bool:
    """Return whether an AST node is made only from literal values."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        # Signed numbers (e.g. a mined ``-0.08`` return threshold) parse as a
        # UnaryOp over a Constant rather than a bare Constant. They are
        # compile-time constants: no name lookup, call, or attribute access
        # runs when the definition is imported, so they stay import-time safe.
        operand = node.operand
        return (
            isinstance(operand, ast.Constant)
            and isinstance(operand.value, (int, float, complex))
            and not isinstance(operand.value, bool)
        )
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_literal_node(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (key is None or _is_literal_node(key)) and _is_literal_node(value)
            for key, value in zip(node.keys, node.values)
        )
    return False


def _is_safe_constant_assignment(node: ast.AST) -> bool:
    """Return whether a top-level assignment is literal-only."""
    if isinstance(node, ast.Assign):
        return _is_literal_node(node.value)
    if isinstance(node, ast.AnnAssign):
        return node.value is None or _is_literal_node(node.value)
    return False


def _is_safe_reference(node: ast.AST | None) -> bool:
    """Return whether an annotation/base expression cannot call code."""
    if node is None:
        return True
    if isinstance(node, (ast.Name, ast.Attribute, ast.Constant)):
        return True
    if isinstance(node, ast.Subscript):
        return _is_safe_reference(node.value) and _is_safe_reference(node.slice)
    if isinstance(node, ast.Tuple):
        return all(_is_safe_reference(item) for item in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_safe_reference(node.left) and _is_safe_reference(node.right)
    return False


def _validate_function_def(node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    """Reject import-time execution in function definitions."""
    if node.decorator_list:
        raise ValueError(f"Decorators are not allowed on function {node.name!r}")
    for default in [*node.args.defaults, *[d for d in node.args.kw_defaults if d]]:
        if not _is_literal_node(default):
            raise ValueError(f"Non-literal default is not allowed on function {node.name!r}")
    annotations = [node.returns]
    annotations.extend(arg.annotation for arg in node.args.posonlyargs)
    annotations.extend(arg.annotation for arg in node.args.args)
    annotations.extend(arg.annotation for arg in node.args.kwonlyargs)
    annotations.append(node.args.vararg.annotation if node.args.vararg else None)
    annotations.append(node.args.kwarg.annotation if node.args.kwarg else None)
    for annotation in annotations:
        if not _is_safe_reference(annotation):
            raise ValueError(f"Unsafe annotation is not allowed on function {node.name!r}")


def _validate_class_body(node: ast.ClassDef) -> None:
    """Reject import-time execution inside class bodies."""
    if node.decorator_list:
        raise ValueError(f"Decorators are not allowed on class {node.name!r}")
    for base in node.bases:
        if not _is_safe_reference(base):
            raise ValueError(f"Unsafe base class is not allowed on class {node.name!r}")
    if node.keywords:
        raise ValueError(f"Class keywords are not allowed on class {node.name!r}")
    for child in node.body:
        if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant):
            continue
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _validate_function_def(child)
            continue
        if _is_safe_constant_assignment(child):
            continue
        if isinstance(child, ast.Pass):
            continue
        raise ValueError(
            f"Executable class-level statement {type(child).__name__} is not allowed"
        )


# --- Runtime-reachable operation scrubber (VT-001 defense-in-depth) ---
#
# The structural checks above only reject *import-time* execution. The real
# exposure is that once ``SignalEngine`` is instantiated and ``.generate()`` is
# called, arbitrary code inside its method bodies runs with no runtime sandbox.
# This scrubber walks the code that actually executes during a backtest — every
# ``SignalEngine`` method plus any module-level helper transitively called from
# one — and rejects network / process-spawn / dynamic-exec / filesystem-write
# operations there.
#
# It is deliberately scoped to *reachable* code, not the whole file: the bundled
# skill examples (agent/src/skills/*/example_signal_engine.py) legitimately carry
# ``import requests`` + ``requests.get`` inside standalone ``_fetch_okx`` helpers
# and ``if __name__ == "__main__"`` demo blocks that the runner never executes
# (it does ``import module; SignalEngine().generate(data_map)``). Blocking those
# imports file-wide would reject strategies generated from ~12 shipped skills, so
# we block the dangerous *use* along the executed path instead of a harmless
# unused top-level import. Direct ``getattr``/``setattr``/``delattr`` indirection
# onto ``os`` / forbidden modules is now rejected (see _reject_forbidden_getattr),
# and a renamed binding no longer hides the root (see
# _module_level_forbidden_aliases). This is defense-in-depth, not a kernel-level
# guarantee: an AST denylist cannot be complete.
#
# MEASURED RESIDUAL, so it is not left implied. After the lists below, these
# still reach the executed path: ``inspect``, ``operator``, ``threading``,
# ``codeop``, ``tempfile``, and ``os.makedirs``. None of them reaches a broker
# on its own — ``inspect``/``operator`` need an object you already hold,
# ``threading`` runs code that is still in this file and gets scanned if it is
# reachable, ``codeop`` yields a code object that needs the already-blocked
# ``eval``/``exec`` to run, and the last two are filesystem, not the red line.
# They are named here so the next person extends this list from evidence rather
# than from a fresh survey.
_FORBIDDEN_IMPORT_MODULES = frozenset(
    {
        "socket",
        "socketserver",
        "subprocess",
        "urllib",
        "urllib2",
        "urllib3",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "telnetlib",
        "multiprocessing",
        "ctypes",
        # Modules that resolve or execute a module BY NAME. Blocking the
        # ``src.trading`` prefix is worth nothing while any of these can fetch
        # the same module from a string, and every one of them was measured
        # ACCEPTED against the live scanner:
        #   importlib.import_module("src.trading.service")
        #   builtins.__import__("src.trading.service")
        #   sys.modules["src.trading.service"]
        #   pkgutil.resolve_name("src.trading.service:place_order")
        #   runpy.run_module("src.trading.service")
        # ``pickle``/``marshal`` belong here for the same reason: a crafted
        # payload imports and calls through ``__reduce__`` without naming the
        # module in the source at all. None has a use in a signal engine, which
        # receives a data_map and returns signals.
        "importlib",
        "builtins",
        "sys",
        "pkgutil",
        "runpy",
        "pickle",
        "marshal",
        # Process spawn and filesystem reach, alongside the subprocess entry
        # already above.
        "shutil",
        "webbrowser",
        "gc",
    }
)
# Project-internal subtrees that reach a broker. The red line is that no
# research or backtest path can arrive at a connector's ``place_order``, and
# until now that separation rested on the subprocess never being handed
# credentials rather than on the scanner refusing the import. It refuses now.
#
# These are matched on the dotted PREFIX rather than the root package, because
# the root is ``src`` — which also holds ``src.quantlib``, the finance-math
# layer strategies are explicitly meant to import (see the credit-analysis
# skill). Blocking the root would take that away to close this.
_FORBIDDEN_IMPORT_PREFIXES = (
    "src.trading",
    "src.live",
    "agent.src.trading",
    "agent.src.live",
    "trading.connectors",
    "live.sdk_order_gate",
)


def _is_forbidden_module_path(name: str) -> bool:
    """Return True when a dotted module path names a forbidden module or subtree.

    Args:
        name: Dotted module path, e.g. ``socket`` or ``src.trading.service``.

    Returns:
        True when the root package is forbidden outright, or the path falls
        inside a forbidden subtree.
    """
    if not name:
        return False
    if name.split(".")[0] in _FORBIDDEN_IMPORT_MODULES:
        return True
    return any(
        name == prefix or name.startswith(prefix + ".")
        for prefix in _FORBIDDEN_IMPORT_PREFIXES
    )
# ``os`` itself is allowed (os.path etc.), but these attributes shell out, spawn,
# or read the process environment — none has a place in a signal engine.
_FORBIDDEN_OS_ATTRS = frozenset(
    {
        "system",
        "popen",
        "popen2",
        "popen3",
        "popen4",
        "fork",
        "forkpty",
        "putenv",
        "unsetenv",
        "getenv",
        "environ",
        "environb",
        "startfile",
        # Filesystem mutation, alongside the open()/pathlib write guards. A
        # signal engine returns signals; deleting or renaming files is not part
        # of that contract, and os.remove was measured ACCEPTED.
        "remove",
        "unlink",
        "rmdir",
        "removedirs",
        "rename",
        "renames",
        "replace",
        "truncate",
        "chmod",
        "chown",
        "symlink",
        "link",
        # Low-level file descriptor writes / duplication must not reach parent IPC fds.
        "write",
        "pwrite",
        "writev",
        "pwritev",
        "dup",
        "dup2",
        "fdopen",
    }
)
# The object graph is the last structural route to a module the import checks
# refuse: ``().__class__.__mro__[1].__subclasses__()`` reaches every loaded
# class without naming one, and ``(lambda: 0).__globals__['__builtins__']``
# hands back the builtins mapping that ``_FORBIDDEN_BUILTINS`` exists to gate.
# Both were measured ACCEPTED.
#
# Only the traversal attributes are listed, not every dunder: a signal engine
# has no reason to walk ``__mro__`` or read ``__globals__``, but banning dunders
# wholesale would reject ordinary code. This does not make the sandbox complete
# — see the residual note on _FORBIDDEN_IMPORT_MODULES.
_FORBIDDEN_DUNDER_ATTRS = frozenset(
    {
        "__class__",
        "__bases__",
        "__base__",
        "__mro__",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "__func__",
        "__self__",
        "__reduce__",
        "__reduce_ex__",
        "__getattribute__",
        "__init_subclass__",
        "__subclasshook__",
    }
)
_FORBIDDEN_BUILTINS = frozenset(
    {"eval", "exec", "compile", "__import__", "globals", "locals", "vars", "breakpoint"}
)
# getattr/setattr/delattr can indirect around the attribute scanner
# (``getattr(os, "system")("id")``). We reject them ONLY when the target object
# is ``os`` or a forbidden module — keyed off the target, not the attribute
# string, so ``getattr(os, "sys" + "tem")`` is caught too. Legitimate dynamic
# access on user objects (``getattr(tech, name, None)``, ``getattr(self, x)``)
# is unaffected.
_GETATTR_INDIRECTION = frozenset({"getattr", "setattr", "delattr"})
_OPEN_WRITE_MODE_CHARS = frozenset("wax+")
_SCRUB_MSG = "is not allowed inside generated strategy code"


def _is_forbidden_os_attr(attr: str) -> bool:
    """Return whether ``os.<attr>`` shells out, spawns, execs, or reads env."""
    return attr in _FORBIDDEN_OS_ATTRS or attr.startswith(("spawn", "exec"))


def _attribute_root_name(node: ast.Attribute) -> str | None:
    """Return the leftmost ``Name`` id of an attribute chain (``a.b.c`` -> ``a``)."""
    current: ast.AST = node
    while isinstance(current, ast.Attribute):
        current = current.value
    return current.id if isinstance(current, ast.Name) else None


def _attribute_dotted_path(node: ast.Attribute) -> str | None:
    """Rebuild the dotted path of an attribute chain (``a.b.c`` -> ``a.b.c``).

    The root name alone cannot decide a forbidden-subtree check: ``src`` is
    shared by the blocked ``src.trading`` and the permitted ``src.quantlib``.

    Args:
        node: Attribute node at the end of the chain.

    Returns:
        The dotted path, or None when the chain is not rooted in a plain name
        (e.g. it starts from a call or subscript).
    """
    parts: list[str] = []
    current: ast.AST = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


def _reject_forbidden_open(node: ast.Call) -> None:
    """Reject ``open()`` used to write files or read a non-relative-literal path."""
    func = node.func
    is_builtin_open = isinstance(func, ast.Name) and func.id == "open"
    is_io_os_open = (
        isinstance(func, ast.Attribute)
        and func.attr == "open"
        and isinstance(func.value, ast.Name)
        and func.value.id in {"io", "os"}
    )
    if not (is_builtin_open or is_io_os_open):
        return

    mode_node: ast.AST | None = node.args[1] if len(node.args) >= 2 else None
    for kw in node.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if mode_node is not None:
        if not (isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str)):
            raise ValueError(f"open() with a non-literal mode {_SCRUB_MSG}")
        if any(ch in _OPEN_WRITE_MODE_CHARS for ch in mode_node.value):
            raise ValueError(f"Writing files via open(mode={mode_node.value!r}) {_SCRUB_MSG}")

    path_node = node.args[0] if node.args else None
    if not (isinstance(path_node, ast.Constant) and isinstance(path_node.value, str)):
        raise ValueError(f"open() with a non-literal path {_SCRUB_MSG}")
    path = path_node.value
    if path.startswith(("/", "~", "\\")) or ".." in path or (len(path) > 1 and path[1] == ":"):
        raise ValueError(f"open() with a non-relative path {path!r} {_SCRUB_MSG}")


def _reject_forbidden_pathlib_write(node: ast.Call) -> None:
    """Reject the pathlib spellings of a file write that ``open()`` already bars.

    ``_reject_forbidden_open`` refuses ``open(path, "w")``, but the identical
    write reaches disk through ``Path(p).write_text()``, ``.write_bytes()`` and
    ``Path(p).open("w")``, none of which that check can see — it only matches a
    bare ``open`` or ``io``/``os.open``. The guard therefore did not do the one
    thing it says it does. Measured against the live scanner,
    ``Path('/tmp/x').write_text('x')`` was ACCEPTED.

    Matching is on the method name rather than on proving the receiver is a
    ``Path``: the receiver is usually a call expression, and a signal engine
    that defines its own ``write_text`` is not a pattern worth preserving. A
    strategy is handed a data_map and returns signals; it writes nothing.

    Args:
        node: Call node on the executed path.

    Raises:
        ValueError: If the call writes to the filesystem.
    """
    func = node.func
    if not isinstance(func, ast.Attribute):
        return
    if func.attr in {"write_text", "write_bytes"}:
        raise ValueError(f"Writing files via .{func.attr}() {_SCRUB_MSG}")
    if func.attr != "open":
        return
    if isinstance(func.value, ast.Name) and func.value.id in {"io", "os"}:
        return  # module-level open(path, mode) — _reject_forbidden_open owns it
    # A BOUND ``.open()`` takes the mode first: the receiver is not an argument,
    # so the index is 0 here where the module-level form uses 1.
    mode_node: ast.AST | None = node.args[0] if node.args else None
    for kw in node.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if mode_node is None:
        return
    if not (isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str)):
        raise ValueError(f".open() with a non-literal mode {_SCRUB_MSG}")
    if any(ch in _OPEN_WRITE_MODE_CHARS for ch in mode_node.value):
        raise ValueError(f"Writing files via .open(mode={mode_node.value!r}) {_SCRUB_MSG}")


def _reject_forbidden_getattr(node: ast.Call) -> None:
    """Reject getattr/setattr/delattr indirection onto ``os`` / forbidden modules.

    Closes the documented bypass ``getattr(os, "system")("id")`` — and computed
    variants like ``getattr(os, "sys" + "tem")`` — by keying off the *target*
    object (first positional arg), not the attribute string. Dynamic access on
    ordinary user objects (``getattr(tech, name, None)``) is left untouched.
    """
    func = node.func
    if not (isinstance(func, ast.Name) and func.id in _GETATTR_INDIRECTION):
        return
    if not node.args:
        return
    target = node.args[0]
    if isinstance(target, ast.Name):
        root: str | None = target.id
    elif isinstance(target, ast.Attribute):
        root = _attribute_root_name(target)
        dotted = _attribute_dotted_path(target)
        if dotted and _is_forbidden_module_path(dotted):
            raise ValueError(f"{func.id}() indirection onto {dotted!r} {_SCRUB_MSG}")
    else:
        root = None
    if root == "os" or root in _FORBIDDEN_IMPORT_MODULES:
        raise ValueError(f"{func.id}() indirection onto {root!r} {_SCRUB_MSG}")


def _reject_forbidden_node(node: ast.AST) -> None:
    """Raise ``ValueError`` if a single AST node performs a forbidden operation."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            if _is_forbidden_module_path(alias.name):
                raise ValueError(f"Import of {alias.name!r} {_SCRUB_MSG}")
    elif isinstance(node, ast.ImportFrom):
        module = node.module or ""
        root = module.split(".")[0]
        if _is_forbidden_module_path(module):
            raise ValueError(f"Import from {node.module!r} {_SCRUB_MSG}")
        # "from src.trading import service" names the subtree in the alias,
        # not the module, so the prefix check above cannot see it.
        for alias in node.names:
            if _is_forbidden_module_path(f"{module}.{alias.name}" if module else alias.name):
                raise ValueError(f"Import of {module}.{alias.name!r} {_SCRUB_MSG}")
        if root == "os":
            for alias in node.names:
                if _is_forbidden_os_attr(alias.name):
                    raise ValueError(f"Import of os.{alias.name} {_SCRUB_MSG}")
    elif isinstance(node, ast.Attribute):
        root = _attribute_root_name(node)
        if root in _FORBIDDEN_IMPORT_MODULES:
            raise ValueError(f"Use of {root}.{node.attr} {_SCRUB_MSG}")
        dotted = _attribute_dotted_path(node)
        if dotted and _is_forbidden_module_path(dotted):
            raise ValueError(f"Use of {dotted} {_SCRUB_MSG}")
        if root == "os" and _is_forbidden_os_attr(node.attr):
            raise ValueError(f"Use of os.{node.attr} {_SCRUB_MSG}")
        if node.attr in _FORBIDDEN_DUNDER_ATTRS:
            raise ValueError(f"Object-graph traversal via .{node.attr} {_SCRUB_MSG}")
    elif isinstance(node, ast.Name):
        if node.id in _FORBIDDEN_BUILTINS:
            raise ValueError(f"Use of {node.id!r} {_SCRUB_MSG}")
    elif isinstance(node, ast.Call):
        _reject_forbidden_open(node)
        _reject_forbidden_pathlib_write(node)
        _reject_forbidden_getattr(node)


def _module_level_forbidden_aliases(tree: ast.Module) -> dict[str, str]:
    """Map module-level names that are bound to a forbidden module.

    Module-level imports are deliberately not rejected outright (see the
    ``_FORBIDDEN_IMPORT_MODULES`` comment): the shipped skill examples carry an
    unused ``import requests`` beside a helper the runner never reaches, and a
    file-wide import block would reject strategies generated from them. The
    compensating check is on the *use* along the executed path — but that check
    matches dotted chains rooted in the module's own name, so a binding that
    renames it slipped past both::

        from socket import socket as S              ->  S()
        import socket as sk                         ->  sk.socket()
        from src.trading.service import place_order ->  place_order(1)

    This recovers the binding so the use site can be judged by what the name
    actually refers to, which closes the aliasing half of the VT-001 residual
    without touching the harmless unused import.

    Args:
        tree: Parsed signal engine module.

    Returns:
        Bound name -> the dotted path it refers to, for forbidden targets only.
    """
    aliases: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            # A plain ``import socket`` needs no entry: its use is a dotted
            # chain rooted in ``socket``, which the attribute check already
            # rejects. Only a rename hides that root.
            for alias in node.names:
                if alias.asname and _is_forbidden_module_path(alias.name):
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                target = f"{module}.{alias.name}" if module else alias.name
                if (
                    _is_forbidden_module_path(module)
                    or _is_forbidden_module_path(target)
                    or (module.split(".")[0] == "os" and _is_forbidden_os_attr(alias.name))
                ):
                    aliases[alias.asname or alias.name] = target
    return aliases


def _strategy_imports(nodes):
    names = {}
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                names[item.asname or item.name] = f"{node.module}.{item.name}"
        elif isinstance(node, ast.Import):
            for item in node.names:
                root = item.name.split(".")[0]
                names[item.asname or root] = item.name if item.asname else root
    return names


_CLOCK_READS = frozenset({
    "datetime.datetime.now", "datetime.datetime.utcnow", "datetime.datetime.today",
    "datetime.date.today", "pandas.Timestamp.today", "pandas.Timestamp.now",
    "pandas.Period.now", "pandas.Timestamp.utcnow", "time.time", "time.time_ns", "time.monotonic", "time.perf_counter",
})


def _literal_index(node):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant) and type(node.operand.value) is int):
        return -node.operand.value
    return None


def _literal_item(expr):
    """Resolve only explicit constant subscripts without executing user code."""
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "get" and isinstance(expr.func.value, ast.Dict)
            and 1 <= len(expr.args) <= 2 and isinstance(expr.args[0], ast.Constant)
            and all(isinstance(k, ast.Constant) for k in expr.func.value.keys)):
        mapping = expr.func.value
        for key, value in reversed(list(zip(mapping.keys, mapping.values))):
            if key.value == expr.args[0].value:
                return value
        return expr.args[1] if len(expr.args) == 2 else ast.Constant(value=None)
    while isinstance(expr, ast.Subscript):
        obj = expr.value
        key = _literal_index(expr.slice)
        if isinstance(obj, (ast.Tuple, ast.List)) and key is not None and -len(obj.elts) <= key < len(obj.elts):
            expr = obj.elts[key]
        elif (isinstance(obj, ast.Dict) and isinstance(expr.slice, ast.Constant)
              and all(isinstance(k, ast.Constant) for k in obj.keys)):
            values = [v for k, v in zip(obj.keys, obj.values) if k.value == expr.slice.value]
            if not values:
                break
            expr = values[-1]
        else:
            break
    return expr


def _replay_path(expr, imports, texts=None):
    expr = _literal_item(expr)
    if isinstance(expr, ast.Name):
        return imports.get(expr.id, expr.id)
    if isinstance(expr, ast.Attribute):
        root = _replay_path(expr.value, imports, texts)
        return f"{root}.{expr.attr}" if root else ""
    if isinstance(expr, ast.Call):
        target = _replay_path(expr.func, imports, texts)
        if target == "getattr" and len(expr.args) >= 2:
            root = _replay_path(expr.args[0], imports, texts)
            name = _literal_text(expr.args[1], texts or {})
            return f"{root}.{name}" if root and name else ""
        for cls in ("pandas.Timestamp", "datetime.datetime", "datetime.date"):
            if target == cls or target in {cls + ".fromtimestamp", cls + ".fromisoformat"}:
                return cls
    return ""


def _literal_text(node, texts):
    node = _literal_item(node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return texts.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = [_literal_text(v.value if isinstance(v, ast.FormattedValue)
                               and v.format_spec is None and v.conversion in (-1, 115) else v, texts)
                 for v in node.values]
        if all(p is not None for p in parts) and sum(map(len, parts)) <= 4096:
            return "".join(parts)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        bounds = (node.slice.lower, node.slice.upper, node.slice.step)
        indices = [_literal_index(v) for v in bounds]
        if indices[2] != 0 and all(v is None or i is not None for v, i in zip(bounds, indices)):
            value = _literal_text(node.value, texts)
            if value is not None:
                return value[slice(*indices)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_text(node.left, texts), _literal_text(node.right, texts)
        if left is not None and right is not None and len(left) + len(right) <= 4096:
            return left + right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join":
        if len(node.args) == 1 and isinstance(node.args[0], (ast.Tuple, ast.List)):
            sep = _literal_text(node.func.value, texts)
            parts = [_literal_text(item, texts) for item in node.args[0].elts]
            if sep is not None and all(v is not None for v in parts):
                if sum(map(len, parts)) + max(len(parts) - 1, 0) * len(sep) <= 4096:
                    return sep.join(parts)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "replace" and len(node.args) == 2 and not node.keywords):
        text = _literal_text(node.func.value, texts)
        old, new = (_literal_text(arg, texts) for arg in node.args)
        if text is not None and old is not None and new is not None:
            if len(text) + text.count(old) * (len(new) - len(old)) <= 4096:
                return text.replace(old, new)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and not (node.args or node.keywords):
        transform = {"strip": str.strip, "lower": str.lower, "upper": str.upper, "casefold": str.casefold}
        text = _literal_text(node.func.value, texts)
        if text is not None and node.func.attr in transform:
            return transform[node.func.attr](text)
    return None


def _clock_inputs(node, texts, clock_names):
    """Distinguish explicit wall-clock tokens from time-only strings."""
    node = _literal_item(node)
    if isinstance(node, ast.Name):
        yield from clock_names.get(node.id, ())
    text = (_literal_text(node, texts) or "").strip().lower()
    if text in {"now", "today"}:
        yield "clock"
    elif re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[ap]m)?\s*(?:z|utc|gmt|[+-]\d{2}:?\d{2})?", text):
        # Without an explicit format pandas supplies today's date.
        yield "time_only"
    children = ()
    if isinstance(node, ast.IfExp):
        children = (node.body, node.orelse)
    elif isinstance(node, ast.Starred):
        children = (node.value,)
    elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        children = node.elts
    elif isinstance(node, ast.Dict):
        children = node.values
    elif isinstance(node, ast.Subscript):
        container = node.value
        if isinstance(container, ast.Attribute) and container.attr in {"iloc", "iat", "loc", "at"}:
            container = container.value
        children = (container,)
    elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
        kind = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        if isinstance(node.func, ast.Attribute) and kind in {"to_list", "tolist", "to_numpy"}:
            children = (node.func.value,)
        elif kind in {"array", "asarray", "Series", "Index"}:
            children = [*node.args[:1], *(kw.value for kw in node.keywords if kw.arg in {"object", "a", "data"})]
    for child in children:
        yield from _clock_inputs(child, texts, clock_names)


def _missing_seed(node, nulls, imports):
    node = _literal_item(node)
    # Only resolve positional access on a literal Series. A label lookup or
    # unknown container could have different semantics.
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)
            and node.value.attr in {"iat", "iloc"} and isinstance(node.value.value, ast.Call)):
        source = node.value.value
        if _replay_path(source.func, imports) == "pandas.Series":
            items = source.args[0] if source.args else next(
                (kw.value for kw in source.keywords if kw.arg == "data"), None
            )
            if isinstance(items, (ast.List, ast.Tuple)):
                node = _literal_item(ast.Subscript(value=items, slice=node.slice, ctx=ast.Load()))
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.Or):
            return _missing_seed(node.values[-1], nulls, imports)
        return any(_missing_seed(v, nulls, imports) for v in node.values)
    if isinstance(node, ast.IfExp):
        return any(_missing_seed(v, nulls, imports) for v in (node.body, node.orelse))
    if isinstance(node, ast.Starred):
        args = node.value
        return (not isinstance(args, (ast.List, ast.Tuple)) or not args.elts
                or _missing_seed(args.elts[0], nulls, imports))
    return (node is None or isinstance(node, ast.Constant) and node.value is None
            or isinstance(node, ast.Name) and node.id in nulls)


def _process_hash(node, imports, texts):
    # Hashing a symbol or tuple of strings is reproducible with CHILD_ENV.
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(_process_hash(item, imports, texts) for item in node.elts)
    if isinstance(node, ast.Call):
        target = _replay_path(node.func, imports)
        if target == "object":
            return True
        return (target in {"float", "numpy.float16", "numpy.float32", "numpy.float64"} and bool(node.args)
                and (_literal_text(node.args[0], texts) or "").strip().lower().lstrip("+-") == "nan")
    return _replay_path(node, imports) in {"self", "numpy.nan", "math.nan"}


def _is_datetime_dtype(dtype, imports, texts):
    return (_replay_path(dtype, imports) == "numpy.datetime64"
            or (_literal_text(dtype, texts) or "").startswith(("datetime64", "M8")))


def _check_replay_input(call, imports, texts, clock_names, nulls):
    from backtest.strategy_replay import SKLEARN_IMPORTS

    func = call.func
    path = _replay_path(func, imports, texts)
    method = func.attr if isinstance(func, ast.Attribute) else path.rsplit(".", 1)[-1]
    if (isinstance(func, ast.Attribute) and method in {"sample", "rvs"}
            or path.startswith(("scipy.", "pandas.")) and method in {"sample", "rvs"}
            or path in SKLEARN_IMPORTS and method != "StandardScaler"):
        seed = next((kw.value for kw in call.keywords if kw.arg == "random_state"), None)
        if method == "sample" and len(call.args) > 4:
            seed = call.args[4]
        if _missing_seed(seed, nulls, imports):
            raise ValueError(f"Strategy uses ambient randomness. Supply random_state to {method}.")
    if method == "astype" and isinstance(func, ast.Attribute):
        dtype = call.args[0] if call.args else next((kw.value for kw in call.keywords if kw.arg == "dtype"), None)
        if (_is_datetime_dtype(dtype, imports, texts) and any(_clock_inputs(func.value, texts, clock_names))):
            raise ValueError("Strategy reads the wall clock. Use the last completed bar timestamp.")
    if not path:
        return
    if path in {"setattr", "delattr"} and call.args:
        _check_shared_setting(_replay_path(call.args[0], imports, texts))
    if path == "id" or (path == "hash" and call.args and _process_hash(call.args[0], imports, texts)):
        raise ValueError("Strategy uses process identity. Use a stable symbol or a fixed seed.")
    datetime_array = False
    if path in {"numpy.array", "numpy.asarray"}:
        dtype = next((kw.value for kw in call.keywords if kw.arg == "dtype"), None)
        if len(call.args) > 1:
            dtype = call.args[1]
        datetime_array = _is_datetime_dtype(dtype, imports, texts)
    # An explicit strptime format gives omitted fields a fixed default.
    fixed_format = path == "pandas.to_datetime" and any(
        kw.arg == "format" and "%" in (_literal_text(kw.value, texts) or "") for kw in call.keywords
    )
    if path in _CLOCK_READS or ((datetime_array or path in {
        "pandas.Timestamp", "pandas.to_datetime", "pandas.DatetimeIndex", "numpy.datetime64",
        "pandas.date_range", "pandas.bdate_range",
    }) and any(kind == "clock" or not fixed_format for arg in [
        *call.args[:2], *(kw.value for kw in call.keywords if kw.arg in {None, "arg", "data", "start", "end", "ts_input", "object", "a"}),
    ] for kind in _clock_inputs(arg, texts, clock_names))):
        raise ValueError("Strategy reads the wall clock. Use the last completed bar timestamp.")
    if path in {
        "numpy.seterr", "numpy.seterrcall", "numpy.set_printoptions",
        "pandas.set_option", "pandas.reset_option",
    }:
        raise ValueError("Strategy changes global settings. Use a scoped context manager inside the decision.")
    if path.startswith(("random.", "numpy.random.")):
        if path in {"random.Random", "numpy.random.default_rng", "numpy.random.RandomState"}:
            seed = call.args[0] if call.args else next(
                (kw.value for kw in call.keywords if kw.arg in {"seed", "x"}), None
            )
            if not _missing_seed(seed, nulls, imports):
                return
        raise ValueError("Strategy uses ambient randomness. Use a local generator with an explicit seed.")
    if path.startswith("pandas.read_") or path in {"numpy.load", "numpy.loadtxt", "numpy.genfromtxt"}:
        source = call.args[0] if call.args else next(
            (kw.value for kw in call.keywords if kw.arg in {"filepath_or_buffer", "path", "file", "fname",
                                                           "path_or_buf", "io", "url"}), None
        )
        if (_literal_text(source, texts) is not None or isinstance(source, (ast.Constant, ast.JoinedStr))) and not (
            isinstance(source, ast.Constant) and source.value is None
        ):
            raise ValueError("Strategy reads an external dataset. Supply versioned history through data_map.")


def _check_shared_setting(path):
    shared = ("pandas.options", "decimal.DefaultContext", "decimal.BasicContext", "decimal.ExtendedContext")
    if any(path == name or path.startswith(name + ".") for name in shared):
        raise ValueError("Strategy changes global settings. Use a scoped context manager inside the decision.")


def _scan_runtime_reachable(tree: ast.Module) -> None:
    """Reject forbidden ops in ``SignalEngine`` methods + their transitive callees.

    Entry points are every method defined directly on the ``SignalEngine`` class.
    From there, any bare-name call that resolves to a module-level function is
    followed and scanned too, so a payload hidden in a helper that ``generate()``
    calls is still caught. Module-level functions never reached from a
    ``SignalEngine`` method (standalone data-fetch helpers, ``__main__`` demos)
    are intentionally left unscanned.
    """
    engine_cls = next(
        (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SignalEngine"),
        None,
    )
    if engine_cls is None:
        return

    # Constructors, static methods and aliases can reach module classes
    # without a bare function call. Follow references, including callbacks.
    module_helpers = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    worklist: list[ast.AST] = [
        m for m in engine_cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    methods = {m.name: m for m in worklist}
    aliases = _module_level_forbidden_aliases(tree)
    imports = _strategy_imports(tree.body)
    # Propagate explicit nulls across direct helper calls, including nested
    # forwarding. Rescan only when a new parameter becomes nullable so a
    # recursive helper terminates and call order cannot hide an unseeded draw.
    nullable: dict[int, set[str]] = {}
    visited: set[int] = set()
    while worklist:
        fn = worklist.pop()
        if id(fn) in visited:
            continue
        visited.add(id(fn))
        local = imports | _strategy_imports(ast.walk(fn))
        texts, clock_names, nulls = {}, {}, nullable.get(id(fn), set()).copy()

        def bind(stmt):
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or stmt.value is None:
                return
            value = stmt.value
            path = _replay_path(value, local, texts)
            text = _literal_text(value, texts)
            clock = set(_clock_inputs(value, texts, clock_names))
            null = _missing_seed(value, nulls, local)
            for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                if isinstance(target, ast.Name):
                    if path:
                        local[target.id] = path
                    texts[target.id] = text
                    if clock:
                        clock_names.setdefault(target.id, set()).update(clock)
                    if null:
                        nulls.add(target.id)

        for stmt in tree.body:
            bind(stmt)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            params = fn.args
            positional = params.posonlyargs + params.args
            for arg, default in [
                *zip(reversed(positional), reversed(params.defaults)),
                *zip(params.kwonlyargs, params.kw_defaults),
            ]:
                if default is not None:
                    bind(ast.Assign(targets=[ast.Name(id=arg.arg)], value=default))
        # Walk expressions before later reassignments can hide the values
        # supplied at a call site. Keep potential clock/null inputs across branches.
        for node in sorted(ast.walk(fn), key=lambda n: getattr(n, "lineno", 0)):
            bind(node)
            _reject_forbidden_node(node)
            if isinstance(node, ast.Name) and node.id in {"__file__", "__cached__"}:
                raise ValueError("Strategy uses a process-specific path. Use the supplied history.")
            if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                target = node.value if isinstance(node, ast.Subscript) else node
                _check_shared_setting(_replay_path(target, local, texts))
            if isinstance(node, (ast.Attribute, ast.Call)) and _replay_path(node, local, texts) in _CLOCK_READS:
                raise ValueError("Strategy reads the wall clock. Use the last completed bar timestamp.")
            if isinstance(node, ast.Call):
                _check_replay_input(node, local, texts, clock_names, nulls)
                path = _replay_path(node.func, local, texts)
                bound = path.startswith("self.")
                if bound:
                    helper = methods.get(path.removeprefix("self."))
                elif isinstance(node.func, ast.Lambda):
                    helper = node.func
                else:
                    helper = module_helpers.get(path)
                if isinstance(helper, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    positional = helper.args.posonlyargs + helper.args.args
                    if bound:
                        positional = positional[1:]
                    args = []
                    for arg in node.args:
                        if isinstance(arg, ast.Starred):
                            if not isinstance(arg.value, (ast.Tuple, ast.List)):
                                break
                            args.extend(arg.value.elts)
                        else:
                            args.append(arg)
                    supplied = [(p.arg, arg) for p, arg in zip(positional, args)]
                    supplied.extend((kw.arg, kw.value) for kw in node.keywords if kw.arg)
                    pending = {name for name, value in supplied if _missing_seed(value, nulls, local)}
                    known = nullable.setdefault(id(helper), set())
                    if pending - known:
                        known.update(pending)
                        visited.discard(id(helper))
                        worklist.append(helper)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                raise ValueError("Strategy state cannot depend on earlier invocations. Use the supplied history.")
            if isinstance(node, ast.Name) and node.id in aliases:
                raise ValueError(
                    f"Use of {node.id!r}, bound at module level to "
                    f"{aliases[node.id]!r}, {_SCRUB_MSG}"
                )
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                target = module_helpers.get(_replay_path(node, local))
                if target is not None:
                    worklist.append(target)


def _validate_signal_engine_source(file_path: Path) -> ast.Module:
    """Reject import-time executable statements before loading signal_engine.py."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except SyntaxError as exc:
        raise ValueError(f"Invalid signal_engine.py syntax: {exc}") from exc

    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "signal_engine":
            raise ValueError(
                "Circular import: 'from signal_engine import ...' imports the file from itself. "
                "Remove this import — SignalEngine is defined in this same file."
            )
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _validate_function_def(node)
            continue
        if isinstance(node, ast.ClassDef):
            _validate_class_body(node)
            continue
        if _is_safe_constant_assignment(node):
            continue
        raise ValueError(
            f"Executable top-level statement {type(node).__name__} is not allowed"
        )

    # Deep pass: the structural loop above only guards import-time execution;
    # this walks the code that runs on SignalEngine().generate() (VT-001).
    _scan_runtime_reachable(tree)
    return tree


def _validate_signal_engine_class(engine_cls) -> None:
    """Pre-flight check: SignalEngine can be instantiated with no args and has generate()."""
    sig = inspect.signature(engine_cls.__init__)
    required = [
        p.name for p in sig.parameters.values()
        if p.name != "self" and p.default is inspect.Parameter.empty
        and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    if required:
        raise ValueError(
            f"SignalEngine.__init__() has required arguments {required}. "
            "All parameters must have default values so the runner can call SignalEngine()."
        )
    if not callable(getattr(engine_cls, "generate", None)):
        raise ValueError(
            "SignalEngine must have a callable 'generate' method. "
            "Expected: def generate(self, data_map: Dict[str, pd.DataFrame]) -> Dict[str, pd.Series]"
        )


# --- Market detection ---
# Symbol-classification helpers imported from ``_market_hooks`` also serve
# callers that still import them from this module.

# Back-compat: market type -> legacy source name (for engine selection & metrics)
_MARKET_TO_SOURCE = {
    "a_share": "tushare",
    "us_equity": "yfinance",
    "hk_equity": "yfinance",
    "india_equity": "yahoo",
    "kr_equity": "pykrx",
    "ca_equity": "yahoo",
    "ar_equity": "yahoo",
    "br_equity": "yahoo",
    "uk_equity": "yahoo",
    "vietnam_equity": "yahoo",
    "taiwan_equity": "yahoo",
    "europe_equity": "yahoo",
    "crypto": "okx",
    "futures": "tushare",
    "fund": "tushare",
    "macro": "akshare",
    "forex": "akshare",
    "index": "yahoo",
}


def _detect_source(code: str) -> str:
    """Infer a source label only when loader provenance was not recorded.

    Args:
        code: Ticker / symbol string.

    Returns:
        Source name (tushare/okx/yfinance/akshare).
    """
    market = _detect_market(code)
    return _MARKET_TO_SOURCE.get(market, "tushare")


def _group_codes_by_market(codes: List[str]) -> Dict[str, List[str]]:
    """Group symbols by detected market type.

    Args:
        codes: List of symbol strings.

    Returns:
        Mapping market_type -> list of codes.
    """
    groups: Dict[str, List[str]] = {}
    for code in codes:
        market = _detect_market(code)
        groups.setdefault(market, []).append(code)
    return groups


def _group_codes_by_source(codes: List[str]) -> Dict[str, List[str]]:
    """Group symbols by inferred source (back-compat).

    Args:
        codes: List of symbol strings.

    Returns:
        Mapping source -> list of codes.
    """
    groups: Dict[str, List[str]] = {}
    for code in codes:
        src = _detect_source(code)
        groups.setdefault(src, []).append(code)
    return groups


def _get_loader(source: str):
    """Return a DataLoader class for a source name, with fallback.

    Args:
        source: Source name (tushare/okx/yfinance/akshare/ccxt).

    Returns:
        DataLoader class.
    """
    return get_loader_cls_with_fallback(source)


def _normalize_codes(codes: List[str], source: str) -> List[str]:
    """Normalize symbol strings for a source.

    Args:
        codes: Raw code list.
        source: Data source.

    Returns:
        Normalized codes.
    """
    if source in ("okx", "ccxt"):
        return [c.replace("/", "-").upper() for c in codes]
    return codes


def _restore_original_codes(
    data_map: dict,
    original_codes: List[str],
    normalized_codes: List[str],
) -> dict:
    """Map provider-normalized result keys back to requested symbols."""
    aliases = dict(zip(normalized_codes, original_codes))
    return {aliases.get(code, code): frame for code, frame in data_map.items()}


def _columns_required_from_factor_spec(spec: Any) -> list[str]:
    """Extract ``columns_required`` from supported factor spec shapes.

    Args:
        spec: Factor metadata as a dict, an Alpha-like object with ``meta``, an
            object with ``columns_required``, or a raw string alpha id.

    Returns:
        Declared panel columns, or an empty list when the shape has none.
    """
    if isinstance(spec, dict):
        meta = spec.get("meta")
        if isinstance(meta, dict):
            return [str(c) for c in meta.get("columns_required", [])]
        return [str(c) for c in spec.get("columns_required", [])]
    meta = getattr(spec, "meta", None)
    if isinstance(meta, dict):
        return [str(c) for c in meta.get("columns_required", [])]
    columns = getattr(spec, "columns_required", None)
    if columns is not None:
        return [str(c) for c in columns]
    return []


def _selected_factor_specs(config: dict) -> list[Any]:
    """Return selected factor metadata configured for the run.

    The current runner has no dedicated factor-zoo execution path, so this
    accepts the shapes used by callers that already know factor metadata
    (``selected_factors``/``factors``/``alpha_metas``) and alpha-id lists that
    can be resolved through the registry.

    Args:
        config: Backtest config.

    Returns:
        Factor specs or metadata dictionaries.
    """
    specs: list[Any] = []
    for key in ("selected_factors", "factors", "alpha_metas"):
        raw = config.get(key)
        if isinstance(raw, list):
            specs.extend(raw)
        elif raw:
            specs.append(raw)

    alpha_ids: list[str] = []
    for key in ("alpha_ids", "factor_ids", "alphas"):
        raw = config.get(key)
        if raw is None:
            continue
        if isinstance(raw, str):
            alpha_ids.append(raw)
        else:
            alpha_ids.extend(str(item) for item in raw)

    if alpha_ids:
        from src.factors.registry import get_default_registry

        registry = get_default_registry()
        for alpha_id in alpha_ids:
            try:
                specs.append(registry.get(alpha_id).meta)
            except KeyError:
                logger.warning("selected alpha_id %r is not registered; skipping", alpha_id)
    return specs


def _prefixed_columns_required(selected_factors: Iterable[Any], prefix: str) -> list[str]:
    """Collect requested factor input columns with a provider prefix.

    Args:
        selected_factors: Factor metadata/spec objects.
        prefix: Required column prefix, such as ``fund:`` or ``val:``.

    Returns:
        Stable, de-duplicated column names.
    """
    seen: set[str] = set()
    out: list[str] = []
    for spec in selected_factors:
        for column in _columns_required_from_factor_spec(spec):
            if not column.startswith(prefix) or column in seen:
                continue
            seen.add(column)
            out.append(column)
    return out


def _build_price_panel(data_map: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Convert ``code -> OHLCV frame`` rows into the factor panel shape.

    Args:
        data_map: Backtest loader output.

    Returns:
        ``column -> dates x symbols`` panel for price columns present in the
        data map.
    """
    panel: dict[str, pd.DataFrame] = {}
    for column in _PRICE_PANEL_COLUMNS:
        series_by_symbol = {
            symbol: frame[column]
            for symbol, frame in data_map.items()
            if column in frame.columns
        }
        if series_by_symbol:
            panel[column] = pd.DataFrame(series_by_symbol)
    return panel


def _nan_fundamental_frame(
    index: pd.DatetimeIndex,
    symbols: list[str],
) -> pd.DataFrame:
    """Build an all-NaN fundamental panel frame."""
    return pd.DataFrame(float("nan"), index=index, columns=symbols)


def _inject_fundamental_panel(
    panel: dict[str, pd.DataFrame],
    *,
    symbols: list[str],
    fund_columns: Iterable[str],
    start: str,
    end: str,
    freq: str = "ttm",
    pit: bool = True,
    source: str = "auto",
    index: pd.DatetimeIndex | None = None,
) -> dict[str, pd.DataFrame]:
    """Inject required fundamental fields into a factor panel.

    Args:
        panel: Existing factor panel keyed by column name.
        symbols: Symbols to load.
        fund_columns: Requested ``fund:*`` columns.
        start: Start date string.
        end: End date string.
        freq: Fundamental frequency. Defaults to ``ttm``.
        pit: Whether point-in-time loading is enforced.
        source: Fundamental data source route.
        index: Optional price index to align to. Defaults to ``panel["close"]``.

    Returns:
        The same panel dictionary with ``fund:<field>`` frames added.
    """
    fields = [column[len(_FUND_PREFIX):] for column in fund_columns if column.startswith(_FUND_PREFIX)]
    fields = list(dict.fromkeys(fields))
    if not fields:
        return panel

    price_index = index
    if price_index is None:
        close = panel.get("close")
        price_index = close.index if close is not None else pd.DatetimeIndex([])

    try:
        from backtest.loaders.fundamentals_loader import load_fundamental_panel

        loaded = load_fundamental_panel(
            symbols=symbols,
            fields=fields,
            start=start,
            end=end,
            freq=freq,
            pit=pit,
            source=source,
            index=price_index,
        )
    except Exception as exc:  # noqa: BLE001 - data-source failure must not kill backtest
        logger.warning(
            "fundamental panel load failed for fields=%s symbols=%s: %s; injecting NaN frames",
            fields,
            symbols,
            exc,
            exc_info=True,
        )
        loaded = {}

    for field in fields:
        frame = loaded.get(field)
        if not isinstance(frame, pd.DataFrame):
            frame = _nan_fundamental_frame(price_index, symbols)
        else:
            frame = frame.reindex(index=price_index, columns=symbols)
        panel[f"{_FUND_PREFIX}{field}"] = frame
    return panel


def _inject_valuation_panel(
    panel: dict[str, pd.DataFrame],
    *,
    symbols: list[str],
    val_columns: Iterable[str],
    start: str,
    end: str,
    index: pd.DatetimeIndex | None = None,
) -> dict[str, pd.DataFrame]:
    """Inject required ``val:*`` daily valuation fields into a factor panel.

    Source is tushare ``daily_basic`` (CN A-share only): daily market data
    keyed by ``trade_date``, so PIT-safe by construction — no filing lag.
    Non-CN symbols and missing dates stay NaN; nothing is fabricated, and
    factors declaring ``val:`` columns SkipAlpha or NaN-out naturally where
    there is no CN supply.

    Args:
        panel: Existing factor panel keyed by column name.
        symbols: Symbols to load.
        val_columns: Requested ``val:*`` columns.
        start: Start date string.
        end: End date string.
        index: Optional price index to align to. Defaults to ``panel["close"]``.

    Returns:
        The same panel dictionary with ``val:<field>`` frames added.

    Raises:
        ValueError: If a declared ``val:`` field is outside the daily_basic
            whitelist (pe, pe_ttm, pb, ps_ttm, dv_ttm).
    """
    fields = [column[len(_VAL_PREFIX):] for column in val_columns if column.startswith(_VAL_PREFIX)]
    fields = list(dict.fromkeys(fields))
    if not fields:
        return panel

    from backtest.loaders.valuation_loader import (
        load_valuation_panel,
        validate_valuation_fields,
    )

    # Whitelist rejection is a caller-fixable contract error, so it must
    # propagate rather than degrade into NaN frames like a provider outage.
    fields = validate_valuation_fields(fields)

    price_index = index
    if price_index is None:
        close = panel.get("close")
        price_index = close.index if close is not None else pd.DatetimeIndex([])

    try:
        loaded = load_valuation_panel(
            symbols=symbols,
            fields=fields,
            start=start,
            end=end,
            index=price_index,
        )
    except Exception as exc:  # noqa: BLE001 - data-source failure must not kill backtest
        logger.warning(
            "valuation panel load failed for fields=%s symbols=%s: %s; injecting NaN frames",
            fields,
            symbols,
            exc,
            exc_info=True,
        )
        loaded = {}

    for field in fields:
        frame = loaded.get(field)
        if not isinstance(frame, pd.DataFrame):
            frame = _nan_fundamental_frame(price_index, symbols)
        else:
            frame = frame.reindex(index=price_index, columns=symbols)
        panel[f"{_VAL_PREFIX}{field}"] = frame
    return panel


def _project_panel_fields_to_data_map(
    data_map: dict[str, pd.DataFrame],
    panel: dict[str, pd.DataFrame],
    fund_columns: Iterable[str],
) -> dict[str, pd.DataFrame]:
    """Copy injected panel fields back to per-symbol backtest frames."""
    out = {symbol: frame.copy() for symbol, frame in data_map.items()}
    for column in fund_columns:
        frame = panel.get(column)
        if frame is None:
            continue
        for symbol, symbol_frame in out.items():
            if symbol in frame.columns:
                symbol_frame[column] = frame[symbol].reindex(symbol_frame.index)
            else:
                symbol_frame[column] = float("nan")
    return out


def _maybe_inject_fundamentals_for_factor_panel(
    data_map: dict[str, pd.DataFrame],
    config: dict,
) -> dict[str, pd.DataFrame]:
    """Inject ``fund:*``/``val:*`` factor dependencies when selected factors request them."""
    selected_factors = _selected_factor_specs(config)
    fund_columns = _prefixed_columns_required(selected_factors, _FUND_PREFIX)
    val_columns = _prefixed_columns_required(selected_factors, _VAL_PREFIX)
    if not fund_columns and not val_columns:
        return data_map

    panel = _build_price_panel(data_map)
    close = panel.get("close")
    price_index = close.index if close is not None else pd.DatetimeIndex([])
    symbols = list(data_map)
    if fund_columns:
        _inject_fundamental_panel(
            panel,
            symbols=symbols,
            fund_columns=fund_columns,
            start=config.get("start_date", ""),
            end=config.get("end_date", ""),
            freq="ttm",
            pit=True,
            source="auto",
            index=price_index,
        )
    if val_columns:
        _inject_valuation_panel(
            panel,
            symbols=symbols,
            val_columns=val_columns,
            start=config.get("start_date", ""),
            end=config.get("end_date", ""),
            index=price_index,
        )
    return _project_panel_fields_to_data_map(
        data_map, panel, [*fund_columns, *val_columns]
    )


# --- Main entry ---

_KNOWN_CONFIG_KEYS: frozenset | None = None


def _ast_config_keys(path: Path) -> set:
    """Collect string literals read off the backtest config dict in a module.

    Matches ``config.get("key")``, ``config["key"]`` and the same two forms on
    ``self.config``. Anything more dynamic is out of scope for this lint: it
    only feeds a warning, never a rejection.
    """
    keys = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr != "get" or not node.args:
                continue
            owner = node.func.value
            owner_is_config = (isinstance(owner, ast.Name) and owner.id == "config") or (
                isinstance(owner, ast.Attribute) and owner.attr == "config"
            )
            if owner_is_config and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                keys.add(node.args[0].value)
        elif isinstance(node, ast.Subscript):
            owner = node.value
            owner_is_config = (isinstance(owner, ast.Name) and owner.id == "config") or (
                isinstance(owner, ast.Attribute) and owner.attr == "config"
            )
            sub = node.slice
            if owner_is_config and isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                keys.add(sub.value)
    return keys


def _known_config_keys() -> frozenset:
    """Config keys understood anywhere on the backtest path: schema fields plus
    whatever the engines, market hooks and loaders actually read."""
    global _KNOWN_CONFIG_KEYS
    if _KNOWN_CONFIG_KEYS is None:
        known = set(BacktestConfigSchema.model_fields)
        engines_dir = Path(__file__).parent / "engines"
        loaders_dir = Path(__file__).parent / "loaders"
        modules = (
            sorted(Path(__file__).parent.glob("*.py"))
            + sorted(engines_dir.glob("*.py"))
            + sorted(loaders_dir.glob("*.py"))
        )
        for module in modules:
            known |= _ast_config_keys(module)
        _KNOWN_CONFIG_KEYS = frozenset(known)
    return _KNOWN_CONFIG_KEYS


def _cash_fee_keys(config: dict) -> set[str]:
    """Mirror the market-specific schedule read dynamically by Paper binding."""
    recipe = config.get("alpha_portfolio", config)
    if not isinstance(recipe, dict) or not recipe.get("codes"):
        return set()
    from src.paper.fees import schedule_defaults
    from src.paper.prices import normalize

    try:
        if config.get("cash_execution"):
            _, market = normalize(strip_local_prefix(recipe["codes"][0]))
            return set(schedule_defaults("engine", market))
        if any(matched_market(c) == "us_equity" for c in recipe["codes"]):
            return set(schedule_defaults("engine", "us"))
        return set()
    except (KeyError, TypeError, ValueError, AttributeError):
        # Malformed recipes are rejected by the portfolio validator.
        return set()


def _unrecognized_config_keys(config: dict) -> list[str]:
    """Config keys nothing on the path reads (misspellings included).

    ``BacktestConfigSchema`` allows extras so engine-specific keys flow
    through; the cost is that a misspelled key (``initial_capital`` for
    ``initial_cash``) is silently dropped and the run proceeds on defaults.
    Underscore-prefixed keys are runner internals, not user input.
    """
    known = _known_config_keys() | _cash_fee_keys(config)
    return sorted(k for k in config if not k.startswith("_") and k not in known)


def _unrecognized_config_warning(config: dict) -> str | None:
    import difflib

    unknown = _unrecognized_config_keys(config)
    if not unknown:
        return None
    known = sorted(_known_config_keys() | _cash_fee_keys(config))
    parts = []
    for key in unknown:
        guesses = difflib.get_close_matches(key, known, n=2, cutoff=0.6)
        hint = f" (did you mean {', or '.join(repr(g) for g in guesses)}?)" if guesses else ""
        parts.append(f"{key!r}{hint}")
    return (
        "Unrecognized config keys were silently ignored: "
        + "; ".join(parts)
        + ". The run proceeded on defaults for anything they were meant to set."
    )


@lru_cache(maxsize=1)
def _engine_specific_config_keys() -> frozenset[str]:
    """Keys read by engines, excluding keys with shared runner/loader readers."""
    root = Path(__file__).parent
    shared = set(BacktestConfigSchema.model_fields)
    for path in [*root.glob("*.py"), *(root / "loaders").glob("*.py")]:
        shared.update(_ast_config_keys(path))
    # These helpers support several market engines, including delegated rules.
    shared.update(_ast_config_keys(root / "engines" / "_market_hooks.py"))
    engine_keys = set()
    for path in (root / "engines").glob("*.py"):
        engine_keys.update(_ast_config_keys(path))
    return frozenset(engine_keys - shared)


def _unused_engine_config_warning(config: dict, engine: Any) -> str | None:
    """Warn about known engine-only keys with no reader in the selected rules."""
    selected = _cash_fee_keys(config)
    pending = [engine]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        pending.extend(getattr(current, "_rule_engines", {}).values())
        for cls in type(current).__mro__:
            if cls.__module__.startswith("backtest.engines."):
                path = inspect.getsourcefile(cls)
                if path:
                    selected.update(_ast_config_keys(Path(path)))
    unused = sorted(set(config) & (_engine_specific_config_keys() - selected))
    if not unused:
        return None
    return (
        f"Config keys unused by selected {type(engine).__name__}: "
        + ", ".join(repr(key) for key in unused)
        + ". These settings do not affect this engine; its defaults still apply."
    )


def main(run_dir: Path, progress_token: str | None = None, *, history_snapshot: Path | None = None) -> None:
    """Load config, fetch data, run the selected backtest engine.

    With ``source="auto"``, routes each code through the appropriate loader.

    Args:
        history_snapshot: Host-prepared input for a selected download, if supplied.
        progress_token: Optional invocation identifier for a temporary progress file.
        run_dir: Run directory containing ``config.json`` and ``code/signal_engine.py``.
            The path is validated against the allowed run roots
            (``VIBE_TRADING_ALLOWED_RUN_ROOTS`` plus the defaults) before any
            file is read so an arbitrary filesystem location cannot be used
            to source ``code/signal_engine.py``.

    Raises:
        ValueError: If strategy parameters do not match the signal engine constructor.
        SystemExit: If configuration, paths, strategy loading or data fetching fail validation.
    """
    # Loading `.env` belongs to the process that RUNS a backtest, not to
    # importing this module. At import time it ran during pytest collection --
    # before the per-test os.environ snapshot exists -- so a developer's own
    # LANGCHAIN_MODEL_NAME leaked into every later test and could not be undone
    # by any fixture, which is how seven redaction tests failed locally while
    # CI (with no .env checked out) stayed green.
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    # Guard the CLI entry point with the same root whitelist the MCP
    # ``backtest`` tool already uses (src/tools/backtest_tool.py:23). Without
    # this, ``python -m backtest.runner /tmp/attacker_path`` would happily
    # import ``signal_engine.py`` from anywhere on disk; the AST scrubber
    # below blocks executable top-level statements but a method body still
    # runs on instantiation. See ``safe_run_dir`` for the policy.
    from src.config.accessor import get_env_config
    from src.tools.path_utils import safe_run_dir

    roots = FileRoots.from_config(get_env_config().api)
    try:
        run_dir = safe_run_dir(str(run_dir), roots=roots)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)

    config_path = run_dir / "config.json"
    if not config_path.exists():
        print(json.dumps({"error": "config.json not found"}))
        sys.exit(1)

    raw_config = json.loads(config_path.read_text(encoding="utf-8"))

    # Validate config schema
    try:
        BacktestConfigSchema(**raw_config)
        if "history_job_id" in raw_config:
            if history_snapshot is None:
                from src.data_gateway.history_backtest import freeze_history

                history_snapshot = freeze_history(raw_config, run_dir)
            raw_config["frozen_data_manifest"] = str(history_snapshot)
        elif history_snapshot is not None:
            raise ValueError("history selection changed before execution")
    except Exception as exc:
        errors = str(exc)
        print(json.dumps({"error": f"Invalid config: {errors}"}))
        sys.exit(1)

    config = raw_config
    if keys_warning := _unrecognized_config_warning(config):
        config["_run_card_unrecognized_config_warning"] = keys_warning

    # Load signal engine
    signal_path = run_dir / "code" / "signal_engine.py"
    if not signal_path.exists():
        print(json.dumps({"error": "code/signal_engine.py not found"}))
        sys.exit(1)

    if config.get("frozen_data_manifest") and not config.get("alpha_portfolio"):
        # Keep the trial's full on-disk snapshot away from the strategy
        # module's adjacent files. Only the price loader needs that snapshot.
        from tempfile import TemporaryDirectory

        with TemporaryDirectory(prefix="daily-signal-") as folder:
            isolated = Path(folder) / "code" / "signal_engine.py"
            isolated.parent.mkdir()
            isolated.write_bytes(signal_path.read_bytes())
            _run_signal_module(config, run_dir, roots, isolated, progress_token)
    else:
        _run_signal_module(config, run_dir, roots, signal_path, progress_token)


def _run_signal_module(config, run_dir, roots, signal_path, progress_token=None):
    try:
        if "cash_execution" in config and "alpha_portfolio" not in config:
            from backtest.paper_replay import prepare_python_cash

            prepare_python_cash(config, signal_path.read_text(encoding="utf-8"))
        if config.get("engine", "daily") == "daily":
            from backtest.signal_timing import validate_signal_timing

            validate_signal_timing(signal_path, config.get("intentional_signal_delay_bars", 0))
        signal_module = _load_module_from_file(signal_path, "signal_engine")
    except ValueError as exc:
        # Source-level AST validation (circular self-import, unsafe imports,
        # decorators, top-level statements) raises ValueError. Surface it as a
        # clean JSON envelope instead of a raw traceback so the agent gets an
        # actionable message.
        print(json.dumps({"error": f"SignalEngine source error: {exc}"}))
        sys.exit(1)
    engine_cls = getattr(signal_module, "SignalEngine", None)
    if engine_cls is None:
        print(json.dumps({"error": "SignalEngine class not found in signal_engine.py"}))
        sys.exit(1)

    try:
        _validate_signal_engine_class(engine_cls)
    except ValueError as exc:
        print(json.dumps({"error": f"SignalEngine interface error: {exc}"}))
        sys.exit(1)

    def make_signal():
        parameters = config.get("signal_parameters", {})
        try:
            inspect.signature(engine_cls).bind(**parameters)
        except TypeError as exc:
            raise ValueError(f"SignalEngine parameters do not match its constructor: {exc}") from exc
        fresh = getattr(signal_module, "_fresh_strategy_module", None)
        if fresh is None or config.get("alpha_portfolio"):
            return engine_cls(**copy.deepcopy(parameters))
        from backtest.strategy_replay import strategy_inputs

        with strategy_inputs():
            prototype = engine_cls(**copy.deepcopy(parameters))
        from backtest.signal_timing import ReplayStrategy

        return ReplayStrategy(
            prototype,
            lambda: fresh().SignalEngine(**copy.deepcopy(parameters)),
            require_all_symbols="cash_execution" in config,
            research_fields=tuple("research_" + k for k in config["research_panel"]["fields"])
            if config.get("research_panel")
            else (),
        )

    codes = config.get("codes", [])
    with progress.reporting(run_dir, progress_token, codes) as writer:
        if writer:
            writer.write("fetch", symbol="", current=0, total=len(codes))
        _run_with_signal(config, run_dir, roots, make_signal, writer=writer)


def _run_with_signal(
    config: dict, run_dir: Path, roots: FileRoots, make_signal: Callable[[], Any], writer: progress.Writer | None = None,
) -> dict:
    """Run the canonical data, annualisation, and market-engine path."""
    fetch_result = fetch_data_map(config, roots=roots)
    data_map = fetch_result.data_map
    codes = fetch_result.codes
    source = fetch_result.source
    loader = fetch_result.loader
    config["codes"] = codes
    config["_run_card_effective_sources"] = fetch_result.effective_sources
    if fetch_result.caliber_warning:
        config["_run_card_caliber_warning"] = fetch_result.caliber_warning
    interval = config.get("interval", "1D")
    if not data_map:
        print(json.dumps({"error": "No data fetched"}))
        sys.exit(1)
    if not config.get("frozen_data_manifest"):
        data_map = _maybe_inject_fundamentals_for_factor_panel(data_map, config)
    signal_engine = make_signal()

    from backtest.metrics import _bars_for_instruments

    annualisation_warnings: list[str] = []
    bars_per_year = _annualisation_bars(interval, data_map, codes, warnings=annualisation_warnings)
    if annualisation_warnings:
        config["_run_card_annualisation_warning"] = annualisation_warnings[0]
    config["_run_card_bars_per_year"] = bars_per_year
    config["_run_card_trading_days"] = _bars_for_instruments("1D", codes) or 365

    # Every source has already been fetched, sanitized, and enriched above.
    # Reuse that exact snapshot so provider costs and run-card provenance stay
    # aligned with the data consumed by the engine. A source that prohibits
    # fallback keeps its own loader behind the snapshot: a declared benchmark
    # is usually outside ``codes``, but must still come from that same source.
    if not config.get("frozen_data_manifest"):
        if is_no_network_fallback_source(source):
            loader = _AutoLoader(
                data_map,
                inner=loader,
                name=str(getattr(loader, "name", None) or source),
            )
        else:
            loader = _AutoLoader(data_map)

    if config.get("engine", "daily") == "options":
        from backtest.engines.options_portfolio import run_options_backtest
        if writer:
            writer.write("simulate", engine_market="options")
        return run_options_backtest(config, loader, signal_engine, run_dir, bars_per_year=bars_per_year)
    market_engine = _create_market_engine(config, codes)
    progress.simulating(market_engine)
    return market_engine.run_backtest(config, loader, signal_engine, run_dir, bars_per_year=bars_per_year)


#: Bar spacing, in seconds, of every interval the runner accepts
#: (:data:`_VALID_INTERVALS`). Seconds rather than ``Timedelta`` so the
#: comparison below is a ratio of two numbers.
_INTERVAL_SECONDS: dict[str, float] = {
    "1m": 60.0,
    "5m": 300.0,
    "15m": 900.0,
    "30m": 1_800.0,
    "1H": 3_600.0,
    "4H": 14_400.0,
    "1D": 86_400.0,
    "1W": 604_800.0,
    # A mean month (365.25 / 12 days): a calendar month runs 28 to 31, so a
    # monthly series' median spacing sits within 1.1x of it either way.
    "1M": 2_629_800.0,
}

#: How far the served bar spacing may sit from the declared interval's spacing
#: before the declaration is treated as wrong. The closest pair of intervals
#: differs by 2x (``30m`` -> ``1H``), while a correctly served series measures
#: its own spacing exactly, so 1.5 separates the two cases with room to spare.
_SPACING_MISMATCH_RATIO = 1.5

#: Fewest bars whose median spacing is trustworthy. Sessions leave gaps -- a
#: daily series jumps three days over a weekend -- and the median only absorbs
#: them once they are outnumbered. Three differences survive one gap
#: (``[1, 1, 3]`` -> 1 day); two do not (``[1, 3]`` -> 2 days).
_MIN_BARS_FOR_SPACING = 4

#: Spacing at least this many times a day that matches no supported interval
#: (a fortnightly or quarterly file) is a coarse series, not a daily one with
#: gaps: a daily index over a holiday week measures a median of two or three
#: days. Such a series has no trading-day table to look up and needs none --
#: its bars per year is the calendar's.
_WIDER_THAN_DAILY_RATIO = 4.0
_CALENDAR_YEAR_SECONDS = 365.25 * 86_400.0


def _observed_spacing(data_map: dict, codes: List[str]) -> float | None:
    """Median spacing of the served price bars in seconds, or None when
    unmeasurable.

    The median, not the span: a session index is mostly regular with occasional
    gaps (weekends, overnight, a trading halt), and the median reports the
    regular part. Only the instrument codes are measured, so an injected
    fundamental panel cannot decide the annualisation.
    """
    indexes = [
        data_map[code].index
        for code in codes
        if code in data_map and len(data_map[code]) >= _MIN_BARS_FOR_SPACING
    ]
    if not indexes:
        return None
    index = max(indexes, key=len)
    spacing = pd.Series(index).diff().dropna().median()
    if pd.isna(spacing):
        return None
    seconds = spacing.total_seconds()
    return seconds if seconds > 0 else None


def _annualisation_bars(
    interval: str,
    data_map: dict,
    codes: List[str],
    warnings: list[str] | None = None,
) -> int | None:
    """Check single-market bar spacing or use elapsed time for mixed markets.

    ``interval`` is what the caller asked for, not a fact about what arrived. A
    loader may legitimately serve coarser bars than requested -- the local
    loader cannot upsample a daily file to ``1H`` and says so only in a log
    warning -- and annualising at the declared rate then scales CAGR, Sharpe and
    the annualised volatility by the ratio between the two.

    The comparison is on bar **spacing**, not on bars per calendar year. A
    calendar-year count is a property of the window as much as of the data:
    weekends and overnight gaps dominate a short span, so five daily bars
    starting on a Monday measure 456 against a declared 252 while the same five
    bars starting on a Tuesday measure 304 -- one trips a 1.5 gate and the other
    does not, for the same correctly served series. Median spacing is one day
    for a daily series whether the window holds five bars or five years, and one
    hour for hourly bars regardless of session length or 24x7 trading.

    On a mismatch the count still comes from
    :func:`~backtest.metrics._market_bars_per_year` -- looked up with the interval
    the spacing actually matches -- so the market session calendar keeps
    producing the number and a run card never picks up a window-dependent one.
    A weekly or monthly file declared ``1D`` matches ``1W`` / ``1M`` (52 / 12).
    Bars spaced wider than daily that match no supported interval (a quarterly
    file) are annualised from the calendar instead, 4 for a quarterly series; a
    spacing that matches nothing in either direction keeps the declaration.

    Args:
        interval: Bar size the caller declared.
        data_map: Fetched ``code -> frame`` map.
        codes: The instrument codes.
        warnings: When given, a mismatch report is appended here as well as
            logged, so the run card carries it next to the caliber warning.

    Returns:
        Bars per year for the declared interval; for the interval the served
        spacing matches when the two disagree; or the calendar count of a
        spacing wider than every supported interval. Mixed markets return None.
    """
    from backtest.metrics import _bars_for_instruments, _normalize_interval

    declared = _bars_for_instruments(interval, codes)
    if declared is None:
        return None

    def _report(message: str) -> None:
        logger.warning("%s", message)
        if warnings is not None:
            warnings.append(message)

    declared_spacing = _INTERVAL_SECONDS.get(_normalize_interval(interval))
    observed = _observed_spacing(data_map, codes)
    if declared_spacing is None or observed is None:
        return declared
    if max(declared_spacing, observed) / min(declared_spacing, observed) < _SPACING_MISMATCH_RATIO:
        return declared

    matched = min(
        _INTERVAL_SECONDS,
        key=lambda name: max(_INTERVAL_SECONDS[name], observed)
        / min(_INTERVAL_SECONDS[name], observed),
    )
    matched_spacing = _INTERVAL_SECONDS[matched]
    if max(matched_spacing, observed) / min(matched_spacing, observed) >= _SPACING_MISMATCH_RATIO:
        if observed >= _WIDER_THAN_DAILY_RATIO * _INTERVAL_SECONDS["1D"]:
            calendar_bars = max(1, round(_CALENDAR_YEAR_SECONDS / observed))
            _report(
                f"interval={interval} declares bars spaced {declared_spacing:.0f}s but the "
                f"served data is spaced {observed:.0f}s, wider than any supported interval; "
                f"annualising at {calendar_bars} bars/year from that spacing instead of "
                f"{declared}."
            )
            return calendar_bars
        # Between two supported intervals, or finer than a minute: no count to
        # look up, so the declaration stands. A daily series over a holiday
        # week lands here with a two-day median, so the report states the
        # spacings and nothing more.
        _report(
            f"interval={interval} declares bars spaced {declared_spacing:.0f}s but the "
            f"served data is spaced {observed:.0f}s, which matches no supported interval; "
            f"annualising at the declared rate ({declared} bars/year)."
        )
        return declared

    resolved = _bars_for_instruments(matched, codes)
    _report(
        f"interval={interval} declares bars spaced {declared_spacing:.0f}s but the served "
        f"data is spaced {observed:.0f}s; annualising as {matched} ({resolved} bars/year) "
        f"instead of {declared}. The loader served bars coarser or finer than requested; "
        f"set interval to the granularity the source has if that was not intended."
    )
    return resolved


def _create_market_engine(config: dict, codes: List[str]):
    """Select real market rules and surface engine-specific unused settings."""
    engine = _select_market_engine(config, codes)
    warning = _unused_engine_config_warning(config, engine)
    if warning:
        previous = config.get("_run_card_unrecognized_config_warning")
        config["_run_card_unrecognized_config_warning"] = (
            f"{previous} {warning}" if previous else warning
        )
    return engine


def _select_market_engine(config: dict, codes: List[str]):
    """Select execution rules by instrument."""
    from backtest.engines.composite import CompositeEngine, _build_rule_engines, _rule_key

    if not codes:
        raise ValueError("Market execution requires at least one instrument")
    keys = {_rule_key(code) for code in codes}
    if len(keys) > 1:
        return CompositeEngine(config, codes)
    return _build_rule_engines(config, codes)[keys.pop()]


def _fetch_auto(codes: List[str], config: dict, interval: str = "1D") -> dict:
    """Auto mode: route each market group through fallback chain.

    Args:
        codes: All symbols.
        config: Backtest config dict. On success the loaders that actually
            returned rows are recorded under the private key
            ``_actual_sources`` so the caller can report true provenance
            instead of the symbol-pattern guess (``_group_codes_by_source``
            names the *head* of each chain, which lies whenever that head is an
            optional package that is not installed).
        interval: Requested bar interval, before conversion to a loader interval.

    Returns:
        Merged ``code -> DataFrame`` map of usable bars, keyed by bare symbol:
        a ``local:`` code is served only by the local loader.
    """
    merged = {}
    served_by: set[str] = set()
    caliber_stamps: dict[str, tuple[str, str]] = {}
    start_date = config.get("start_date", "")
    end_date = config.get("end_date", "")
    fetch_interval = source_interval(interval)

    # A ``local:`` code names the user's own dataset. It is served by the local
    # loader or not at all: routing it by market would send ``local:AAPL.US``
    # down the US network chain, which the README promises never happens (#1467).
    local_codes = [code for code in codes if strip_local_prefix(code) != code]
    if local_codes:
        # ``local`` never degrades to a network loader; an unconfigured Data
        # Bridge raises here with its own hint.
        local_loader = get_loader_cls_with_fallback("local")()
        stripped = [strip_local_prefix(code) for code in local_codes]
        local_result = _prepare_data_map(
            local_loader.fetch(stripped, start_date, end_date, interval=fetch_interval),
            interval,
        )
        progress.fetched(local_result)
        missing_local = [code for code in local_codes if strip_local_prefix(code) not in local_result]
        if missing_local:
            raise NoAvailableSourceError(
                f"incomplete data for source=local; missing symbols: {missing_local}"
            )
        local_name = str(getattr(local_loader, "name", "local") or "local")
        served_by.add(local_name)
        for code in local_result:
            caliber_stamps[code] = (
                local_name,
                frame_caliber(local_result[code], local_name, _detect_market(code), code),
            )
        merged.update(local_result)

    market_groups = _group_codes_by_market([code for code in codes if code not in set(local_codes)])
    for market, market_codes in market_groups.items():
        loader = resolve_loader(market)
        src_name = getattr(loader, "name", "unknown")
        chain = FALLBACK_CHAINS.get(market, [])
        if chain:
            progress.switching(market_codes, chain[0], src_name)
        normalized_codes = _normalize_codes(market_codes, src_name)
        fields = config.get("extra_fields") if src_name == "tushare" else None
        result = loader.fetch(
            normalized_codes,
            start_date,
            end_date,
            fields=fields,
            interval=fetch_interval,
        )
        restored = _restore_original_codes(result, market_codes, normalized_codes)
        market_result = _prepare_data_map(restored, interval)
        progress.fetched(market_result)
        if market_result:
            served_by.add(src_name)
            for code in market_result:
                caliber_stamps[code] = (src_name, frame_caliber(market_result[code], src_name, market, code))
        missing = [code for code in market_codes if code not in market_result]

        # Retry only symbols without usable bars. A returned key alone does
        # not serve the symbol if validation or resampling removes every bar.
        for fb_name in FALLBACK_CHAINS.get(market, []):
            if not missing:
                break
            if fb_name == src_name or fb_name not in LOADER_REGISTRY:
                continue
            fb_loader = LOADER_REGISTRY[fb_name]()
            if not fb_loader.is_available():
                continue
            fb_codes = _normalize_codes(missing, fb_name)
            progress.switching(missing, src_name, fb_name)
            fallback_result = fb_loader.fetch(
                fb_codes, start_date, end_date, interval=fetch_interval
            )
            restored = _restore_original_codes(fallback_result, missing, fb_codes)
            mapped = _prepare_data_map(restored, interval)
            if mapped:
                progress.fetched(mapped)
                market_result.update(mapped)
                missing = [code for code in missing if code not in mapped]
                fb_served_by = str(getattr(fb_loader, "name", fb_name) or fb_name)
                served_by.add(fb_served_by)
                for code in mapped:
                    caliber_stamps[code] = (fb_served_by, frame_caliber(mapped[code], fb_served_by, market, code))
                logger.info(
                    "Runtime fallback: %s -> %s for %s", src_name, fb_name, market
                )

        if missing:
            served = sorted(set(merged) | set(market_result))
            raise NoAvailableSourceError(
                f"incomplete data for {market}; missing symbols: {missing}; "
                f"served symbols: {served}"
            )
        merged.update(market_result)

    config["_actual_sources"] = sorted(served_by)
    config["_caliber_stamps"] = caliber_stamps
    return merged


def fetch_data_map(config: dict, *, roots: FileRoots) -> DataFetchResult:
    """Fetch and sanitize bars through the canonical loader registry.

    This is the shared entry point for backtest execution and reconstruction
    consumers. It preserves auto routing and the runtime fallback chain.

    Args:
        config: Backtest configuration containing codes, dates, source, and interval.
        roots: Trusted file roots used to validate a frozen input manifest.

    Returns:
        Data and effective routing metadata. The input config is not mutated.
        A ``local:`` code comes back as its bare symbol in both ``codes`` and
        ``data_map``.

    Raises:
        ValueError: If a ``local:`` code is requested from a source other than
            ``local`` / ``auto``, or one symbol is requested both with and
            without the prefix.
        NoAvailableSourceError: If a requested symbol cannot be served.
    """
    config = copy.deepcopy(config)
    # model_dump() includes None for an omitted selection. Raw selections
    # are validated by freeze_history before reaching this loader.
    history_job_id = config.get("history_job_id")
    if history_job_id is not None and not config.get("frozen_data_manifest"):
        raise ValueError("prepare the selected history through the backtest tool or runner CLI")
    if config.get("frozen_data_manifest"):
        from backtest.frozen import load_frozen_benchmark, load_frozen_frames

        manifest_path = config["frozen_data_manifest"]
        frames, manifest = load_frozen_frames(manifest_path, config, roots=roots)
        if history_job_id is not None:
            spec = manifest.get("spec", {})
            if (manifest.get("history_job_id") != history_job_id or config.get("source") != "binance"
                    or any(spec.get(k) != config.get(k) for k in ("codes", "start_date", "end_date", "interval"))):
                raise ValueError("history selection does not match snapshot")
        progress.fetched(frames)
        reference = load_frozen_benchmark(manifest_path, manifest, config)
        return DataFetchResult(
            frames, list(frames), config.get("source", "auto"),
            _AutoLoader(
                frames, name="local", benchmark_input=reference,
                calendar_timezone_groups=manifest.get("calendar_timezone_groups"),
            ),
            manifest.get("sources", [config.get("source", "auto")]), manifest.get("caliber_warning"),
        )
    with ohlc_price_policy(config.get("allow_nonpositive_prices") is True):
        return _fetch_source_data_map(config)


def _fetch_source_data_map(config: dict) -> DataFetchResult:
    source = str(config.get("source") or "tushare")
    codes = list(config.get("codes") or [])
    requested_interval = str(config.get("interval") or "1D")

    # ``local:`` picks the loader; the instrument is the bare symbol. Everything
    # downstream (engine, signals, artifacts, run card) sees the bare symbol, so
    # a contradictory request is refused here rather than half-served.
    prefixed = [code for code in codes if strip_local_prefix(code) != code]
    if prefixed and source not in ("local", "auto"):
        raise ValueError(
            f"local: codes need source='local' or 'auto', not {source!r}: {prefixed}"
        )
    bare = [strip_local_prefix(code) for code in codes]
    repeated = sorted({symbol for symbol in bare if bare.count(symbol) > 1})
    if repeated:
        raise ValueError(f"symbols requested more than once (with and without local:): {repeated}")

    caliber_stamps: dict[str, tuple[str, str]] = {}
    if source == "auto":
        data_map = _fetch_auto(codes, config, requested_interval)
        codes = bare
        loader: Any = _AutoLoader(data_map)
        # Prefer the loaders that actually served rows; the symbol-pattern guess
        # is only a fallback for a stubbed/patched fetcher that recorded nothing.
        recorded = config.pop("_actual_sources", None)
        caliber_stamps = config.pop("_caliber_stamps", None) or {}
        used_sources: list[str] = [
            str(name) for name in recorded or [] if str(name).strip()
        ] or sorted(_group_codes_by_source(codes))
    else:
        fetch_interval = source_interval(requested_interval)
        codes = _normalize_codes(codes, source)
        primary_source = source
        loader = _get_loader(source)()
        # ``_get_loader`` may hand back a *different* loader when the requested
        # one is unavailable (e.g. an optional package like pykrx is missing, so
        # the kr_equity chain resolves to yahoo). Record who actually served the
        # bars, never the name that was asked for — a run card that claims
        # ``pykrx`` while Yahoo supplied the data is a provenance lie.
        served_by = str(getattr(loader, "name", source) or source)
        if served_by != source:
            progress.switching(codes, source, served_by)
            logger.warning(
                "source=%s is unavailable; %s served this request",
                source,
                served_by,
            )
        data_map = _prepare_data_map(
            loader.fetch(
                codes,
                config.get("start_date", ""),
                config.get("end_date", ""),
                fields=config.get("extra_fields") or None,
                interval=fetch_interval,
            ),
            requested_interval,
        )
        # The local loader keys ``local:AAPL.US`` by ``AAPL.US``. Compare and
        # continue with the bare symbol, or a served symbol is counted as
        # missing and sent down a network chain (#1467).
        codes = [strip_local_prefix(code) for code in codes]
        for code in data_map:
            caliber_stamps[code] = (
                served_by,
                frame_caliber(data_map[code], served_by, _detect_market(code), code),
            )
        progress.fetched(data_map)
        used_sources = [served_by] if data_map else []
        missing = [code for code in codes if code not in data_map]
        # With the prefix stripped, a network chain could serve the bare symbol
        # as if the dataset held it. A ``local:`` code is the dataset's or nothing.
        unserved_local = [code for code in prefixed if strip_local_prefix(code) in missing]
        if unserved_local:
            raise NoAvailableSourceError(
                f"incomplete data for source=local; missing symbols: {unserved_local}"
            )
        if missing:
            logger.warning(
                "source=%s returned data for %d/%d symbols; missing: %s",
                source,
                len(data_map),
                len(codes),
                missing,
            )
        # ``is_no_network_fallback_source`` means "an explicit request for this
        # source must never silently degrade." It used to be checked only when
        # a loader was unavailable as a whole; per-symbol gaps still got filled
        # from a network source — a source="local" request could return half
        # its rows from a snapshot and half from Tencent, leaving only two log
        # lines as a trace. Callers want snapshot provenance, not a padded row
        # count.
        if missing and not is_no_network_fallback_source(primary_source):
            missing_by_market: dict[str, list[str]] = {}
            for code in missing:
                missing_by_market.setdefault(_detect_market(code), []).append(code)
            for market, market_missing in missing_by_market.items():
                for fallback_source in FALLBACK_CHAINS.get(market, []):
                    if not market_missing:
                        break
                    if (
                        fallback_source == primary_source
                        or fallback_source not in LOADER_REGISTRY
                    ):
                        continue
                    fallback_loader = LOADER_REGISTRY[fallback_source]()
                    if not fallback_loader.is_available():
                        continue
                    fallback_codes = _normalize_codes(market_missing, fallback_source)
                    progress.switching(market_missing, served_by, fallback_source)
                    fallback_result = fallback_loader.fetch(
                        fallback_codes,
                        config.get("start_date", ""),
                        config.get("end_date", ""),
                        interval=fetch_interval,
                    )
                    restored = _restore_original_codes(
                        fallback_result, market_missing, fallback_codes
                    )
                    mapped = _prepare_data_map(restored, requested_interval)
                    if mapped:
                        progress.fetched(mapped)
                        data_map.update(mapped)
                        market_missing = [code for code in market_missing if code not in mapped]
                        fb_served_by = str(
                            getattr(fallback_loader, "name", fallback_source)
                            or fallback_source
                        )
                        for code in mapped:
                            caliber_stamps[code] = (
                                fb_served_by,
                                frame_caliber(mapped[code], fb_served_by, market, code),
                            )
                        if not used_sources:
                            source = fb_served_by
                            loader = fallback_loader
                        used_sources.append(fb_served_by)
                        logger.info(
                            "Runtime fallback: %s -> %s", primary_source, fb_served_by
                        )
                missing = [code for code in missing if code not in data_map]

        if missing:
            raise NoAvailableSourceError(
                f"incomplete data for source={primary_source}; missing symbols: {missing}; "
                f"served symbols: {sorted(data_map)}"
            )

    # Both warnings can apply at once (a tencent+baostock basket mixes calibers
    # *and* serves an additive one), and each says something the other does not,
    # so they are reported together rather than one shadowing the other.
    caliber_warning = (
        "\n".join(
            warning
            for warning in (
                mixed_caliber_warning(caliber_stamps),
                additive_caliber_warning(caliber_stamps),
            )
            if warning
        )
        or None
    )
    if caliber_warning:
        logger.warning("%s", caliber_warning)
    return DataFetchResult(
        data_map=data_map,
        codes=codes,
        source=source,
        loader=loader,
        effective_sources=used_sources,
        caliber_warning=caliber_warning,
    )


def _prepare_data_map(data_map: dict, interval: str) -> dict:
    """Return the symbols that have bars left at the requested interval."""
    prepared = {}
    for code, frame in _sanitize_data_map(data_map).items():
        bars = resample_bars(frame, interval)
        if not bars.empty:
            prepared[code] = bars
    return prepared


def _sanitize_data_map(data_map: dict) -> dict:
    """Apply the same OHLC validation to all strategy and benchmark feeds."""
    return {code: validate_ohlc(frame) for code, frame in data_map.items()}


class _AutoLoader:
    """Loader adapter that returns a pre-fetched data map.

    With an ``inner`` loader, symbols outside the snapshot are fetched through
    it, and ``name`` reports that loader's source so benchmark resolution can
    tell the adapter apart from a network loader swapped in by a fallback.
    """

    def __init__(
        self,
        data_map: dict,
        inner: Any = None,
        name: str | None = None,
        *,
        benchmark_input: "FrozenBenchmarkInput | None" = None,
        calendar_timezone_groups: dict | None = None,
    ) -> None:
        """Wrap a fetched snapshot.

        Args:
            data_map: ``code -> DataFrame`` snapshot already consumed by the run.
            inner: Loader that served the snapshot; consulted only for symbols
                the snapshot does not hold. ``None`` serves the snapshot alone.
            name: Source name of ``inner``. When ``None`` the adapter exposes no
                ``name``: a bare snapshot does not stand for any one source.
            benchmark_input: Optional separate reference, never returned by fetch.
            calendar_timezone_groups: Original timezone equality groups for a frozen snapshot.
        """
        self._data = data_map
        self._inner = inner
        self.benchmark_input = benchmark_input
        self.calendar_timezone_groups = calendar_timezone_groups
        if name is not None:
            self.name = name

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        fields: Optional[List[str]] = None,
        interval: str = "1D",
    ) -> dict:
        """Return snapshot rows, fetching symbols it lacks through ``inner``.

        Frames from ``inner`` go through the same OHLC sanitisation as the
        snapshot, so a benchmark is held to the bar quality the strategy was.

        Args:
            codes: Requested symbols.
            start_date: Window start, passed through to ``inner``.
            end_date: Window end, passed through to ``inner``.
            fields: Extra fields, passed through to ``inner``.
            interval: Bar interval, passed through to ``inner``.

        Returns:
            ``code -> DataFrame`` for every requested symbol that could be served.
        """
        served = {c: df for c, df in self._data.items() if c in codes}
        missing = [c for c in codes if c not in served]
        if missing and self._inner is not None:
            source = str(getattr(self, "name", "") or "")
            requested = _normalize_codes(missing, source)
            fetched = self._inner.fetch(
                requested, start_date, end_date, fields=fields, interval=interval
            )
            if isinstance(fetched, dict):
                restored = _restore_original_codes(fetched, missing, requested)
                served.update(_sanitize_data_map(restored))
        return served


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m backtest.runner <run_dir>")
        sys.exit(1)
    args = sys.argv[2:]
    snapshot = None
    if len(args) >= 2 and args[-2] == "--history-snapshot":
        snapshot = Path(args[-1])
        args = args[:-2]
    main(Path(sys.argv[1]), args[0] if args else None, history_snapshot=snapshot)
