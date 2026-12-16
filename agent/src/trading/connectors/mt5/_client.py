"""MT5 config, session lifecycle, identity guard, and USD sizing helpers.

The ``MetaTrader5`` Python API is process-global and stateful: one
``initialize()`` per process, module-level functions, ``shutdown()`` to
detach. Account-bound operations run inside :func:`_session` with profile
identity verification. Symbol search uses a separate terminal-path-only
session and reads symbol metadata without account or trading operations.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
import json
import hashlib
import math
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator, Mapping

from src.config.paths import get_runtime_root
from src.trading.connectors.mt5.symbols import normalize_base

CONFIG_FILENAME = "mt5.json"

#: Profiles this connector understands and their account environment.
PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
    "live": "live",
}

#: Guard marker recorded on every payload: the demo/live discriminator is
#: re-verified from the terminal on every session (trade_mode) and the login
#: is pinned against the configured one.
GUARD_MARKER = "terminal_trade_mode+login_pin"


class MT5DependencyError(RuntimeError):
    """Raised when the optional Windows-only ``MetaTrader5`` package is missing."""


class MT5ConfigError(RuntimeError):
    """Raised when the connector configuration or a symbol is missing/invalid."""


class MT5ConnectionError(RuntimeError):
    """Raised when the local MT5 terminal cannot be attached or queried."""


class MT5ProfileMismatchError(RuntimeError):
    """Raised when the terminal account does not match the selected profile."""


@dataclass(frozen=True)
class MT5Config:
    """MT5 connector connection settings (persisted in ``~/.vibe-trading/mt5.json``).

    Args:
        login: Terminal account number; pinned against ``account_info().login``.
        password: Account password (redacted in every public payload).
        server: Broker server name, e.g. ``"Exness-MT5Trial8"``.
        terminal_path: Optional path to ``terminal64.exe`` when several
            terminals are installed.
        profile: ``paper``, ``live-readonly`` or ``live``. ``paper`` means the
            broker's DEMO account.
        symbol_suffix: Broker account-type suffix appended verbatim to base
            symbols (Exness: ``"m"`` → ``EURUSDm``).
        deviation_points: Max market-order slippage in points.
        max_order_volume: Connector-level per-order lot ceiling (demo AND live).
        max_order_notional_usd: Connector-level per-order USD ceiling (demo AND
            live) — defense-in-depth under the live mandate gate.
        timeout: Terminal attach timeout in seconds.
        readonly: Interface symmetry with the other SDK connectors.
    """

    login: int = 0
    password: str = ""
    server: str = ""
    terminal_path: str = ""
    profile: str = "paper"
    symbol_suffix: str = ""
    deviation_points: int = 20
    max_order_volume: float = 1.0
    max_order_notional_usd: float = 10_000.0
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "MT5Config":
        """Build a config from a JSON-like mapping, normalizing the profile."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise MT5ConfigError("profile must be 'paper', 'live-readonly' or 'live'")
        deviation = payload.get("deviation_points")
        login = payload.get("login")
        if login is None or login == "":
            login = 0
        if isinstance(login, str) and login.isascii() and login.isdecimal():
            login = int(login)
        if type(login) is not int or login < 0:
            raise MT5ConfigError("login must be an integer account number")
        return cls(
            login=login,
            password=str(payload.get("password") or ""),
            server=str(payload.get("server") or "").strip(),
            terminal_path=str(payload.get("terminal_path") or "").strip(),
            profile=profile,
            symbol_suffix=str(payload.get("symbol_suffix") or "").strip(),
            deviation_points=20 if deviation in (None, "") else int(deviation),
            max_order_volume=float(payload.get("max_order_volume") or 1.0),
            max_order_notional_usd=float(payload.get("max_order_notional_usd") or 10_000.0),
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(self, **overrides: Any) -> "MT5Config":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        for key, value in overrides.items():
            if value is not None:
                payload[key] = value
        return MT5Config.from_mapping(payload)

    @property
    def environment(self) -> str:
        """Return ``paper`` or ``live`` for this profile."""
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_demo(self) -> bool:
        """Return whether this profile targets the broker's demo account."""
        return self.environment == "paper"


_OVERRIDE_KEYS = ("login", "password", "server", "terminal_path", "profile", "symbol_suffix")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "MT5Config":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = MT5Config.from_mapping(base)
    clean = {k: v for k, v in dict(overrides or {}).items() if k in _OVERRIDE_KEYS and v not in (None, "")}
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    """Return the user-level MT5 config path."""
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> MT5Config:
    """Load MT5 settings from ``~/.vibe-trading/mt5.json``."""
    path = config_path()
    if not path.exists():
        return MT5Config()
    try:
        return MT5Config.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise MT5ConfigError(f"invalid MT5 config at {path}: {exc}") from exc


def save_config(config: MT5Config) -> Path:
    """Persist MT5 settings with owner-only permissions (best-effort on Windows)."""
    return save_private_config(config_path(), config)


def mt5_available() -> bool:
    """Return whether the optional ``MetaTrader5`` package can be imported."""
    try:
        _require_mt5()
        return True
    except MT5DependencyError:
        return False


def _require_mt5() -> ModuleType:
    """Import the Windows-only ``MetaTrader5`` package or fail with an install hint."""
    try:
        import MetaTrader5  # type: ignore[import-not-found]
    except ImportError as exc:
        raise MT5DependencyError(
            "MetaTrader5 is not installed (Windows-only). Install the extra with "
            '`pip install "vibe-trading-ai[mt5]"` and run a local MT5 terminal.'
        ) from exc
    return MetaTrader5


def _missing_fields(cfg: MT5Config) -> list[str]:
    """Fields the connector cannot operate without (login pin is mandatory)."""
    missing = []
    if not cfg.login:
        missing.append("login")
    if not cfg.password:
        missing.append("password")
    if not cfg.server:
        missing.append("server")
    return missing


def _public_config(cfg: MT5Config) -> dict[str, Any]:
    """Redacted config for health/error payloads (never leaks secrets)."""
    login_text = str(cfg.login) if cfg.login else ""
    return {
        "login": (login_text[:2] + "***") if login_text else "",
        "password": "***redacted***" if cfg.password else "",
        "server": cfg.server,
        "terminal_path": cfg.terminal_path,
        "profile": cfg.profile,
        "environment": cfg.environment,
        "is_demo": cfg.is_demo,
        "symbol_suffix": cfg.symbol_suffix,
        "deviation_points": cfg.deviation_points,
        "max_order_volume": cfg.max_order_volume,
        "max_order_notional_usd": cfg.max_order_notional_usd,
        "paper_guard": GUARD_MARKER,
    }


#: The MetaTrader5 API is process-global; sessions must never interleave.
_MT5_LOCK = threading.Lock()


def _last_error(mt5: Any) -> str:
    """Best-effort ``last_error()`` text for diagnostics."""
    try:
        return str(mt5.last_error())
    except Exception:  # noqa: BLE001 - diagnostics must never mask the real error
        return "unknown"


@contextmanager
def _session(cfg: MT5Config) -> Iterator[Any]:
    """Attach to the terminal, verify identity, yield the module, detach.

    Raises:
        MT5DependencyError: The ``MetaTrader5`` package is not installed.
        MT5ConnectionError: The terminal is not running/reachable or the
            account cannot be read.
        MT5ProfileMismatchError: The terminal account's trade mode or login
            does not match the selected profile (fail-closed, bidirectional).
    """
    mt5 = _require_mt5()
    with _MT5_LOCK:
        kwargs: dict[str, Any] = {
            "login": cfg.login,
            "password": cfg.password,
            "server": cfg.server,
            "timeout": int(cfg.timeout * 1000),
        }
        args = (cfg.terminal_path,) if cfg.terminal_path else ()
        if not mt5.initialize(*args, **kwargs):
            raise MT5ConnectionError(
                f"MT5 initialize failed ({_last_error(mt5)}); is the MT5 terminal "
                "installed, running, and logged in to the configured server?"
            )
        try:
            _verified_account(cfg, mt5)
            yield mt5
        finally:
            try:
                mt5.shutdown()
            except Exception:  # noqa: BLE001 - detach must never mask the result
                pass


@contextmanager
def _catalog_session(cfg: MT5Config) -> Iterator[Any]:
    """Attach by terminal path for symbol metadata without account access."""
    if not cfg.terminal_path:
        raise MT5ConfigError("terminal_path is required for MT5 symbol search")
    if not math.isfinite(cfg.timeout) or cfg.timeout <= 0:
        raise MT5ConfigError("MT5 timeout must be finite and positive")
    mt5 = _require_mt5()
    with _MT5_LOCK:
        try:
            if not mt5.initialize(cfg.terminal_path, timeout=int(cfg.timeout * 1000)):
                raise MT5ConnectionError("MT5 terminal catalog attach failed")
            yield mt5
        except _CATALOG_ERRORS:
            raise
        except Exception as exc:
            # Native SDK diagnostics may contain account or local path details.
            raise MT5ConnectionError("MT5 terminal catalog operation failed") from exc
        finally:
            try:
                mt5.shutdown()
            except Exception:
                pass


_CATALOG_ERRORS = (MT5ConfigError, MT5ConnectionError, MT5DependencyError)


def _assert_profile(cfg: MT5Config, account: Any, mt5: Any) -> None:
    """Hard bidirectional identity guard, run inside every session.

    Paper profiles require a DEMO account; live profiles require a REAL
    account; contest accounts are rejected everywhere (fail-closed). The
    configured login is pinned against the terminal's actual login.
    """
    trade_mode = getattr(account, "trade_mode", None)
    if type(trade_mode) is not int or cfg.profile not in PROFILE_ENVIRONMENTS:
        raise MT5ProfileMismatchError("MT5 account mode unavailable. Verify the terminal profile.")
    demo_mode = getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)
    real_mode = getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", 2)
    if cfg.environment == "paper" and trade_mode != demo_mode:
        raise MT5ProfileMismatchError(
            f"paper profile {cfg.profile!r} requires a DEMO account, but the terminal "
            f"is logged in to trade_mode={trade_mode!r} — refusing (fail-closed)."
        )
    if cfg.environment == "live" and trade_mode != real_mode:
        raise MT5ProfileMismatchError(
            f"live profile {cfg.profile!r} requires a REAL account, but the terminal "
            f"is logged in to trade_mode={trade_mode!r} — refusing (fail-closed)."
        )
    terminal_login = getattr(account, "login", None)
    if type(terminal_login) is not int or terminal_login <= 0 or terminal_login != cfg.login:
        raise MT5ProfileMismatchError("MT5 login mismatch. Check the selected terminal account.")
    if not cfg.server or getattr(account, "server", None) != cfg.server:
        raise MT5ProfileMismatchError("MT5 server mismatch. Check the configured server name.")


def _verified_account(cfg: MT5Config, mt5: Any) -> Any:
    """Check the current terminal account, including changes since initialize."""
    account = mt5.account_info()
    if account is None:
        raise MT5ConnectionError("MT5 account unavailable. Check terminal login.")
    _assert_profile(cfg, account, mt5)
    return account


def _account_scope(cfg: MT5Config) -> str:
    """Keep identical login numbers on different servers or modes separate."""
    return hashlib.sha256(f"mt5:{cfg.environment}:{cfg.login}:{cfg.server}".encode()).hexdigest()


def _book(rows: Any, operation: str) -> tuple:
    """An empty MT5 tuple is valid. None and unexpected shapes indicate failure."""
    if not isinstance(rows, tuple) or any(row is None for row in rows):
        raise MT5ConnectionError(f"MT5 {operation} unavailable. Check the terminal and retry.")
    return rows


def _catalog_symbol(mt5: Any, cfg: MT5Config, symbol: str) -> str:
    """Resolve metadata without selecting a symbol or guessing between aliases."""
    raw = symbol.strip()
    if raw.upper().endswith("=X"):
        raw = raw[:-2]
    base = normalize_base(raw)
    if not base or not all(char.isalnum() or char == "." for char in base):
        raise MT5ConfigError("symbol search requires an explicit symbol")
    # A caller naming a native case-sensitive symbol keeps that exact identity.
    # A configured suffix is an explicit preference for canonical pair queries.
    candidates = [raw] if raw != base else []
    if cfg.symbol_suffix:
        candidates.append(base + cfg.symbol_suffix)
    candidates.extend((raw, base))
    for name in dict.fromkeys(candidates):
        if mt5.symbol_info(name) is not None:
            return name
    rows = mt5.symbols_get(group=f"{base}*")
    if rows is None:
        raise MT5ConnectionError("MT5 symbol catalog unavailable")
    matches = sorted({
        str(getattr(info, "name", "")) for info in rows
        if str(getattr(info, "name", "")).upper().startswith(base)
    })
    if len(matches) > 1:
        raise MT5ConfigError("ambiguous broker symbol; specify an exact native symbol or configured suffix")
    if not matches:
        raise MT5ConfigError("symbol not offered by the configured MT5 terminal")
    return matches[0]


def _resolve_symbol(mt5: Any, cfg: MT5Config, symbol: str) -> str:
    """Resolve one broker identity, then select it in Market Watch."""
    name = _catalog_symbol(mt5, cfg, symbol)
    if not mt5.symbol_select(name, True):
        raise MT5ConfigError(f"symbol {name!r} could not be selected in Market Watch")
    return name


def _tick_mid(mt5: Any, name: str) -> float | None:
    """Mid price from the current tick, ``None`` when unpriceable."""
    tick = mt5.symbol_info_tick(name)
    if tick is None:
        return None
    bid, ask = getattr(tick, "bid", None), getattr(tick, "ask", None)
    if all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in (bid, ask)):
        return (bid + ask) / 2.0 if ask >= bid else None
    last = getattr(tick, "last", None)
    return last if type(last) in (int, float) and math.isfinite(last) and last > 0 else None


def _usd_contract_value(
    mt5: Any, cfg: MT5Config, name: str, lots: float, *, limit_price: float | None = None,
) -> float | None:
    """USD value of ``lots`` of broker symbol ``name``, ``None`` on any failure.

    1 lot == ``trade_contract_size`` units of the base currency. Quote-USD
    pairs price via the tick mid; base-USD pairs are exact; crosses convert
    the base through its ``<BASE>USD``/``USD<BASE>`` pair when the broker
    offers one (suffix-aware). Unresolvable → ``None`` (fail-closed).
    """
    info = mt5.symbol_info(name)
    if info is None or getattr(info, "name", None) != name:
        return None
    size = getattr(info, "trade_contract_size", None)
    inputs = (size, lots) if limit_price is None else (size, lots, limit_price)
    if any(type(n) not in (int, float) or not math.isfinite(n) or n <= 0 for n in inputs):
        return None
    base = getattr(info, "currency_base", None)
    profit = getattr(info, "currency_profit", None)
    if not all(isinstance(c, str) and c.isascii() and c.isalpha() for c in (base, profit)):
        return None
    base, profit = base.upper(), profit.upper()
    units = lots * size
    if base == "USD":
        value = units
    elif profit == "USD":
        mid = _tick_mid(mt5, name)
        if mid is None:
            return None
        # Only a USD quote can be compared directly to a USD unit price.
        value = units * max(mid, limit_price or 0.0)
    else:
        rate = _base_usd_rate(mt5, cfg, base)
        if rate is None:
            return None
        value = units * rate
    return value if math.isfinite(value) and value > 0 else None


def _base_usd_rate(mt5: Any, cfg: MT5Config, base: str) -> float | None:
    """Require the conversion contract itself to confirm both currencies."""
    for left, right in ((base, "USD"), ("USD", base)):
        for suffix in dict.fromkeys((cfg.symbol_suffix, "")):
            name = left + right + suffix
            info = mt5.symbol_info(name)
            if info is None:
                continue
            if (getattr(info, "name", None) != name
                    or getattr(info, "currency_base", None) != left
                    or getattr(info, "currency_profit", None) != right):
                return None
            mid = _tick_mid(mt5, name)
            if mid is None or not math.isfinite(mid):
                return None
            return mid if right == "USD" else 1.0 / mid
    return None
