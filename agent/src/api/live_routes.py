"""Live-trading channel HTTP routes (consent commit, kill switch, C2 status, runner control).

Mounted by ``agent/api_server.py`` via ``register_live_routes(app)``.

These are the privileged SURFACE actions of the live-trading channel
(live-trading SPEC, Consent §1/§3/§4). None is an agent tool:

- ``POST /mandate/commit``  — the single mandate writer (commit_mandate)
- ``POST /live/halt``       — trip the kill switch (P5 trip_halt)
- ``POST /live/resume``     — clear the kill switch (P5 clear_halt)
- ``GET /live/status``      — per-broker auth + mandate + runner + halt state (C2)
- ``POST /live/authorize``  — discover-only OAuth bootstrap on-ramp (C2)
- ``POST /live/runner/start`` — start the persistent §7.5 runner
- ``POST /live/runner/stop``  — stop the persistent §7.5 runner
- ``GET /live/accounts``      — the broker accounts a mandate can be bound to

Each best-effort relays a ``mandate.committed`` / ``live.halted`` / ``live.action``
event through the EXISTING session EventBus, so the frontend's already-wired
``/sessions/{id}/events`` SSE stream reflects the state change. No new bus.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import logging
import sys as _sys
import time
import threading
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from src.trading.verification import (
    _CREDENTIAL_SOURCES, _ENVIRONMENT_IDENTITIES, _CONNECTION_STATES, _ERROR_CODES,
    _closed_vocabulary, _canonical_utc_timestamp, _verification_scope, diagnostic_summary,
)
from src.live.mandate.sdk_accounts import SDK_ACCOUNT_BROKERS, AlpacaAccountUnavailable, sdk_account_choices
from src.live.runtime.decision_budget import DecisionBudget, DecisionSettings

logger = logging.getLogger(__name__)


# ============================================================================
# Pydantic Models (live-exclusive; defined locally, monkeypatch-safe via re-export)
# ============================================================================


class CommitMandateRequest(BaseModel):
    """Surface-originated mandate commit (Consent §1 / §3).

    This is the ONLY write path that activates a live-trading mandate. It is a
    privileged HTTP action the user surface sends on an explicit click/keypress
    — NOT a tool the agent model can call. ``consent_ack`` MUST be ``true``.
    """

    broker: str = Field(..., min_length=1, max_length=64)
    proposal_id: str = Field(..., pattern=r"^mp_[0-9a-f]{32}$")
    selected_ordinal: int = Field(..., strict=True, ge=1, le=10)
    adjustments: Optional[Dict[str, Any]] = None
    consent_ack: bool = Field(..., strict=True, description="Explicit affirmative; must be true")
    session_id: Optional[str] = None
    account_ref: str = Field("", max_length=128)
    lifetime_days: int = Field(30, strict=True, ge=1, le=365)


class LiveHaltRequest(BaseModel):
    """Trip or clear the live kill switch (Consent §4).

    Tripping/clearing is a privileged surface action, never an agent tool. When
    ``broker`` is omitted the GLOBAL switch is used (halts every broker).
    """

    broker: Optional[str] = Field(None, max_length=64)
    reason: str = Field("user requested halt", max_length=500)
    session_id: Optional[str] = None


class LiveAuthorizeRequest(BaseModel):
    """Kick off (or describe) the OAuth bootstrap for a live broker (C2).

    Vibe-Trading never holds funds and never operates a venue, so the OAuth
    bootstrap runs through the broker's own user-authorized device flow on the
    client (CLI / desktop MCP), not a server-side redirect. This endpoint is the
    web on-ramp: it tells a Web UI user exactly how to discover/start the flow.
    """

    broker: str = Field(..., min_length=1, max_length=64)


class LiveRunnerControlRequest(BaseModel):
    """Start or stop the persistent live runner for one broker (SPEC §7.5).

    The runner wakes on schedule/market events and trades autonomously inside a
    committed mandate. Starting it is a privileged surface action, never an
    agent tool. A committed, unexpired mandate must already exist.
    """

    broker: str = Field(..., min_length=1, max_length=64)
    session_id: Optional[str] = None


class BrokerAuthState(BaseModel):
    """Per-broker authorization snapshot for ``GET /live/status``."""

    broker: str
    oauth_token_present: bool = Field(..., description="Whether an OAuth token cache exists")
    is_live_broker: bool = Field(..., description="Whether this key is a recognized live broker")
    transport: Optional[str] = Field(None, description="Transport type (broker_sdk, remote_mcp, local_tws)")
    connection_state: Optional[str] = Field(None, description="SDK check result for this profile, separate from trading consent")
    profile_id: Optional[str] = Field(None, description="Verified broker_sdk profile id")
    configured: Optional[bool] = Field(None, description="Whether the selected SDK profile is configured")
    credential_source: Optional[str] = Field(None, description="Credential source label; never credential material")
    sdk_installed: Optional[bool] = Field(None, description="Whether the connector SDK is installed")
    environment_identity: Optional[str] = Field(None, description="How the account environment was identified")
    capabilities: Optional[List[str]] = Field(None, description="Capabilities declared by the verified profile")
    readonly: Optional[bool] = Field(None, description="Whether the verified profile is structurally read-only")
    last_checked_at: Optional[str] = Field(None, description="Timestamp of the latest connector verification")
    error_code: Optional[str] = Field(None, description="Stable redaction-safe connector error code")


class MandateLimits(BaseModel):
    """Flattened active-mandate limits surfaced to the UI (Mandate layer a/b)."""

    max_order_notional_usd: float
    max_total_exposure_usd: float
    max_leverage: float
    max_trades_per_day: int
    allowed_instruments: List[str]
    allowed_symbols: List[str] = Field(default_factory=list)
    account_funding_usd: float


class ActiveMandateState(BaseModel):
    """Active-mandate snapshot with the expiry countdown (SPEC §9 dec. 2)."""

    broker: str
    account_ref: str
    created_at: str
    expires_at: str
    expires_in_seconds: Optional[int] = Field(
        None, description="Seconds until expiry; negative when already expired"
    )
    expired: bool
    limits: MandateLimits


class RunnerLivenessState(BaseModel):
    """Runner liveness snapshot via the §7.5 liveness contract."""

    broker: str
    alive: bool
    last_tick: Optional[float] = Field(None, description="Unix epoch of last heartbeat tick")
    last_tick_age_seconds: Optional[float] = None


class LiveBrokerStatus(BaseModel):
    """Combined live-channel status for a single broker."""

    auth: BrokerAuthState
    mandate: Optional[ActiveMandateState] = None
    runner: RunnerLivenessState
    halted: bool = Field(..., description="Per-broker OR global kill switch is tripped")
    decision_budget: Optional[Dict[str, Any]] = None


class LiveStatusResponse(BaseModel):
    """Top-level live-channel status (C2)."""

    global_halted: bool = Field(..., description="Whether the GLOBAL kill switch is tripped")
    brokers: List[LiveBrokerStatus]


# ============================================================================
# Runner state (module-level; monkeypatched by tests via api_server re-export)
# ============================================================================

_runner_tasks: Dict[str, "asyncio.Task[Any]"] = {}
_runner_factory: Optional[Any] = None


# ============================================================================
# Connector verify cache (bounded 15s, credential-free, fake-clock testable)
# ============================================================================

_CACHE_TTL_SECONDS = 15.0


class _ConnectorVerifyCache:
    """Keep only the latest explicit check for unchanged profile settings."""

    def __init__(self, ttl: float = _CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl
        self._store: dict[str, tuple[tuple, float, dict]] = {}
        self._active: dict[str, object] = {}
        self._lock = threading.Lock()
        self._clock = time.monotonic

    def get(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """Return a recent, scoped status without opening a broker connection."""
        with self._lock:
            entry = self._store.get(profile_id)
            if entry is None:
                return None
            scope, checked_at, payload = entry
            try:
                if 0 <= self._clock() - checked_at < self._ttl and scope == _verification_scope(profile_id):
                    return dict(payload)
            except (OSError, ValueError, ImportError):
                pass
            self._store.pop(profile_id, None)
            return None

    def begin(self, profile_id: str) -> tuple:
        """Retire earlier results before I/O and return this check's token and scope."""
        with self._lock:
            self._store.pop(profile_id, None)
            token = self._active[profile_id] = object()
            return token, _verification_scope(profile_id)

    def publish(self, profile_id: str, check: tuple, payload: dict) -> bool:
        """Publish only if this request still owns the original settings."""
        token, scope = check
        with self._lock:
            if self._active.get(profile_id) is not token:
                return False
            del self._active[profile_id]
            if scope != _verification_scope(profile_id):
                return False
            self._store[profile_id] = (scope, self._clock(), dict(payload))
            return True

    def clear(self) -> None:
        """Drop entries and revoke any checks in flight."""
        with self._lock:
            self._store.clear()
            self._active.clear()


_connector_verify_cache = _ConnectorVerifyCache()


def _check_connector_status(profile_id: str, force: bool | None = None) -> Dict[str, Any]:
    """Resolve a connector profile and return its verify envelope.

    Default polling is passive. Only the explicit verify endpoint supplies a
    boolean, with True bypassing the cache and False permitting a cache hit.
    Known broker/SDK exceptions are normalised into a stable envelope; raw
    exception objects and credential-bearing strings never escape.
    """
    if not force:
        cached = _connector_verify_cache.get(profile_id)
        if cached is not None:
            return cached
        if force is None:
            # A local profile can be offered for verification without opening
            # a gateway or resolving account credentials on every page load.
            return {"profile_id": profile_id, "connection_state": "ready"}

    from src.trading.service import check_connection

    from src.trading.profiles import profile_by_id

    profile = profile_by_id(profile_id)
    try:
        check = _connector_verify_cache.begin(profile_id)
    except (OSError, ValueError, ImportError):
        raise HTTPException(503, "Cannot inspect connector configuration. Check local settings and retry.") from None
    try:
        report = check_connection(profile_id)
    except Exception:
        report = {}
    sanitized = diagnostic_summary(profile, report)
    try:
        published = _connector_verify_cache.publish(profile_id, check, sanitized)
    except (OSError, ValueError, ImportError):
        published = False
    if not published:
        raise HTTPException(409, "Connector settings or verification changed. Refresh status and verify again.")
    return sanitized


# ============================================================================
# Exception (live-exclusive)
# ============================================================================


class LiveRunnerUnavailable(RuntimeError):
    """Raised when a live runner cannot be wired (broker not configured/authorized).

    Distinct from a programming error so the start endpoint can map it to a 503
    rather than a 500: the runtime is fine, the broker channel just isn't ready.
    """


# ============================================================================
# Host resolution — shared deps and monkeypatched symbols
# ============================================================================


def _host() -> Any:
    """Return the host ``api_server`` module for shared deps and monkeypatched symbols."""
    return _sys.modules.get("api_server") or _sys.modules.get("agent.api_server")


# ============================================================================
# Helper functions
# ============================================================================


def _emit_live_event(session_id: Optional[str], event_type: str, data: Dict[str, Any]) -> None:
    """Best-effort relay of a live-channel event through the existing bus.

    The event flows out the existing ``/sessions/{session_id}/events`` SSE
    stream. Notifications never gate autonomy (SPEC Consent §5): a relay failure
    or a missing session is swallowed — the state change already happened on disk.
    """
    if not session_id:
        return
    try:
        svc = _host()._get_session_service()
        if svc and svc.get_session(session_id):
            svc.event_bus.emit(session_id, event_type, data)
    except Exception:  # pragma: no cover - relay is non-blocking by contract
        logger.debug("live event relay failed for %s/%s", session_id, event_type, exc_info=True)


def _live_broker_adapter(broker: str) -> Any:
    """Build an ``MCPServerAdapter`` for a live broker from the user-side config.

    Raises:
        LiveRunnerUnavailable: When no MCP server is configured for the broker.
    """
    from src.config.loader import load_agent_config
    from src.tools.mcp import MCPServerAdapter

    try:
        from src.config.schema import is_live_broker_entry
    except Exception:  # pragma: no cover - older schema without URL detection
        is_live_broker_entry = None  # type: ignore[assignment]

    cfg = load_agent_config()
    servers = getattr(cfg, "mcp_servers", {}) or {}
    for name, server_cfg in servers.items():
        is_match = name == broker
        if not is_match and is_live_broker_entry is not None and broker == "robinhood":
            try:
                is_match = is_live_broker_entry(name, server_cfg)
            except Exception:  # pragma: no cover
                is_match = False
        if is_match:
            return MCPServerAdapter(name, server_cfg)
    raise LiveRunnerUnavailable(f"no MCP server configured for live broker {broker!r}")


def _mandate_account_ref(broker: str) -> str:
    """Return the account the broker's committed mandate is bound to, or ``""``."""
    from src.live.mandate.store import load_mandate

    mandate = load_mandate(broker)
    return mandate.consent.account_ref.strip() if mandate is not None else ""


def _live_account_choices(broker: str) -> List[Dict[str, Any]]:
    """Read the accounts a live broker's login can reach, as picker rows.

    Raises:
        LiveRunnerUnavailable: When the broker channel is not configured.
        ValueError: When the broker lists no accounts, the read failed, or the
            reply could not be mapped.
    """
    from src.trading.service import runner_account_choices, runner_tool_name

    if broker in SDK_ACCOUNT_BROKERS:
        try:
            return sdk_account_choices(broker)
        except AlpacaAccountUnavailable as exc:
            raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from exc
    accounts_tool = runner_tool_name(broker, "accounts")
    if accounts_tool is None:
        raise ValueError(f"{broker} does not list accounts")
    adapter = _host()._live_broker_adapter(broker)
    choices = runner_account_choices(broker, adapter.call_tool(accounts_tool, {}))
    if choices is None:
        raise ValueError(f"{broker} does not list accounts")
    return choices


def _fetch_broker_ceilings(broker: str, account_ref: str = "") -> Optional[Dict[str, Any]]:
    """Best-effort fetch of broker-side account ceilings for the commit re-check.

    Returns None on failure. A scoped MCP commit requires fresh ceilings
    from the selected account. Other channels retain their existing checks.
    """
    # An MCP server sharing an SDK broker's name may use another login.
    # Its account summary cannot attest to the selected SDK account.
    if broker in SDK_ACCOUNT_BROKERS:
        return None
    h = _host()
    try:
        adapter = h._live_broker_adapter(broker)
    except LiveRunnerUnavailable:
        return None
    try:
        from src.trading.accounts import mapped_live_read
        from src.trading.service import runner_arguments, runner_tool_name

        account_tool = runner_tool_name(broker, "account") or "get_account"
        result = adapter.call_tool(account_tool, runner_arguments(broker, "account", account_ref))
    except Exception:  # pragma: no cover - status/commit must never raise here
        logger.debug("broker ceiling fetch failed for %s", broker, exc_info=True)
        return None
    if not isinstance(result, dict) or result.get("status") == "error":
        return None
    try:
        summary = mapped_live_read(broker, "account", result, account_ref)
        if broker == "robinhood":
            from src.trading.connectors.robinhood.mcp import funding_ceiling

            summary = {"account_funding_usd": funding_ceiling(result)}
    except ValueError:
        logger.debug("broker ceiling reply for %s could not be mapped", broker, exc_info=True)
        return None
    if summary is not None:
        payload: Any = summary
    else:
        payload = result.get("result") if isinstance(result.get("result"), dict) else result
    funding: Optional[float] = None
    for key in ("account_funding_usd", "buying_power", "cash", "portfolio_value", "equity"):
        raw = payload.get(key) if isinstance(payload, dict) else None
        try:
            if raw is not None:
                funding = float(raw)
                break
        except (TypeError, ValueError):
            continue
    if funding is None or not math.isfinite(funding) or funding <= 0:
        return None
    return {
        "account_funding_usd": funding,
        "max_order_notional_usd": funding,
        "max_total_exposure_usd": funding,
    }


def _known_live_brokers() -> List[str]:
    """Return the recognized live-broker keys (SPEC §7.2) — OAuth/mandate path only."""
    from src.config.schema import LIVE_BROKER_SERVER_KEYS

    return sorted(LIVE_BROKER_SERVER_KEYS)


def _live_broker_sdk_connectors() -> List[str]:
    """Return the recognized broker_sdk connector keys from the profile registry.

    These are direct-SDK connectors (e.g. Longbridge) that appear in
    ``/live/status`` but are NOT OAuth/mandate live brokers.  They are
    discovered from the profile registry rather than a hard-coded list.
    """
    from src.trading.profiles import list_profiles

    seen: set[str] = set()
    result: list[str] = []
    for profile in list_profiles():
        if profile.environment == "live" and profile.transport == "broker_sdk":
            if profile.connector not in seen:
                seen.add(profile.connector)
                result.append(profile.connector)
    return sorted(result)


def _oauth_token_present(broker: str) -> bool:
    """Return whether an OAuth token cache exists for a broker (C2 auth state)."""
    try:
        from src.live.paths import broker_dir

        oauth_dir = broker_dir(broker) / "oauth"
        return oauth_dir.is_dir() and any(oauth_dir.iterdir())
    except Exception:  # pragma: no cover - status must never raise
        logger.debug("oauth presence check failed for %s", broker, exc_info=True)
        return False


def _active_mandate_state(broker: str) -> Optional[ActiveMandateState]:
    """Build the active-mandate snapshot for a broker, or ``None`` when absent."""
    from src.live.mandate.model import MANDATE_SCHEMA_VERSION, consent_current, parse_expiry
    from src.live.mandate.store import load_mandate

    mandate = load_mandate(broker)
    if mandate is None or mandate.schema_version != MANDATE_SCHEMA_VERSION:
        return None

    consent = mandate.consent
    caps = mandate.hard_caps
    now = datetime.now(timezone.utc)
    created = parse_expiry(consent.created_at)
    if created is None or created > now:
        return None
    expires_dt = parse_expiry(consent.expires_at)
    expires_in = int((expires_dt - now).total_seconds()) if expires_dt else None
    expired = not consent_current(consent, now)

    return ActiveMandateState(
        broker=broker,
        account_ref=consent.account_ref,
        created_at=consent.created_at,
        expires_at=consent.expires_at,
        expires_in_seconds=expires_in,
        expired=expired,
        limits=MandateLimits(
            max_order_notional_usd=caps.max_order_notional_usd,
            max_total_exposure_usd=caps.max_total_exposure_usd,
            max_leverage=caps.max_leverage,
            max_trades_per_day=caps.max_trades_per_day,
            allowed_instruments=[str(getattr(i, "value", i)) for i in caps.allowed_instruments],
            allowed_symbols=list(mandate.universe.allowed_symbols),
            account_funding_usd=caps.account_funding_usd,
        ),
    )


def _runner_liveness_state(broker: str) -> RunnerLivenessState:
    """Build the runner-liveness snapshot for a broker (SPEC §7.5 contract)."""
    task = _host()._runner_tasks.get(broker)
    alive = task is not None and not task.done()
    tick: Optional[float] = None
    age: Optional[float] = None
    try:
        from src.live.runtime import liveness

        alive = alive or bool(liveness.is_runner_alive(broker))
        raw_tick = liveness.last_tick(broker)
        if raw_tick is not None:
            tick = float(raw_tick) / 1000
            age = max(0.0, time.time() - tick)
    except Exception:  # pragma: no cover - liveness module is built concurrently
        logger.debug("runner liveness lookup failed for %s", broker, exc_info=True)

    return RunnerLivenessState(broker=broker, alive=alive, last_tick=tick, last_tick_age_seconds=age)


def _decision_budget_state(broker: str) -> Dict[str, Any] | None:
    """Read model spending controls without probing broker credentials."""
    from src.trading.service import broker_supports_live_runner

    if not broker_supports_live_runner(broker):
        return None
    try:
        return DecisionBudget(broker).snapshot(datetime.now(timezone.utc))
    except Exception:
        logger.warning("could not read live model spending state", exc_info=True)
        return {"error": "model spending state is unreadable; runner cannot start"}


async def _run_live_session_attempt(
    svc: Any, session_id: str, prompt: str, *, usage_callback: Any = None,
) -> Dict[str, Any]:
    """Own a queued session attempt until completion or cooperative cancellation.

    Args:
        svc: The public session service used by the live runner.
        session_id: The runner's dedicated session.
        prompt: The mandate-bound autonomous tick prompt.

    Returns:
        The submission receipt plus the completed attempt's result.

    Raises:
        RuntimeError: If submission has no attempt id or execution fails.
        asyncio.CancelledError: After a stopped tick's attempt has terminated.
    """
    loop = asyncio.get_running_loop()
    completed = loop.create_future()
    receipt: Dict[str, Any] = {}
    early_results: Dict[str, Dict[str, Any]] = {}

    def on_terminal(event: Any) -> None:
        if (
            event.session_id == session_id
            and usage_callback is not None
            and event.event_type == "item.delta"
            and event.data.get("kind") in {"run.usage", "run.usage_unavailable"}
        ):
            try:
                usage_callback(event.data if event.data.get("kind") == "run.usage" else {})
            except Exception:
                svc.cancel_current(session_id)
                logger.warning("live model budget stopped the active decision", exc_info=True)
            return
        if event.session_id != session_id or event.event_type not in {
            "run.completed", "run.failed", "run.cancelled"
        }:
            return
        data = {**event.data, "status": event.event_type.split(".", 1)[1]}

        def settle() -> None:
            attempt_id = data.get("turn_id")
            if not receipt:
                early_results[attempt_id] = data
            elif attempt_id == receipt.get("attempt_id") and not completed.done():
                completed.set_result(data)

        loop.call_soon_threadsafe(settle)

    svc.event_bus.add_listener(on_terminal)
    try:
        receipt = await svc.send_message(session_id, prompt)
        attempt_id = receipt.get("attempt_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            raise RuntimeError("live session submission returned no attempt id")
        if attempt_id in early_results:
            completed.set_result(early_results[attempt_id])
        try:
            terminal = await asyncio.shield(completed)
        except asyncio.CancelledError:
            svc.cancel_current(session_id)
            # Session execution is a separate task (and may own an AgentRuntime
            # thread). Cancelling only this waiter cannot stop that execution.
            await asyncio.shield(completed)
            raise
        if terminal["status"] != "completed":
            raise RuntimeError(str(terminal.get("error") or terminal["status"]))
        return {
            **receipt, "status": "success", "content": terminal.get("summary", ""),
            "run_dir": terminal.get("run_dir"),
        }
    finally:
        svc.event_bus.remove_listener(on_terminal)


def _build_live_runner(broker: str) -> Any:
    """Construct a fully-wired ``LiveRunner`` for a broker (SPEC §7.5 R-INT).

    Wires the runner to the real surfaces — the public ``SessionService`` agent
    caller (never the protected loop internals), the broker's READ/WRITE MCP
    tools, the R4 reconciler, the R1 scheduler, and R3 market-hours triggers —
    and injects an audit ``event_callback`` so every autonomous live action is
    broadcast as a ``live.action`` SSE event on the runner's session bus.

    Raises:
        LiveRunnerUnavailable: When the broker channel is not configured.
    """
    h = _host()

    # _runner_factory is monkeypatched on host by tests
    factory = getattr(h, "_runner_factory", None)
    if factory is not None:
        return factory(broker)

    from functools import partial

    from src.live.audit import write_live_action
    from src.live.runtime.flatten import flatten_and_cancel
    from src.live.runtime.reconcile import reconcile
    from src.live.runtime.runner import LiveRunner
    from src.live.runtime.scheduler import Scheduler
    from src.live.runtime.triggers import Trigger
    from src.trading.accounts import mapped_live_read
    from src.trading.service import (
        runner_arguments,
        runner_requires_account,
        runner_tool_name,
    )

    requires_account = runner_requires_account(broker)
    if requires_account and not h._mandate_account_ref(broker):
        raise LiveRunnerUnavailable(
            f"the {broker} mandate is not bound to an account; commit it again with an account"
        )

    def _account(expected_account: str | None = None) -> str:
        """Resolve the mandate's account on every broker call.

        Re-reading it per call means a mandate re-committed to another account
        is followed at once, and one whose account disappeared stops the
        runner's broker calls instead of falling back to a default account.
        """
        if not requires_account:
            return ""
        account_ref = h._mandate_account_ref(broker)
        if not account_ref:
            raise RuntimeError(f"the {broker} mandate is not bound to an account")
        if expected_account is not None and expected_account != account_ref:
            raise RuntimeError("Mandate account changed during halt. Check the original account.")
        return account_ref

    def _tool(operation: str) -> str:
        remote_tool = runner_tool_name(broker, operation)
        if remote_tool is None:
            raise LiveRunnerUnavailable(
                f"live runner for {broker!r} does not define remote tool {operation!r}"
            )
        return remote_tool

    positions_tool = _tool("positions")
    balance_tool = _tool("account")
    open_orders_tool = _tool("orders")
    submit_order_tool = _tool("submit_order")
    cancel_order_tool = _tool("cancel_order")

    # _live_broker_adapter is monkeypatched on host by tests
    adapter = h._live_broker_adapter(broker)

    def _read(remote_tool: str, operation: str, record_key: str | None = None):
        """Wrap adapter.call_tool into a READ callable with a normalized payload.

        The MCP adapter returns ``{"status": "error", ...}`` envelopes instead
        of raising, and wraps successful values in ``{"status": "ok",
        "data": ...}``. Normalize at the boundary so consumers (reconcile and
        the halt sweep) receive broker records — or the balance dict — not
        envelopes: error envelopes raise, success payloads unwrap to ``data``
        (with the pinned ``record_key`` extracted for positions/orders record
        reads, e.g. ``data.positions`` / ``data.orders``). Bare values pass
        through unchanged. A connector with a mapped reply shape (Robinhood,
        whose records sit under ``data.data``) is unwrapped by that mapping
        instead, and a reply that does not match it raises.
        """
        def read(*, expected_account: str | None = None) -> Any:
            selected = _account(expected_account)
            payload = adapter.call_tool(remote_tool, runner_arguments(broker, operation, selected))
            if selected and selected != _account():
                raise RuntimeError("Mandate account changed during broker read. Retry with the current mandate.")
            if isinstance(payload, list) and not requires_account:
                return payload  # injected/legacy bare response
            if isinstance(payload, dict) and payload.get("status") == "error":
                raise RuntimeError(str(payload.get("error") or "broker read failed"))
            try:
                mapped = mapped_live_read(broker, operation, payload, selected)
            except ValueError as exc:
                raise RuntimeError(f"{remote_tool}: {exc}") from exc
            if mapped is not None:
                return mapped
            if not isinstance(payload, dict) or payload.get("status") != "ok":
                return payload
            data = payload.get("data")
            if record_key is None:
                return data
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                records = data.get(record_key)
                if isinstance(records, list):
                    return records
                raise RuntimeError(
                    f"broker read response missing {record_key!r} records"
                )
            raise RuntimeError("broker read response has no data payload")
        return read

    def _submit(order: Dict[str, Any], *, expected_account: str | None = None) -> Dict[str, Any]:
        # The mandate's account wins over anything the order dict carries.
        bound = {**order, **runner_arguments(broker, "orders", _account(expected_account))}
        if order.get("action") == "cancel":
            return adapter.call_tool(cancel_order_tool, bound)
        return adapter.call_tool(submit_order_tool, bound)

    def _sweep(key, submit, read_positions, read_open_orders):
        # An independent tick may follow a new account. A sweep must never
        # redirect previously read orders or positions to that account.
        selected = h._mandate_account_ref(key) if requires_account else ""
        return flatten_and_cancel(
            key,
            partial(submit, expected_account=selected or ""),
            partial(read_positions, expected_account=selected or ""),
            partial(read_open_orders, expected_account=selected or ""),
        )

    svc = h._get_session_service()
    session = svc.create_session(title=f"live-runner:{broker}")
    session_id = session.session_id

    budget = DecisionBudget(broker)
    settings = budget.settings()

    async def _agent_caller(sid: str, prompt: str) -> Dict[str, Any]:
        from src.live.halt import trip_halt

        decision = None
        failed = False
        try:
            decision = budget.begin(settings, datetime.now(timezone.utc))
            if decision is None:
                return {"status": "waiting"}
            # Broker state and the pinned mandate are reconstructed each tick.
            # Previous model conversations are neither authority nor input.
            tick_session = svc.create_session(title=f"live-decision:{broker}")

            def record_usage(data: Dict[str, Any]) -> None:
                try:
                    budget.record(decision, data, settings, datetime.now(timezone.utc))
                except Exception:
                    trip_halt(by="file", reason="live model spending limit or usage accounting failure", broker=broker)
                    raise

            return await _run_live_session_attempt(
                svc, tick_session.session_id, prompt, usage_callback=record_usage,
            )
        except asyncio.CancelledError:
            failed = True
            raise
        except Exception:
            failed = True
            trip_halt(by="file", reason="live model decision stopped; inspect runtime usage", broker=broker)
            raise
        finally:
            if decision is not None:
                try:
                    budget.finish(decision, settings, datetime.now(timezone.utc))
                except Exception:
                    trip_halt(by="file", reason="live model budget exhausted or provider usage missing", broker=broker)
                    if not failed:
                        raise

    def _audit_with_bus(event: Any) -> Dict[str, Any]:
        return write_live_action(
            event,
            event_callback=lambda etype, record: svc.event_bus.emit(session_id, etype, record),
        )

    runner_holder: Dict[str, Any] = {}

    async def _on_fire(_job: Any) -> None:
        runner = runner_holder.get("runner")
        if runner is not None:
            await runner.run_once()

    scheduler = Scheduler(_on_fire)

    runner = LiveRunner(
        broker,
        agent_caller=_agent_caller,
        reconcile_fn=reconcile,
        read_positions=_read(positions_tool, "positions", "positions"),
        read_balance=_read(balance_tool, "account"),
        read_open_orders=_read(open_orders_tool, "orders", "orders"),
        submit_fn=_submit,
        flatten_fn=_sweep,
        write_audit_fn=_audit_with_bus,
        scheduler=scheduler,
        triggers=[Trigger.market("us_equity")],
        session_id=session_id,
    )
    runner_holder["runner"] = runner
    return runner


def _runner_scheduler_task(runner: Any) -> Optional["asyncio.Task[Any]"]:
    """Return the live task driving the runner's scheduler, or ``None``.

    Neither ``LiveRunner`` nor ``Scheduler`` exposes a public accessor for the
    scheduler loop task (``LiveRunner`` only publishes ``runner_id``;
    ``Scheduler``'s public surface is ``start``/``stop``/``add_job``/
    ``remove_job``/``jobs``), so both hops are read defensively with
    ``getattr``. A runner whose ``run_loop`` declined to start — no mandate, or
    an expired one (``runner.py`` returns before calling ``Scheduler.start``) —
    leaves ``_task`` unset and has nothing to await.
    """
    task = getattr(getattr(runner, "_scheduler", None), "_task", None)
    if task is None or task.done():
        return None
    return task


async def _stop_scheduler(runner: Any) -> None:
    """Tear the runner's scheduler down, tolerating a sync or async ``stop``.

    ``Scheduler.stop`` is a coroutine function, but the ``_Scheduler`` protocol
    in ``runner.py`` types ``stop`` as returning ``Any``, so injected doubles may
    be plain callables. Teardown is best-effort: a scheduler that refuses to
    stop must not turn into an unhandled error inside the driver task.
    """
    stop = getattr(getattr(runner, "_scheduler", None), "stop", None)
    if stop is None:
        return
    try:
        result = stop()
        if inspect.isawaitable(result):
            await result
    except Exception:  # noqa: BLE001 - teardown is best-effort by contract
        logger.warning(
            "live scheduler teardown failed for %s",
            getattr(runner, "broker", "?"),
            exc_info=True,
        )


async def _drive_runner(runner: Any) -> None:
    """Run a runner's ``run_loop`` and stay alive for as long as its scheduler.

    ``run_loop`` is fire-and-forget: it resolves the jobs, calls
    ``Scheduler.start()`` (which only spawns the loop task) and returns. The
    task wrapping this coroutine is the *only* handle
    ``POST /live/runner/stop`` holds, and its ``add_done_callback`` unregisters
    it the moment this coroutine returns — so a driver that returned alongside
    ``run_loop`` would leave the scheduler firing ``run_once()`` on its cadence
    while ``stop`` answered ``was_running: false``.

    Keeping this coroutine parked on the scheduler task makes the driver's
    lifetime the scheduler's lifetime, so cancelling it actually stops trading.
    """
    scheduler_task = None
    try:
        result = runner.run_loop()
        if inspect.isawaitable(result):
            await result
        scheduler_task = _runner_scheduler_task(runner)
        if scheduler_task is None:
            return
        # Shielded: cancelling this task is precisely what ``stop`` does, and the
        # teardown below is what has to reach the scheduler loop task.
        await asyncio.shield(scheduler_task)
    finally:
        # Starting an async runner may itself be cancelled after it spawned its
        # scheduler. Cleanup must cover startup as well as the steady-state wait.
        if scheduler_task is not None or getattr(getattr(runner, "_scheduler", None), "_task", None) is not None:
            await _stop_scheduler(runner)
            from src.live.runtime.liveness import heartbeat_path

            try:
                heartbeat_path(runner.broker).unlink(missing_ok=True)
            except (AttributeError, OSError, ValueError):
                logger.warning("could not clear stopped runner heartbeat", exc_info=True)


async def _cancel_runner_task(task: Any) -> None:
    """Cancel a driver once and wait for its scheduler cleanup.

    Concurrent stop requests share the same driver. A second cancellation
    must not interrupt the first request's asynchronous scheduler teardown.
    Shielding also lets teardown finish if an HTTP client disconnects.

    Args:
        task: The registered runner driver task.
    """
    if not getattr(task, "cancelling", lambda: 0)():
        task.cancel()
    if isinstance(task, asyncio.Future):
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.done():
                raise


async def _stop_live_runners() -> None:
    """Await all registered live drivers before API shutdown completes."""
    tasks = _host()._runner_tasks
    registered = list(tasks.items())
    results = await asyncio.gather(
        *(_cancel_runner_task(task) for _, task in registered), return_exceptions=True
    )
    for (broker, task), result in zip(registered, results):
        if tasks.get(broker) is task and task.done():
            tasks.pop(broker, None)
        if isinstance(result, BaseException):
            logger.error(
                "live runner shutdown failed for %s", broker,
                exc_info=(type(result), result, result.__traceback__),
            )


# ============================================================================
# Route registration
# ============================================================================


AuthDep = Callable[..., Awaitable[Any] | Any]


def register_live_routes(
    app: FastAPI,
    require_auth: AuthDep | None = None,
) -> None:
    """Mount the live-trading routes onto ``app``."""
    h = _host()
    if h is None:
        raise RuntimeError(
            "register_live_routes: api_server module not in sys.modules; "
            "ensure api_server is imported before calling this function"
        )

    if require_auth is None:
        require_auth = h.require_auth

    # All route handlers resolve monkeypatched symbols from host at call time
    # via ``_host()`` so that ``monkeypatch.setattr(api_server, ...)`` works.

    @app.post("/mandate/commit", dependencies=[Depends(require_auth)])
    async def commit_mandate_endpoint(payload: CommitMandateRequest):
        """Commit a user-selected mandate profile — the only mandate write path."""
        if payload.consent_ack is not True:
            raise HTTPException(status_code=400, detail="consent_ack must be true to commit a mandate")

        from src.live.mandate.commit import CommitError, commit_mandate
        from src.trading.accounts import choose_account
        from src.trading.service import runner_requires_account

        account_ref = payload.account_ref.strip()
        if payload.broker != payload.broker.strip().lower():
            raise HTTPException(status_code=400, detail="Use the canonical lowercase broker key.")
        sdk_binding = payload.broker in SDK_ACCOUNT_BROKERS
        scoped_mcp = not sdk_binding and runner_requires_account(payload.broker)
        if sdk_binding or scoped_mcp:
            # A live broker whose login reaches several accounts trades only the
            # one the user picked here, checked against the broker's own list.
            if not account_ref:
                raise HTTPException(
                    status_code=400,
                    detail=f"choose the {payload.broker} account this mandate may trade",
                )
            try:
                choices = await asyncio.to_thread(_host()._live_account_choices, payload.broker)
            except LiveRunnerUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"the {payload.broker} account list could not be read: {exc}",
                ) from exc
            try:
                chosen = choose_account(choices, account_ref, require_agentic=not sdk_binding)
                if sdk_binding and chosen.get("sdk_binding_available") is not True:
                    raise ValueError("Account is unavailable for SDK binding.")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        broker_ceilings = await asyncio.to_thread(_host()._fetch_broker_ceilings, payload.broker, account_ref)
        if scoped_mcp and broker_ceilings is None:
            raise HTTPException(
                status_code=503,
                detail="Cannot verify funding for the selected account. Check the account and USD balance, then retry.",
            )

        try:
            result = commit_mandate(
                proposal_id=payload.proposal_id,
                ordinal=payload.selected_ordinal,
                adjustments=payload.adjustments,
                consent_ack=payload.consent_ack,
                broker=payload.broker,
                account_ref=account_ref,
                session_id=payload.session_id,
                ceilings_ref=broker_ceilings,
                lifetime_days=payload.lifetime_days,
            )
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail="Cannot save consent or mandate. Check live storage and the active mandate, "
                       "then request a new proposal.",
            ) from exc
        except CommitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _host()._emit_live_event(payload.session_id, "mandate.committed", result)
        _host()._emit_live_event(
            payload.session_id,
            "live.action",
            {"kind": "mandate_committed", "broker": result["broker"], "mandate_id": result["mandate_id"]},
        )
        return result

    @app.get("/live/accounts", dependencies=[Depends(require_auth)])
    async def list_live_accounts_endpoint(broker: str = Query(..., min_length=1, max_length=64)):
        """List the accounts a live broker's login can reach, for binding a mandate."""
        from src.trading.service import runner_requires_account

        key = broker.strip().lower()
        if key not in SDK_ACCOUNT_BROKERS and not runner_requires_account(key):
            return {"status": "ok", "broker": key, "account_selection_required": False, "accounts": []}
        try:
            choices = await asyncio.get_running_loop().run_in_executor(
                None, lambda: _host()._live_account_choices(key)
            )
        except LiveRunnerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"the {key} account list could not be read: {exc}",
            ) from exc
        return {"status": "ok", "broker": key, "account_selection_required": True, "accounts": choices}

    @app.post("/live/halt", dependencies=[Depends(require_auth)])
    async def halt_live_endpoint(payload: LiveHaltRequest):
        """Trip the live kill switch (privileged surface action, Consent §4)."""
        from src.live.halt import trip_halt

        try:
            path = trip_halt(by="frontend", reason=payload.reason, broker=payload.broker)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        result = {"halted": True, "broker": payload.broker, "reason": payload.reason, "sentinel": str(path)}
        _host()._emit_live_event(payload.session_id, "live.halted", result)
        _host()._emit_live_event(
            payload.session_id,
            "live.action",
            {"kind": "halt_tripped", "broker": payload.broker, "reason": payload.reason},
        )
        return result

    @app.post("/live/resume", dependencies=[Depends(require_auth)])
    async def resume_live_endpoint(payload: LiveHaltRequest):
        """Clear the live kill switch (privileged surface action, Consent §4)."""
        from src.live.halt import clear_halt

        try:
            cleared = clear_halt(broker=payload.broker)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        result = {"halted": False, "broker": payload.broker, "cleared": cleared}
        _host()._emit_live_event(payload.session_id, "live.resumed", result)
        _host()._emit_live_event(
            payload.session_id,
            "live.action",
            {"kind": "halt_cleared", "broker": payload.broker, "cleared": cleared},
        )
        return result

    @app.get("/live/status", response_model=LiveStatusResponse, dependencies=[Depends(require_auth)])
    async def live_status_endpoint(broker: Optional[str] = Query(None, max_length=64)):
        """Return live-channel status: auth, active mandate, runner liveness, halt (C2).

        Includes both OAuth/mandate live brokers (robinhood, ibkr) and
        broker_sdk connectors (longbridge, etc.) discovered from the profile
        registry. Polling never starts an SDK account check.
        """
        from src.live.halt import halt_flag_set

        all_brokers = sorted(set(_known_live_brokers()) | set(_live_broker_sdk_connectors()))

        if broker is not None:
            target = broker.strip().lower()
            if not target:
                raise HTTPException(status_code=400, detail="broker must not be blank")
            if target not in all_brokers:
                raise HTTPException(status_code=404, detail=f"unknown broker: {target}")
            brokers = [target]
        else:
            brokers = all_brokers

        known = set(_known_live_brokers())
        h = _host()
        statuses: List[LiveBrokerStatus] = []
        for key in brokers:
            # Determine transport type and select the live broker_sdk profile from
            # the registry.  Do not derive a profile id from the connector name.
            transport: Optional[str] = None
            selected_profile = None
            try:
                from src.trading.profiles import list_profiles

                live_profiles = [
                    profile
                    for profile in list_profiles()
                    if profile.connector == key and profile.environment == "live"
                ]
                if live_profiles:
                    transport = live_profiles[0].transport
                declared_readonly_sdk_profiles = [
                    profile
                    for profile in live_profiles
                    if profile.transport == "broker_sdk"
                    and type(profile.id) is str
                    and type(profile.readonly) is bool
                    and profile.readonly is True
                ]
                suffixed_readonly_profiles = [
                    profile
                    for profile in declared_readonly_sdk_profiles
                    if profile.id.endswith("-readonly")
                ]
                # Registry readonly=True is mandatory even when an id ends in
                # ``-readonly``. Prefer one canonical suffixed profile; if none
                # exists, accept one unique declared-readonly profile. Any
                # ambiguity fails closed without making a connector request.
                if len(suffixed_readonly_profiles) == 1:
                    selected_profile = suffixed_readonly_profiles[0]
                elif not suffixed_readonly_profiles and len(declared_readonly_sdk_profiles) == 1:
                    selected_profile = declared_readonly_sdk_profiles[0]
            except Exception:  # noqa: BLE001 - status must never raise
                pass

            # Explicit response allowlist.  Unknown or mismatched verify reports
            # remain fail-closed and cannot supply permission metadata.
            sdk_metadata: Dict[str, Any] = {}
            if selected_profile is not None:
                try:
                    verify_report = h._check_connector_status(selected_profile.id)
                    if verify_report.get("profile_id") == selected_profile.id:
                        def _normalize_capabilities(value: Any) -> Optional[tuple[str, ...]]:
                            if not isinstance(value, (list, tuple)) or not value:
                                return None
                            if not all(
                                type(item) is str and bool(item.strip()) for item in value
                            ):
                                return None
                            return tuple(value)

                        # Permissions are trusted registry declarations, never
                        # reflected from a connector report. The exact profile-id
                        # match above binds the report to this registry profile.
                        registry_capabilities = _normalize_capabilities(
                            selected_profile.capabilities
                        )
                        registry_readonly = (
                            selected_profile.readonly
                            if type(selected_profile.readonly) is bool
                            else None
                        )
                        if registry_readonly is True and (
                            registry_capabilities is None
                            or any(
                                not (
                                    capability.endswith(".read")
                                    or capability == "instruments.search"
                                )
                                for capability in registry_capabilities
                            )
                        ):
                            registry_readonly = None

                        sdk_report = verify_report.get("sdk")
                        sdk_installed = verify_report.get("sdk_installed")
                        if not isinstance(sdk_installed, bool) and isinstance(sdk_report, dict):
                            sdk_installed = sdk_report.get("installed")

                        sdk_metadata = {
                            "profile_id": selected_profile.id,
                            "configured": verify_report.get("configured")
                            if isinstance(verify_report.get("configured"), bool)
                            else None,
                            "credential_source": _closed_vocabulary(
                                verify_report.get("credential_source"),
                                _CREDENTIAL_SOURCES,
                            ),
                            "sdk_installed": sdk_installed
                            if isinstance(sdk_installed, bool)
                            else None,
                            "environment_identity": next(
                                (
                                    normalized
                                    for value in (
                                        verify_report.get("environment_identity"),
                                        verify_report.get("paper_guard"),
                                    )
                                    if (
                                        normalized := _closed_vocabulary(
                                            value, _ENVIRONMENT_IDENTITIES
                                        )
                                    )
                                    is not None
                                ),
                                None,
                            ),
                            "capabilities": list(registry_capabilities)
                            if registry_capabilities is not None
                            else None,
                            "readonly": registry_readonly,
                            "last_checked_at": _canonical_utc_timestamp(
                                verify_report.get("last_checked_at")
                            ),
                            "error_code": _closed_vocabulary(
                                verify_report.get("error_code"), _ERROR_CODES
                            ),
                            "connection_state": _closed_vocabulary(
                                verify_report.get("connection_state"),
                                _CONNECTION_STATES,
                            ),
                        }
                except Exception:  # noqa: BLE001 - status must never raise
                    sdk_metadata = {}

            statuses.append(
                LiveBrokerStatus(
                    auth=BrokerAuthState(
                        broker=key,
                        oauth_token_present=_oauth_token_present(key),
                        is_live_broker=key in known,
                        transport=transport,
                        **sdk_metadata,
                    ),
                    mandate=h._active_mandate_state(key),
                    runner=_runner_liveness_state(key),
                    halted=halt_flag_set(broker=key),
                    decision_budget=_decision_budget_state(key),
                )
            )

        return LiveStatusResponse(global_halted=halt_flag_set(broker=None), brokers=statuses)

    @app.post("/live/authorize", dependencies=[Depends(require_auth)])
    async def live_authorize_endpoint(payload: LiveAuthorizeRequest):
        """Describe the OAuth bootstrap on-ramp for a live broker (C2 web on-ramp)."""
        broker = payload.broker.strip().lower()
        if not broker:
            raise HTTPException(status_code=400, detail="broker must not be blank")
        if broker not in set(_known_live_brokers()):
            raise HTTPException(status_code=400, detail=f"unknown live broker: {broker}")

        from src.trading.service import connector_profile_id_for_broker

        connector_profile = connector_profile_id_for_broker(broker)
        return {
            "broker": broker,
            "connector_profile": connector_profile,
            "oauth_token_present": _oauth_token_present(broker),
            "instruction": (
                f"Run `vibe-trading connector authorize {connector_profile}` "
                "from the device that will hold the broker session. This opens the "
                "broker's own OAuth consent flow; Vibe-Trading never holds funds and "
                "only relays intent once you authorize."
            ),
            "note": (
                "The live channel stays read-only until the OAuth token is present AND a "
                "mandate is committed AND order tools are explicitly enabled."
            ),
        }

    @app.post("/live/connectors/{profile_id}/verify", dependencies=[Depends(require_auth)])
    async def verify_connector_endpoint(
        profile_id: str,
        force: bool = Query(False, description="Bypass the bounded status cache"),
    ):
        """Read-only idempotent verify for a connector profile (transport-neutral).

        Never requires a mandate.  Never writes or mutates broker state.
        This explicit check may contact the broker using configured credentials
        and read account data. Only status metadata is returned.  The result is cached for at most
        15 seconds to avoid hammering the SDK; ``force=true`` bypasses the cache.
        """
        h = _host()

        # Validate the profile exists and is a live broker_sdk connector
        try:
            from src.trading.profiles import profile_by_id
            profile = profile_by_id(profile_id)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"unknown connector profile: {profile_id}")

        if profile.environment != "live":
            raise HTTPException(
                status_code=400,
                detail=f"connector profile '{profile_id}' is not a live profile",
            )

        if profile.transport != "broker_sdk":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"connector profile '{profile_id}' uses transport "
                    f"'{profile.transport}', not broker_sdk; verify is only "
                    "supported for direct-SDK profiles"
                ),
            )

        report = await asyncio.to_thread(h._check_connector_status, profile_id, force=force)
        return report

    def runner_settings_store(broker: str) -> DecisionBudget:
        from src.trading.service import broker_supports_live_runner

        key = broker.strip().lower()
        if not broker_supports_live_runner(key):
            raise HTTPException(status_code=400, detail=f"live runner is not supported for {key}")
        return DecisionBudget(key)

    @app.get("/live/runner/settings", dependencies=[Depends(require_auth)])
    async def get_runner_settings(broker: str = Query(..., min_length=1, max_length=64)):
        """Preview cadence, budgets and measured cost before starting a runner."""
        return runner_settings_store(broker).snapshot(datetime.now(timezone.utc))

    @app.put("/live/runner/settings", dependencies=[Depends(require_auth)])
    async def put_runner_settings(
        payload: DecisionSettings, broker: str = Query(..., min_length=1, max_length=64),
    ):
        """Save operator settings while stopped; spending history is retained."""
        store = runner_settings_store(broker)
        task = _host()._runner_tasks.get(broker.strip().lower())
        if task is not None and not task.done():
            raise HTTPException(status_code=409, detail="stop the runner before changing its settings")
        store.save_settings(payload)
        return store.snapshot(datetime.now(timezone.utc))

    @app.post("/live/runner/start", dependencies=[Depends(require_auth)])
    async def start_runner_endpoint(payload: LiveRunnerControlRequest):
        """Start the persistent live runner for a broker (SPEC §7.5)."""
        from src.live.halt import halt_flag_set
        from src.trading.service import broker_supports_live_runner

        broker = payload.broker.strip().lower()
        if not broker:
            raise HTTPException(status_code=400, detail="broker must not be blank")

        if not broker_supports_live_runner(broker):
            raise HTTPException(
                status_code=400,
                detail=f"live runner is not supported for {broker}",
            )

        h = _host()
        tasks = h._runner_tasks

        existing = tasks.get(broker)
        if existing is not None and not existing.done():
            return {"broker": broker, "started": False, "already_running": True}

        mandate = h._active_mandate_state(broker)
        if mandate is None:
            raise HTTPException(status_code=409, detail=f"no committed mandate for {broker}")
        if mandate.expired:
            raise HTTPException(status_code=409, detail=f"mandate for {broker} has expired; re-authorize first")
        if not mandate.limits.allowed_symbols:
            raise HTTPException(status_code=409, detail=f"No approved symbols for {broker}. Renew the mandate first.")
        if halt_flag_set(broker=broker) or halt_flag_set(broker=None):
            raise HTTPException(status_code=409, detail="kill switch is tripped; resume before starting the runner")

        try:
            runner = h._build_live_runner(broker)
        except LiveRunnerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"could not construct runner: {exc}") from exc

        task = asyncio.ensure_future(h._drive_runner(runner))
        tasks[broker] = task
        task.add_done_callback(
            lambda t, b=broker: tasks.pop(b, None) if tasks.get(b) is t else None
        )

        h._emit_live_event(
            payload.session_id,
            "live.action",
            {"kind": "runner_started", "broker": broker},
        )
        return {"broker": broker, "started": True, "already_running": False}

    @app.post("/live/runner/stop", dependencies=[Depends(require_auth)])
    async def stop_runner_endpoint(payload: LiveRunnerControlRequest):
        """Stop the persistent live runner for a broker (SPEC §7.5)."""
        from src.trading.service import broker_supports_live_runner

        broker = payload.broker.strip().lower()
        if not broker:
            raise HTTPException(status_code=400, detail="broker must not be blank")

        if not broker_supports_live_runner(broker):
            raise HTTPException(
                status_code=400,
                detail=f"live runner is not supported for {broker}",
            )

        h = _host()
        tasks = h._runner_tasks
        task = tasks.get(broker)
        if task is None or task.done():
            return {"broker": broker, "stopped": False, "was_running": False}

        await _cancel_runner_task(task)
        if tasks.get(broker) is task:
            tasks.pop(broker, None)
        h._emit_live_event(
            payload.session_id,
            "live.action",
            {"kind": "runner_stopped", "broker": broker},
        )
        return {"broker": broker, "stopped": True, "was_running": True}
