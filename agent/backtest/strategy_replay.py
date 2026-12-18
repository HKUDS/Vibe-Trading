"""Shared execution policy for user Python in backtest and Paper."""

import ast
from hashlib import file_digest, sha256
import os
import pickle
import random
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Context, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from time import time_ns

from src.config.accessor import get_env_value

CHILD_ENV = {
    "TZ": "UTC",
    "PYTHONHASHSEED": "0",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}
_active = ContextVar("strategy_active", default=False)
_lock = Lock()
_installed = False


SKLEARN_IMPORTS = frozenset({
    "sklearn.ensemble.RandomForestClassifier",
    "sklearn.ensemble.GradientBoostingClassifier",
    "sklearn.linear_model.LogisticRegression",
    "sklearn.preprocessing.StandardScaler",
})


@lru_cache(maxsize=16384)
def _file_digest(path, device, inode, size, modified_ns, changed_ns):
    # These stat fields are part of the cache key only. Never fingerprint
    # checkout paths or timestamps, which vary across equivalent installs.
    with open(path, "rb") as handle:
        return file_digest(handle, "sha256").digest()


def _dependency_digest(module):
    """Fingerprint resolved code, including wheel libraries, without importing it."""
    spec = find_spec(module)
    if spec is None:
        return None
    if not spec.origin or not os.path.isfile(spec.origin):
        raise ValueError(f"strategy_runtime_mismatch: cannot fingerprint {module}")
    entry = Path(spec.origin)
    # six.py sets an empty search path for virtual submodules after import.
    # Its parent is site-packages, not the dependency's own directory.
    if not spec.submodule_search_locations:
        return sha256(entry.read_bytes()).hexdigest()
    # RECORD and version metadata can both survive a local patch. Read the
    # installed bytes on each verification, including newly added submodules.
    root = entry.parent
    digest = sha256()
    # Same-size edits can share a filesystem clock tick, even for ctime.
    # Never seed the stat cache until the file is older than a coarse tick.
    cache_before = time_ns() - 2_000_000_000
    for folder in (root, root.with_name(module + ".libs")):
        if not folder.is_dir():
            continue
        pending = [(str(folder), folder.name)]
        while pending:
            directory, prefix = pending.pop()
            children = []
            with os.scandir(directory) as entries:
                for entry in sorted(entries, key=lambda item: item.name):
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if name != "__pycache__":
                            children.append((entry.path, prefix + "/" + name))
                    elif (name.endswith((".py", ".so", ".dylib", ".pyd", ".dll"))
                          or ".so." in name or module in {"pytz", "tzdata"}):
                        digest.update((prefix + "/" + name).encode() + b"\0")
                        st = entry.stat()
                        stable = max(st.st_mtime_ns, st.st_ctime_ns) < cache_before
                        read = _file_digest if stable else _file_digest.__wrapped__
                        digest.update(read(entry.path, st.st_dev, st.st_ino, st.st_size,
                                           st.st_mtime_ns, st.st_ctime_ns))
            pending.extend(reversed(children))
    return digest.hexdigest()


def runtime_identity(source: str = ""):
    """Identify the numerical runtime recorded in a run card.

    Args:
        source: Verified strategy code used to select optional dependencies.

    Returns:
        JSON-compatible execution policy and dependency versions.
    """
    versions = {}
    packages = ["numpy", "pandas", "scipy", "python-dateutil", "six", "pytz", "tzdata",
                "bottleneck", "numexpr", "pyarrow"]
    modules = set()
    if "sklearn" in source or "src" in source:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                modules.update(f"{node.module}.{name.name}" for name in node.names)
            elif isinstance(node, ast.Import):
                modules.update(name.name for name in node.names)
    if any(m == "sklearn" or m.startswith("sklearn.") for m in modules):
        packages.extend(("scikit-learn", "joblib", "threadpoolctl", "narwhals"))
    if any(m == "src.quantlib" or m.startswith("src.quantlib.timeseries") for m in modules):
        packages.extend(("statsmodels", "arch", "patsy", "formulaic", "packaging"))
    if any(m.startswith(("src.quantlib.", "src.factors.")) or m in {"src.quantlib", "src.factors"}
           for m in modules):
        # Hash paths and contents, independent of the checkout location.
        # Factor portfolios can transitively call QuantLib.
        root = Path(__file__).resolve().parents[1] / "src"
        for library in ("quantlib", "factors"):
            if library == "factors" and not any(m.startswith("src.factors") for m in modules):
                continue
            digest = sha256()
            for file in sorted((root / library).rglob("*.py")):
                digest.update(file.relative_to(root).as_posix().encode() + b"\0")
                digest.update(sha256(file.read_bytes()).digest())
            versions[library + "_sha256"] = digest.hexdigest()
    resolved = {}
    for package in packages:
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = None
        module = {"scikit-learn": "sklearn", "python-dateutil": "dateutil"}.get(package, package)
        resolved[package] = _dependency_digest(module)
    root = Path(__file__).resolve().parents[1]
    digest = sha256()
    for name in ("backtest/runner.py", "backtest/strategy_replay.py", "backtest/signal_timing.py",
                 "src/paper/_signal.py", "src/paper/matching/strategy_api.py", "src/paper/matching/strategy_exec.py"):
        digest.update(name.encode() + b"\0")
        digest.update(sha256((root / name).read_bytes()).digest())
    return dict(
        policy=3,
        dependency_sha256=resolved,
        execution_sha256=digest.hexdigest(),
        machine=os.uname().machine if hasattr(os, "uname") else get_env_value("PROCESSOR_ARCHITECTURE", None),
        python=sys.version.split()[0],
        platform=sys.platform,
        implementation=sys.implementation.name,
        packages=versions,
        child_env=CHILD_ENV.copy(),
    )


def verify_runtime(config, source: str = ""):
    """Reject drift for a pinned strategy, preserving older unpinned bindings.

    Args:
        config: Frozen strategy configuration.
        source: Verified strategy code from the binding.

    Raises:
        ValueError: The local Python or dependency versions have changed.
    """
    if "_strategy_runtime" in config and config["_strategy_runtime"] != runtime_identity(source):
        raise ValueError("strategy_runtime_mismatch: restore the recorded environment or rerun and bind again")


def _audit(event, args):
    if event != "open" or not _active.get():
        return
    # Allow lazy imports, but never arbitrary reads just because the caller
    # supplied a filename ending in .py or a path under site-packages.
    frame = sys._getframe(1)
    if frame.f_globals.get("__name__") in {"_frozen_importlib_external", "importlib._bootstrap_external"}:
        return
    # SciPy imports numpy.testing lazily. Its package metadata lookup
    # reads direct_url.json via importlib.metadata and pathlib.
    # Narwhals (scikit-learn input validation) enumerates entry points
    # including editable installs. Only importlib.metadata may read them.
    if isinstance(args[0], str) and args[1] == "r" and (
        Path(args[0]).parent.suffix == ".dist-info" or (
            Path(args[0]).parent.suffix == ".egg-info" and Path(args[0]).name == "entry_points.txt"
        )
    ):
        caller = frame.f_back and frame.f_back.f_back
        if caller and caller.f_globals.get("__name__") == "importlib.metadata" and caller.f_code.co_name == "read_text":
            return
    if (
        isinstance(args[0], str)
        and args[0].startswith("/usr/share/zoneinfo/")
        and ".." not in Path(args[0]).parts
        and args[1] == "r"
    ):
        return
    raise ValueError("Strategy reads an external dataset. Supply versioned history through data_map.")


@contextmanager
def strategy_inputs():
    """Limit file inputs during strategy execution, including indirect reads.

    Yields:
        A context local to this execution. Process sandboxing remains separate.
    """
    global _installed
    if not _installed:
        with _lock:
            if not _installed:
                sys.addaudithook(_audit)
                _installed = True
    import numpy as np

    # The strategy runs alone in a worker. Library callbacks can consume the
    # legacy singleton without a visible random call in the strategy AST.
    python_state = random.getstate()
    numpy_state = np.random.get_state(legacy=False)
    # Even an indirect read of the state must give the same answer in a
    # fresh Paper process. Still reject draws from either shared generator.
    token = _active.set(True)
    try:
        random.seed(0)
        np.random.seed(0)
        initial = random.getstate(), pickle.dumps(np.random.get_state(legacy=False))
        # Context() inherits mutable decimal.DefaultContext. Specify every
        # field, including signal traps, independently of the parent process.
        arithmetic = Context(prec=28, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999,
                             capitals=1, clamp=0, flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])
        with (localcontext(arithmetic),
              np.errstate(divide="warn", over="warn", under="ignore", invalid="warn"),
              np.printoptions(precision=8, threshold=1000, edgeitems=3, linewidth=75,
                              suppress=False, nanstr="nan", infstr="inf", sign="-", legacy=False,
                              floatmode="maxprec")):
            yield
        changed = initial != (random.getstate(), pickle.dumps(np.random.get_state(legacy=False)))
    finally:
        _active.reset(token)
        random.setstate(python_state)
        np.random.set_state(numpy_state)
    if changed:
        raise ValueError("Strategy uses ambient randomness. Use a local generator with an explicit seed.")
