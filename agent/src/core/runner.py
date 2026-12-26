"""Runner module for executing generated backtest code and collecting artifacts."""

from __future__ import annotations

import functools
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from rich.console import Console

try:  # POSIX-only; absent on Windows
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]

try:  # POSIX-only; absent on Windows
    import pwd
except ImportError:  # pragma: no cover - Windows
    pwd = None  # type: ignore[assignment]


console = Console(stderr=True)
logger = logging.getLogger(__name__)

# --- Sandbox subprocess hardening (VT-001 defense-in-depth) ---------------
# Landlock (_landlock_confined) confines the subprocess on any Linux kernel that
# provides it, the Docker image included. The UID drop needs CAP_SETUID, which a
# process started as a non-root user never holds (compose runs as `vibe`, and
# cap_add only reaches root), so there it fails and is logged. Where a
# precondition is missing (non-Linux, old kernel) the layer degrades to the
# previous behaviour with a WARNING. The always-on control for VT-001 is the AST
# scrubber in backtest/runner.py, not any of this.
_SANDBOX_USER = "vibe-sandbox"
# The only paths under ~/.vibe-trading re-exposed into the ephemeral sandbox
# HOME. Data loaders that run in the same subprocess resolve these via
# Path.home(); everything else in the real home (.env, sessions.db, memory/,
# live/ mandate+audit ledger, shadow_*, dotfiles) stays unreadable to generated
# strategy code — that broad read access was the VT-001 exposure.
_SANDBOX_HOME_REEXPOSE = ("cache", "data-bridge")
# RLIMIT_AS caps *virtual* address space (mmap included). numpy/BLAS reserve
# multi-GB virtual regions that are never resident, so a 2 GB cap spuriously
# OOMs legitimate backtests; 4 GB keeps a DoS ceiling without false failures.
# Operator-tunable for large minute-level runs.
_DEFAULT_RLIMIT_AS_MB = 4096
_SANDBOX_RLIMIT_AS_MB_ENV = "VIBE_TRADING_SANDBOX_RLIMIT_AS_MB"
_SANDBOX_RLIMIT_NOFILE = 512


def _resolve_sandbox_credentials() -> tuple[str, str] | None:
    """Return ``(user, group)`` for the privilege-dropped subprocess, else None.

    None (run without a UID drop) is returned whenever the ``vibe-sandbox``
    account is absent or the platform has no ``pwd`` module — i.e. every
    environment except the hardened Docker image that pre-creates the account and
    is granted CAP_SETUID/CAP_SETGID. A user that exists but cannot actually be
    dropped to (no capability) is handled at the ``subprocess.run`` call site.
    """
    if pwd is None:
        return None
    try:
        pwd.getpwnam(_SANDBOX_USER)
    except (KeyError, OSError):
        return None
    return (_SANDBOX_USER, _SANDBOX_USER)


#: Runtime-root entries a backtest's loaders read (the opt-in cache is also written).
#: Runtime-root entries generated code must not read, beside the broker/auth credential paths
#: (VT-001: .env, sessions, memory, the live mandate/audit ledger). Uploads, imports, data-bridge
#: sources and the cache stay readable: backtests legitimately read the user's own data there.
_LANDLOCK_HIDDEN = (".env", "sessions", "sessions.db", "sessions.db-wal", "sessions.db-shm", "memory", "live")
_LANDLOCK_WARNED: list[str] = []


def _landlock_confined(cmd: list[str], *, run_dir: Path, sandbox_home: Path | None,
                       real_home: Path | None) -> list[str]:
    """Wrap the backtest subprocess in Landlock where the kernel provides it (Linux).

    The UID drop needs CAP_SETUID, which the compose deployment's non-root ``vibe`` process never
    has, so on its own it silently does nothing there. Landlock needs no privilege: the child may
    write only its run directory, its ephemeral HOME, the temporary directory and the loader
    cache, and may not read ``.env``, sessions, memory, the live ledger, dot files or broker
    credentials under the runtime root; the user's own data there (uploads, imports, the files
    data-bridge points at) stays readable, because backtests read it. The
    network stays open because the data loaders run in the same process. Where Landlock is
    unavailable the command runs as before, with a warning once on Linux.

    Args:
        cmd: The subprocess argv.
        run_dir: The run directory the backtest writes.
        sandbox_home: The ephemeral HOME, if one was created.
        real_home: The server's HOME, whose ``.cache`` stays writable for library caches.

    Returns:
        ``cmd`` wrapped by the Landlock launcher, or ``cmd`` unchanged.
    """
    from src.config.paths import get_runtime_root
    from src.tools.sandbox import (
        build_landlock_spec, enumerate_protected_runtime_paths, landlock_available, landlock_command,
    )

    reason = landlock_available(True)
    if reason is not None:
        if platform.system() == "Linux" and not _LANDLOCK_WARNED:
            _LANDLOCK_WARNED.append(reason)
            logger.warning("Backtest subprocess runs without Landlock: %s", reason)
        return cmd
    root = get_runtime_root().expanduser().resolve()
    hidden = {path.resolve() for path in enumerate_protected_runtime_paths(root)}
    hidden.update(root / name for name in _LANDLOCK_HIDDEN)
    hidden.update(path for path in root.glob(".*"))
    cache = root / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    writable = [Path(run_dir), cache]
    override = os.environ.get("VIBE_TRADING_DATA_CACHE_ROOT", "").strip()  # noqa: env-gate — loader cache root
    if override:
        writable.append(Path(override).expanduser())
    gateway_override = os.environ.get("VIBE_GATEWAY_CACHE_DIR", "").strip()  # noqa: env-gate — gateway cache root
    if gateway_override:
        writable.append(Path(gateway_override).expanduser())
    if sandbox_home is not None:
        writable.append(sandbox_home)
    if real_home is not None:
        # The ephemeral HOME re-exposes the server HOME's loader cache by symlink; with
        # VIBE_TRADING_HOME elsewhere that cache is not the runtime root's, so grant it too.
        writable.extend(path for path in (real_home / ".cache", real_home / ".vibe-trading" / "cache") if path.is_dir())
    spec = build_landlock_spec(
        hidden=hidden, writable=[path for path in writable if path.exists()], network=True,
        private_tmp=Path(run_dir) / ".tmp",
    )
    return landlock_command(cmd, spec)


def _rlimit_as_bytes() -> int:
    """Return the configured RLIMIT_AS ceiling in bytes."""
    raw = os.environ.get(_SANDBOX_RLIMIT_AS_MB_ENV, "")  # noqa: env-gate — sandbox rlimit tuning, not app config
    try:
        mb = int(raw) if raw.strip() else _DEFAULT_RLIMIT_AS_MB
    except ValueError:
        mb = _DEFAULT_RLIMIT_AS_MB
    if mb <= 0:
        mb = _DEFAULT_RLIMIT_AS_MB
    return mb * 1024 * 1024


# Applied by the freshly-exec'd child, NOT by a ``preexec_fn``. ``preexec_fn``
# runs Python bytecode between fork() and exec(); when the parent is
# multi-threaded — which ``vibe-trading serve`` always is (uvicorn workers plus
# the background agent loops) — that is undefined behaviour per POSIX and
# CPython documents it as unsafe. On aarch64/glibc 2.34 it reliably SIGSEGVs the
# child, so every backtest launched from the Web UI died before exec (#1355).
# Running the same setrlimit calls after exec, in a single-threaded interpreter,
# is safe on every platform and keeps the identical ceiling.
#
# argv contract: ``python -c BOOTSTRAP <as_bytes> <nofile> <entry> [args...]``.
_SANDBOX_RLIMIT_BOOTSTRAP = """\
import os, runpy, sys
_as_bytes, _nofile = int(sys.argv[1]), int(sys.argv[2])
sys.argv = sys.argv[3:]
try:
    import resource
except ImportError:
    resource = None
if resource is not None:
    for _res, _target in (
        (resource.RLIMIT_AS, _as_bytes),
        (resource.RLIMIT_NOFILE, _nofile),
    ):
        try:
            _soft, _hard = resource.getrlimit(_res)
            _new_hard = _target if _hard == resource.RLIM_INFINITY else min(_target, _hard)
            resource.setrlimit(_res, (min(_target, _new_hard), _new_hard))
        except (ValueError, OSError):
            pass
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _rlimit_bootstrap_argv() -> list[str] | None:
    """Return the ``-c`` bootstrap argv prefix that caps address space + fds.

    Returns None on Windows (no ``resource`` module), where the caller runs the
    entry script directly and no ceiling is applied — unchanged from before.

    The two limits are resolved in the parent and passed as literal argv values
    so the env parsing keeps a single source of truth (``_rlimit_as_bytes``).
    The bootstrap lowers limits best-effort: a hardened parent limit already
    below the target is never raised, and it runs after any UID drop, where
    lowering is always permitted for an unprivileged process. It then puts the
    entry script's own directory on sys.path, which ``python script.py`` does
    for free and ``python -c`` does not; the cwd entry ``-c`` leaves behind is
    harmless because execute() already exports an explicit cwd on PYTHONPATH.

    Returns:
        ``["-c", <bootstrap>, <as_bytes>, <nofile>]`` on POSIX, else None.
    """
    if resource is None:
        return None
    return [
        "-c",
        _SANDBOX_RLIMIT_BOOTSTRAP,
        str(_rlimit_as_bytes()),
        str(_SANDBOX_RLIMIT_NOFILE),
    ]


#: Broker symbol suffixes are short plain tokens; anything else is not copied.
_MT5_SYMBOL_SUFFIX_RE = re.compile(r"[A-Za-z0-9._#\-]{1,16}")


def _reexpose_mt5_config(src_root: Path, dst_root: Path) -> None:
    """Write a credential-free subset of the host's ``mt5.json`` into the sandbox.

    The full connector config carries broker ``login``/``password``/``server``,
    which strategy code must never see (VT-001), so the file can never join the
    generic re-expose list. A backtest still has to attach to the
    already-running, already-logged-in terminal, so it gets only
    ``terminal_path`` and ``timeout`` (#1589), plus ``symbol_suffix`` so the
    loader can tell same-base broker symbols apart.
    """
    src = src_root / "mt5.json"
    if not src.exists():
        return
    try:
        config = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(config, dict):
        return
    subset: dict[str, Any] = {}
    terminal_path = config.get("terminal_path")
    if isinstance(terminal_path, str) and terminal_path.strip() and "\x00" not in terminal_path:
        subset["terminal_path"] = terminal_path
    timeout = config.get("timeout")
    if type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0:
        subset["timeout"] = timeout
    # Not a credential: the account-type suffix (Exness ``m``) only tells the
    # loader which of several same-base broker symbols is the user's.
    symbol_suffix = config.get("symbol_suffix")
    if isinstance(symbol_suffix, str) and _MT5_SYMBOL_SUFFIX_RE.fullmatch(symbol_suffix):
        subset["symbol_suffix"] = symbol_suffix
    if not subset:
        return
    try:
        (dst_root / "mt5.json").write_text(json.dumps(subset), encoding="utf-8")
    except OSError:
        pass


@functools.lru_cache(maxsize=16)
def _interpreter_user_base(python_cmd: str, real_home: str) -> str | None:
    """Return the user base ``python_cmd`` uses under the server's real HOME.

    Python derives its user site-packages (``pip install --user``) from HOME
    unless ``PYTHONUSERBASE`` is set, so the ephemeral sandbox HOME would hide
    dependencies installed there. The answer depends on the interpreter
    (framework builds use ``~/Library/Python``), so it is asked, not computed,
    and cached per interpreter and HOME.

    Args:
        python_cmd: Interpreter that will run the backtest.
        real_home: The server's HOME.

    Returns:
        The user base directory, or None when the interpreter cannot say.
    """
    env = dict(os.environ, HOME=real_home, USERPROFILE=real_home)
    try:
        probe = subprocess.run(
            [python_cmd, "-c", "import site; print(site.getuserbase())"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    base = probe.stdout.strip()
    return base if probe.returncode == 0 and base else None


def _keep_user_site(env: dict[str, str], python_cmd: str, real_home: Path | None) -> None:
    """Point the child's user site back at the real HOME's after HOME is swapped.

    Without this, dependencies installed with ``pip install --user`` (numpy and
    dateutil on a conda or system Python, for example) are invisible to the
    backtest although the interpreter probe passed under the real HOME. Reads
    under the real HOME were never blocked; the sandbox HOME exists to keep the
    runtime root's secrets out of HOME-derived defaults, which this does not
    touch. An operator's ``PYTHONNOUSERSITE`` is respected.

    Args:
        env: Subprocess environment, updated in place.
        python_cmd: Interpreter that will run the backtest.
        real_home: The server's HOME, or None when unknown.
    """
    if real_home is None or env.get("PYTHONNOUSERSITE"):
        return
    base = _interpreter_user_base(python_cmd, str(real_home))
    if base:
        env["PYTHONUSERBASE"] = base


def _prepare_sandbox_home(real_home: Path | None) -> Path:
    """Create an ephemeral HOME and symlink in only the loader-owned paths.

    The generated strategy runs in the same subprocess as the data loaders, so
    the ephemeral home re-exposes the narrow set of ``~/.vibe-trading`` paths the
    loaders need (opt-in cache, local data-bridge config) and
    nothing else. Symlinks are used so the opt-in loader cache still persists
    across runs; ``shutil.rmtree`` later removes the links, never their targets.
    """
    sandbox = Path(tempfile.mkdtemp(prefix="vibe-sandbox-home-"))
    if real_home is not None:
        src_root = real_home / ".vibe-trading"
        if src_root.is_dir():
            dst_root = sandbox / ".vibe-trading"
            dst_root.mkdir(parents=True, exist_ok=True)
            for rel in _SANDBOX_HOME_REEXPOSE:
                src = src_root / rel
                if not src.exists():
                    continue
                dst = dst_root / rel
                try:
                    dst.symlink_to(src, target_is_directory=src.is_dir())
                except OSError:
                    # Symlinks need privileges on Windows, so they can fail even
                    # when nothing is fundamentally wrong. Fall back to a copy:
                    # the loader cache/config paths stay visible to the subprocess
                    # (the whole point of the re-exposure) without privileges.
                    # Copies are per-run snapshots that the existing sandbox
                    # cleanup removes, so the opt-in cache stops persisting across
                    # runs only on hosts that cannot create symlinks.
                    try:
                        if src.is_dir():
                            shutil.copytree(src, dst, dirs_exist_ok=True)
                        else:
                            shutil.copy2(src, dst)
                    except OSError:
                        # Best-effort: a loader that can't find its config just
                        # falls back to a live fetch / disabled cache — never a
                        # hard break.
                        pass
            _reexpose_mt5_config(src_root, dst_root)
            try:
                os.chmod(dst_root, 0o755)
            except OSError:
                pass
    # mkdtemp is 0700; widen so a dropped UID can still traverse the home.
    try:
        os.chmod(sandbox, 0o755)
    except OSError:
        pass
    return sandbox


_PROXY_ENV_KEYS = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
)

_RUNTIME_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "USERNAME",
        "USERPROFILE",
        "SHELL",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "LANG",
        "TZ",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONNOUSERSITE",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CURL_CA_BUNDLE",
        "TUSHARE_TOKEN",
        "FINNHUB_API_KEY",
        "ALPHAVANTAGE_API_KEY",
        "TIINGO_API_KEY",
        "FMP_API_KEY",
        "FRED_API_KEY",
        "VIBE_TRADING_IWENCAI_KEY",
        "VIBE_TRADING_SEC_UA",
        "VIBE_TRADING_DATA_CACHE",
        "EODHD_API_KEY",
        "MASSIVE_API_KEY",
        "TWELVEDATA_API_KEY",
        "STOCKDATA_API_KEY",
        "NEWSAPI_API_KEY",
        "BENZINGA_API_KEY",
        "MOOMOO_HOST",
        "MOOMOO_PORT",
        "VIBE_TRADING_ALLOWED_RUN_ROOTS",
        "CCXT_EXCHANGE",
        "CCXT_TIMEOUT_MS",
        "CCXT_FETCH_BUDGET_S",
        "OKX_TIMEOUT_S",
        "OKX_FETCH_BUDGET_S",
        "RSSHUB_BASE_URL",
        "RSSHUB_TIMEOUT_S",
        "RSSHUB_FETCH_BUDGET_S",
        "FUTU_HOST",
        "FUTU_PORT",
        "VIBE_TRADING_EASTMONEY_MIN_INTERVAL",
        "VIBE_TRADING_SINA_MIN_INTERVAL",
        "VIBE_TRADING_YAHOO_MIN_INTERVAL",
        "VIBE_TRADING_SEC_MIN_INTERVAL",
        "VIBE_TRADING_FINNHUB_MIN_INTERVAL",
        "VIBE_TRADING_ALPHAVANTAGE_MIN_INTERVAL",
        "VIBE_TRADING_TIINGO_MIN_INTERVAL",
        "VIBE_TRADING_FMP_MIN_INTERVAL",
        "VIBE_TRADING_FRED_MIN_INTERVAL",
        "VIBE_TRADING_IWENCAI_MIN_INTERVAL",
        "VIBE_TRADING_THS_MIN_INTERVAL",
        "VIBE_TRADING_EODHD_MIN_INTERVAL",
        "VIBE_TRADING_MASSIVE_MIN_INTERVAL",
        "VIBE_TRADING_TWELVEDATA_MIN_INTERVAL",
        "VIBE_TRADING_STOCKDATA_MIN_INTERVAL",
        "VIBE_TRADING_NEWSAPI_MIN_INTERVAL",
        "VIBE_TRADING_BENZINGA_MIN_INTERVAL",
        "VIBE_TRADING_GDELT_MIN_INTERVAL",
    }
    | _PROXY_ENV_KEYS
)

_RUNTIME_ENV_PREFIXES = ("LC_",)


def _is_runtime_env_key_allowed(key: str) -> bool:
    """Return whether an environment key is safe for generated backtest code."""

    return key in _RUNTIME_ENV_KEYS or key.startswith(_RUNTIME_ENV_PREFIXES)


def _copy_runtime_env() -> dict[str, str]:
    """Copy the narrow environment needed by the backtest subprocess.

    Generated strategy code is executed in this subprocess, so avoid inheriting
    LLM, API server, broker, live-trading, or advisory credentials by default.
    The allowlist keeps OS/Python basics, proxy/cert settings, and read-only
    market-data configuration needed by the built-in loaders.
    """

    return {key: value for key, value in os.environ.items() if _is_runtime_env_key_allowed(key)}


@dataclass
class RunResult:
    """Container for runner execution outputs.

    Attributes:
        success: Whether subprocess exited with code 0.
        exit_code: Subprocess return code.
        stdout: Captured stdout text.
        stderr: Captured stderr text.
        artifacts: Existing artifact file paths keyed by artifact name.
    """

    success: bool
    exit_code: int
    stdout: str
    stderr: str
    artifacts: dict[str, Path]


_ARTIFACTS_SPEC = {
    "defaults": {"required": ["equity", "metrics", "trades"]},
    "schemas": {
        "equity_csv": {
            "columns": [
                {"name": "timestamp", "type": "string"},
                {"name": "ret", "type": "float"},
                {"name": "equity", "type": "float"},
                {"name": "drawdown", "type": "float"},
            ],
        },
        "metrics_csv": {
            "columns": [
                {"name": "final_value", "type": "float"},
                {"name": "total_return", "type": "float"},
                {"name": "annual_return", "type": "float"},
                {"name": "max_drawdown", "type": "float"},
                {"name": "sharpe", "type": "float"},
                {"name": "win_rate", "type": "float"},
                {"name": "trade_count", "type": "integer"},
            ],
        },
        "trade_log": {
            "columns": [
                {"name": "timestamp", "type": "string"},
                {"name": "code", "type": "string"},
                {"name": "side", "type": "string"},
                {"name": "price", "type": "float"},
                {"name": "qty", "type": "float"},
                {"name": "reason", "type": "string"},
            ],
        },
    },
    "artifacts": {
        "equity": {"schema": "equity_csv", "path": "artifacts/equity.csv"},
        "metrics": {"schema": "metrics_csv", "path": "artifacts/metrics.csv"},
        "trades": {"schema": "trade_log", "path": "artifacts/trades.csv"},
        "positions": {"schema": "positions_csv", "path": "artifacts/positions.csv"},
        # Optimiser requests, kept separate from the executed book above. Without
        # this entry the file is written but never appears in the runner's
        # artifact map, so nothing downstream can compare intent against fills.
        "target_positions": {
            "schema": "positions_csv",
            "path": "artifacts/target_positions.csv",
        },
        "run_card_json": {"schema": "json", "path": "run_card.json"},
        "run_card_md": {"schema": "markdown", "path": "run_card.md"},
    },
}


def _expand_artifacts_spec(spec: Dict[str, Any] | None) -> Dict[str, Dict[str, Any]]:
    """Expand artifacts_spec into a name -> metadata dict.

    Args:
        spec: Raw artifact spec.

    Returns:
        Expanded artifact metadata mapping.
    """
    if not isinstance(spec, dict):
        return {}
    schemas = spec.get("schemas") or {}
    artifacts = spec.get("artifacts") or {}
    defaults = spec.get("defaults") or {}
    required = set(defaults.get("required") or [])
    expanded: Dict[str, Dict[str, Any]] = {}
    for name, meta in artifacts.items():
        if not isinstance(meta, dict):
            continue
        schema_name = meta.get("schema")
        schema = schemas.get(schema_name, {}) if isinstance(schemas, dict) else {}
        expanded[name] = {
            "path": meta.get("path"),
            "required": bool(meta.get("required", name in required)),
            "columns": meta.get("columns") or schema.get("columns"),
        }
    return expanded


class Runner:
    """Execute entry scripts inside a run directory and collect outputs."""

    def __init__(self, timeout: int = 300, artifacts_spec: Optional[Dict[str, Any]] = None) -> None:
        """Initialize runner.

        Args:
            timeout: Max subprocess runtime in seconds.
            artifacts_spec: Artifact spec from config.
        """

        self.timeout = timeout
        self.artifacts_spec = artifacts_spec or _ARTIFACTS_SPEC
        self.artifact_entries = _expand_artifacts_spec(self.artifacts_spec)

    def _python_ready(self, python_cmd: str) -> bool:
        """Check whether a Python interpreter can import runtime dependencies.

        Args:
            python_cmd: Interpreter executable path.

        Returns:
            True if required imports succeed, otherwise False.
        """

        try:
            probe = subprocess.run(
                [python_cmd, "-c", "import pandas,numpy; print('ok')"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20,
            )
            return probe.returncode == 0
        except Exception:
            return False

    def _pick_python_interpreter(self) -> str:
        """Pick the first usable interpreter for backtest execution.

        Returns:
            Interpreter command path.
        """

        project_root = Path(__file__).resolve().parents[2]
        candidates = [
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / ".venv" / "bin" / "python",
        ]
        # The current interpreter is the unconditional fallback. Probing it
        # would launch pandas/numpy twice per trial without changing selection.
        for path in candidates:
            if path == Path(sys.executable) or not path.exists():
                continue
            cmd = str(path)
            if self._python_ready(cmd):
                return cmd
        return sys.executable

    def _build_runtime_env(self, run_dir: Path, *, pythonpath_extra: Path | None = None) -> dict[str, str]:
        """Build subprocess env and enforce no-proxy execution.

        Args:
            run_dir: Current run directory.
            pythonpath_extra: Additional path to prepend to PYTHONPATH.

        Returns:
            Environment mapping for subprocess.
        """

        from backtest.strategy_replay import CHILD_ENV

        env = _copy_runtime_env()
        env.update(CHILD_ENV)
        env.update(
            {
                "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUTF8": "1",
            }
        )

        # ``execute()`` replaces HOME with an ephemeral sandbox directory.  The
        # backtest entry point validates ``run_dir`` again in that child
        # process, so its HOME-derived default roots no longer include a run
        # created under the real ``~/.vibe-trading/runs``.  Carry the exact
        # current run directory across the boundary as an explicit root.  Using
        # the run itself (rather than its parent) keeps the sandbox grant as
        # narrow as possible while ensuring artifacts land in the canonical
        # directory indexed by the Reports API.
        allowed_run_roots = [
            item.strip()
            for item in env.get("VIBE_TRADING_ALLOWED_RUN_ROOTS", "").split(",")
            if item.strip()
        ]
        current_run_root = str(run_dir.resolve())
        if current_run_root not in allowed_run_roots:
            allowed_run_roots.append(current_run_root)
        env["VIBE_TRADING_ALLOWED_RUN_ROOTS"] = ",".join(allowed_run_roots)

        if pythonpath_extra:
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(pythonpath_extra) + (os.pathsep + existing if existing else "")

        # Preserve system proxy settings; data sources (OKX/yfinance) need network access.
        # HOME/USERPROFILE are overridden per-execution in ``execute()`` (ephemeral
        # sandbox home, VT-001); the inherited value from the allowlist is only a
        # fallback if that temp-dir creation fails.

        return env

    def _run_sandboxed(self, cmd: list[str], run_kwargs: dict[str, Any]) -> "subprocess.CompletedProcess[str]":
        """Run the subprocess, dropping to ``vibe-sandbox`` when the host allows it.

        When the UID drop is unavailable — no such user (the common case outside
        the hardened container) or the caller lacks CAP_SETUID — a clear WARNING
        is logged and the process runs without the drop. The AST static defense in
        backtest/runner.py stays active regardless, so this fallback is safe.
        """
        creds = _resolve_sandbox_credentials()
        if creds is not None:
            user, group = creds
            try:
                return subprocess.run(cmd, user=user, group=group, **run_kwargs)
            except (PermissionError, LookupError, OSError) as exc:
                logger.warning(
                    "Sandbox UID drop to %r failed (%s); running the generated-code "
                    "subprocess WITHOUT the privilege-drop layer. The AST static "
                    "defense (backtest/runner.py) remains active.",
                    user,
                    exc,
                )
        return subprocess.run(cmd, **run_kwargs)

    def execute(
        self,
        entry_script: Path,
        run_dir: Path,
        *,
        cwd: Path | None = None,
        cli_args: list[str] | None = None,
    ) -> RunResult:
        """Run entry script and collect logs and artifacts.

        Args:
            entry_script: Entry script path.
            run_dir: Current run directory.
            cwd: Working directory for subprocess (default: entry_script.parent).
            cli_args: Additional CLI arguments appended to subprocess command.

        Returns:
            RunResult object with redacted process output and discovered artifacts.
        """
        from src.tools.redaction import redact_text

        console.print(f"[blue]Runner: executing {entry_script}[/blue]")
        stdout_path = run_dir / "logs" / "runner_stdout.txt"
        stderr_path = run_dir / "logs" / "runner_stderr.txt"
        stdout_path.parent.mkdir(parents=True, exist_ok=True)

        start_time = time.time()
        console.print("[dim]Runner: starting backtest subprocess...[/dim]")

        effective_cwd = cwd or entry_script.parent
        pythonpath_extra = cwd if cwd else None
        env = self._build_runtime_env(run_dir, pythonpath_extra=pythonpath_extra)
        python_cmd = self._pick_python_interpreter()
        console.print(f"[dim]Runner: using Python: {python_cmd}[/dim]")

        # The rlimit ceiling is applied by the exec'd interpreter itself, never
        # by a preexec_fn — see _SANDBOX_RLIMIT_BOOTSTRAP for why (#1355).
        bootstrap = _rlimit_bootstrap_argv()
        cmd = [python_cmd, *(bootstrap or []), str(entry_script)]
        if cli_args:
            cmd.extend(cli_args)

        # VT-001 defense-in-depth: give the generated-code subprocess an ephemeral
        # HOME (so it can't read the persistent ~/.vibe-trading secrets/state),
        # drop to an unprivileged UID where the hardened container supports it,
        # and cap its address space / fd count on top of the wall-clock timeout.
        real_home = None
        home_value = env.get("HOME") or env.get("USERPROFILE")
        if home_value:
            real_home = Path(home_value)
        elif pwd is not None:
            try:
                real_home = Path.home()
            except (RuntimeError, OSError):
                real_home = None

        sandbox_home: Path | None = None
        try:
            sandbox_home = _prepare_sandbox_home(real_home)
        except OSError as exc:
            logger.warning(
                "Could not create ephemeral sandbox HOME (%s); subprocess inherits HOME.",
                exc,
            )
        if sandbox_home is not None:
            env["HOME"] = str(sandbox_home)
            env["USERPROFILE"] = str(sandbox_home)
            # Keep well-behaved (platformdirs) library caches persistent so the
            # ephemeral HOME does not force a full re-download every run.
            if real_home is not None:
                env["XDG_CACHE_HOME"] = str(real_home / ".cache")
            _keep_user_site(env, python_cmd, real_home)

        run_kwargs: dict[str, Any] = dict(
            cwd=str(effective_cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=self.timeout,
            env=env,
            encoding="utf-8",
            errors="ignore",
        )
        try:
            confined = _landlock_confined(cmd, run_dir=run_dir,
                                          sandbox_home=sandbox_home, real_home=real_home)
            process = self._run_sandboxed(confined, run_kwargs)
        finally:
            if sandbox_home is not None:
                shutil.rmtree(sandbox_home, ignore_errors=True)

        elapsed = time.time() - start_time
        console.print(f"[blue]Runner: subprocess finished in {elapsed:.2f}s[/blue]")

        stdout = redact_text(process.stdout)
        stderr = redact_text(process.stderr)
        stdout_path.write_text(stdout, encoding="utf-8")
        stderr_path.write_text(stderr, encoding="utf-8")

        if stdout:
            console.print(f"[dim]Runner stdout:[/dim]\n{stdout}")
        if stderr:
            console.print(f"[red]Runner stderr:[/red]\n{stderr}")

        artifacts: dict[str, Path] = {}
        for name, info in self.artifact_entries.items():
            rel_path = info.get("path")
            if not isinstance(rel_path, str) or not rel_path.strip():
                continue
            target = run_dir / Path(rel_path)
            if target.exists():
                artifacts[name] = target

        success = process.returncode == 0
        return RunResult(
            success=success,
            exit_code=process.returncode,
            stdout=stdout,
            stderr=stderr,
            artifacts=artifacts,
        )
