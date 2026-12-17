"""Shared execution policy for user Python in backtest and Paper."""

import ast
from hashlib import sha256
import os
import pickle
import random
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Lock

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


def runtime_identity(source: str = ""):
    """Identify the numerical runtime recorded in a run card.

    Args:
        source: Verified strategy code used to select optional dependencies.

    Returns:
        JSON-compatible execution policy and dependency versions.
    """
    versions = {}
    packages = ["numpy", "pandas", "scipy"]
    modules = set()
    if "sklearn" in source or "src" in source:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                modules.update(f"{node.module}.{name.name}" for name in node.names)
            elif isinstance(node, ast.Import):
                modules.update(name.name for name in node.names)
    if any(m == "sklearn" or m.startswith("sklearn.") for m in modules):
        packages.extend(("scikit-learn", "joblib", "threadpoolctl", "narwhals"))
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
    for package in packages:
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = None
    root = Path(__file__).resolve().parents[1]
    digest = sha256()
    for name in ("backtest/strategy_replay.py", "backtest/signal_timing.py",
                 "src/paper/_signal.py", "src/paper/matching/strategy_api.py"):
        digest.update(name.encode() + b"\0")
        digest.update(sha256((root / name).read_bytes()).digest())
    return dict(
        policy=2,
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
    token = _active.set(True)
    try:
        yield
    finally:
        _active.reset(token)
        changed = random.getstate() != python_state
        if changed:
            random.setstate(python_state)
        # The state dict can contain nested arrays and cached Gaussian draws.
        # Compare bytes only, never deserialize a strategy-supplied object.
        if pickle.dumps(np.random.get_state(legacy=False)) != pickle.dumps(numpy_state):
            np.random.set_state(numpy_state)
            changed = True
    if changed:
        raise ValueError("Strategy uses ambient randomness. Use a local generator with an explicit seed.")
