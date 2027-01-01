#!/usr/bin/env python3
"""Vibe-Trading API Server - RESTful API for finance research and backtesting.

Thin assembler: creates the FastAPI app, mounts middleware, registers route
modules, and re-exports symbols for test compatibility.  All shared
infrastructure lives in ``src.api.{security,models,helpers,state}``.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request, status  # noqa: F401
from fastapi.responses import FileResponse  # noqa: F401
from fastapi.middleware.cors import CORSMiddleware

from src._version import __version__ as APP_VERSION
from src.config.accessor import get_env_value

# UTF-8 on Windows
import sys as _sys
for _s in ("stdout", "stderr"):
    _r = getattr(getattr(_sys, _s, None), "reconfigure", None)
    if callable(_r):
        _r(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# Extracted infrastructure — re-exported for route-module and test access
# ---------------------------------------------------------------------------

from src.api.security import (  # noqa: F401, E402
    _get_cors_origins,
    _DEFAULT_CORS_ORIGINS,
    _apply_security_headers,
    _consume_sse_ticket,
    _default_gateway_ips,
    _host_without_port,
    _is_local_client,
    _is_loopback_bind_host,
    _mint_sse_ticket,
    _parse_cors_origins,
    _parse_extra_cors_origins,
    _redact_query_secrets,
    _reject_untrusted_loopback_host,
    _require_shutdown_authorization,
    _security,
    _shell_tools_enabled_for_request,
    _validate_api_auth,
    install_access_log_redaction_filter,
    require_auth,
    require_event_stream_auth,
    require_local_or_auth,
    require_settings_write_auth,
)

from src.api._compat import _resolve_export  # noqa: E402


def __getattr__(name: str):
    value = _resolve_export(name)
    globals()[name] = value
    return value


from src.api.helpers import (  # noqa: F401, E402
    AGENT_DIR,
    ENV_EXAMPLE_PATH,
    ENV_PATH,
    LEGACY_ENV_PATH,
    RUNS_DIR,
    SESSIONS_DIR,
    UPLOADS_DIR,
    _coerce_float,
    _coerce_int,
    _ensure_agent_env_file,
    _format_env_value,
    _is_configured_secret,
    _is_spa_html_route,
    _project_relative_path,
    _read_env_values,
    _SAFE_PATH_PARAM_RE,
    _spa_html_deep_link_fallback,
    _strip_env_value,
    _validate_path_param,
    _write_env_values,
)

from src.api.state import (  # noqa: F401, E402
    _channel_bus,
    _channel_manager,
    _channel_runtime,
    _get_channel_runtime,
    _get_session_service,
    _session_service,
)

logger = logging.getLogger(__name__)

from src.api.channels_routes import (  # noqa: F401, E402
    _start_channel_runtime,
    _stop_channel_runtime,
)
from src.api.scheduled_routes import (  # noqa: F401, E402
    _start_scheduled_research_executor,
    _stop_scheduled_research_executor,
    _stop_scheduled_research_on_shutdown,
)


def _no_desktop_presets() -> bool:
    """Skip only absent sources and empty migration output from older builds."""
    from src.config.paths import get_runtime_root
    from src.desk.presets import USER_PRESETS_DIR

    root = get_runtime_root()
    desk = root / "desk"
    try:
        for path in (USER_PRESETS_DIR, root / "swarm" / "presets"):
            if path.parent.is_symlink():
                return False
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            return False
        if root.is_symlink() or desk.is_symlink():
            return False
        # A previous launch wrote an empty report even without any presets.
        # Any other entry (especially receipts with removed sources) needs a scan.
        try:
            return all(
                item.name in {".migration.lock", "migration_report.md"}
                and not item.is_symlink() and item.is_file()
                for item in desk.iterdir()
            )
        except FileNotFoundError:
            return True
    except OSError:
        return False  # Let the migration report inaccessible paths as usual.


def _migrate_startup_presets() -> None:
    """Avoid loading the Desk compiler on an empty desktop installation."""
    if get_env_value("VIBE_TRADING_DESKTOP") == "1" and _no_desktop_presets():
        return
    from src.desk.entry import migrate_presets_best_effort

    migrate_presets_best_effort()


async def _run_startup_preflight() -> None:
    """Run preflight checks on server startup."""
    from src.preflight import run_preflight

    from src.config import migrate as _migrate

    try:
        _migrate.migrate_legacy_state()  # one-time pre-#904 state move; must never block startup
    except Exception:  # pragma: no cover — best-effort
        logging.getLogger(__name__).warning("Legacy state migration failed", exc_info=True)
    await asyncio.to_thread(_migrate_startup_presets)
    if _desktop:
        run_preflight(plain=True)
    else:
        run_preflight(None)
    # Sole scheduler start point (single-writer invariant, scheduler-unification
    # T12): this lifespan call is the only production site that starts the
    # scheduled-research kernel, exactly once per process, and it seeds the
    # protected system jobs into the store before the first tick can run
    # (order + flag-off early-return documented on the callee).
    from src.scheduling import automation

    automation.start()
    _start_scheduled_research_executor()
    from src.config.accessor import get_env_config

    if get_env_config().agent_tuning.vibe_trading_channels_auto_start:
        await _start_channel_runtime()
    from src.api.scheduled_routes import _read_scheduled_briefing
    from src.notifications import service as notifications

    notifications.start(lambda name: _channel_manager.get_channel(name) if _channel_manager else None,
                        _read_scheduled_briefing)


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Run API startup and guaranteed reverse-order shutdown."""
    try:
        await _run_startup_preflight()
        yield
    finally:
        from src.scheduling import automation

        from src.notifications import service as notifications

        try:
            await notifications.stop()
        finally:
            try:
                await _stop_scheduled_research_on_shutdown()
            finally:
                await automation.stop()
        # Reap background work this host owns before its runtime disappears.
        # Read the existing service rather than _get_session_service(): a
        # shutdown must not create the very object it is trying to release.
        import src.api.state as _api_state

        service = getattr(_api_state, "_session_service", None)
        if service is not None:
            pending = await asyncio.to_thread(service.shutdown, timeout=5.0)
            if pending:
                logger.warning("Background cleanup incomplete at shutdown: %s", pending)


from src.api.route_groups import (  # noqa: E402
    _register_auxiliary_routes,
    _register_goal_routes,
    _register_history_routes,
    _register_market_routes,
    _register_settings_routes,
    _register_workspace_routes,
)


def _register_analysis_routes(app: FastAPI) -> None:
    """Attach routes that pull in numerical libraries and exchange calendars."""
    # These endpoints already pass through the same deferred dispatcher.
    # Keep construction off the event loop alongside the analysis routes.
    if _desktop:
        _register_auxiliary_routes(app)
    # Custom endpoint testing imports the HTTP stack and its native decoders.
    from src.api.custom_provider_routes import register_custom_provider_routes
    register_custom_provider_routes(app, require_local_or_auth, require_settings_write_auth)

    from src.api.research_lab_routes import register_research_lab_routes
    register_research_lab_routes(app, require_auth, require_settings_write_auth)

    from src.api.paper_trade_routes import register_paper_trade_routes
    register_paper_trade_routes(app)

    # --- Alpha Zoo ---
    from src.api.alpha_routes import register_alpha_routes
    register_alpha_routes(app, require_write_auth=require_settings_write_auth)

    # --- Options analysis ---
    from src.api.options_routes import register_options_routes
    register_options_routes(app, include_gateway=False)

    from src.api.shannon_routes import register_shannon_routes
    register_shannon_routes(app, require_auth)


app = FastAPI(
    title="Vibe-Trading API",
    description="Vibe-Trading API: natural-language finance research, backtesting, and swarm workflows",
    version=APP_VERSION,
    docs_url=None,  # docs/redoc/openapi re-registered behind require_auth
    redoc_url=None,  # in register_system_routes -- see the rationale there
    openapi_url=None,
    lifespan=_lifespan,
)

# Keep the normal security and CORS stack outside delayed route construction.
_desktop = get_env_value("VIBE_TRADING_DESKTOP") == "1"
if _desktop:
    from src.api.desktop_routes import DeferredRoutes
    from src.api.session_http import prepare_desktop_chat

    # Internal hint only. The message route always prepares the runtime too.
    app.add_api_route("/_desktop/prepare-chat", prepare_desktop_chat, methods=["POST"],
                      dependencies=[Depends(require_auth)], include_in_schema=False)

    @app.get("/_desktop/ready", dependencies=[Depends(require_auth)], include_in_schema=False, status_code=204)
    async def _desktop_ready():
        # Like /live, this can run only after lifespan startup. Unlike /live,
        # a successful request also verifies the desktop bearer credential.
        return None

    app.add_middleware(DeferredRoutes, host=app, register=_register_analysis_routes,
                       settings=_register_settings_routes, history=_register_history_routes, goals=_register_goal_routes,
                       workspace=_register_workspace_routes, market=_register_market_routes)
else:
    _register_analysis_routes(app)
    _register_market_routes(app)
    _register_workspace_routes(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.middleware("http")(_reject_untrusted_loopback_host)
app.middleware("http")(_spa_html_deep_link_fallback)
app.middleware("http")(_apply_security_headers)


# Route registration + re-exports

# --- Sessions ---
from src.api.sessions_routes import register_sessions_routes  # noqa: E402
register_sessions_routes(app, include_goals=not _desktop)

# --- System ---
from src.api.system_routes import register_system_routes  # noqa: E402
register_system_routes(app)

from src.api.system_routes import _terminate_current_process  # noqa: F401, E402

if not _desktop:
    _register_settings_routes(app)

# --- Swarm ---
from src.api.desk_run_routes import register_desk_run_routes  # noqa: E402
register_desk_run_routes(app)


# --- Live trading ---
from src.api.live_routes import register_live_routes  # noqa: E402
register_live_routes(app)

from src.api.live_routes import (  # noqa: F401, E402
    CommitMandateRequest,
    MandateLimits,
    ActiveMandateState,
    LiveBrokerStatus,
    LiveRunnerUnavailable,
    _runner_tasks,
    _runner_factory,
    _emit_live_event,
    _fetch_broker_ceilings,
    _live_account_choices,
    _mandate_account_ref,
    _active_mandate_state,
    _runner_liveness_state,
    _live_broker_adapter,
    _build_live_runner,
    _drive_runner,
    _stop_live_runners,
    _connector_verify_cache,
    _check_connector_status,
)

# The data gateway owns startup recovery and shutdown, including on desktop.
from src.data_gateway.api import register_gateway_routes  # noqa: E402
register_gateway_routes(app, require_auth, include_history=not _desktop)

# --- Auth helpers (SSE tickets) ---
from src.api.auth_routes import register_auth_routes  # noqa: E402
register_auth_routes(app)

# --- OpenBB Workspace agent bridge (GET /agents.json, POST /v1/query) ---
# No-op unless the optional `openbb` extra is installed; self-reports either way.
from src.openbb_bridge import try_register_openbb_routes  # noqa: E402  # OPENBB-WORKSPACE-INTEGRATION
try_register_openbb_routes(app)

if not _desktop:
    _register_auxiliary_routes(app)

# --- Scheduled research ---
from src.api.scheduled_routes import (  # noqa: E402, F401
    CreateScheduledRunRequest,
    ScheduledRunResponse,
    _dispatch_scheduled_research_job,
    _get_scheduled_research_executor,
    _scheduled_research_scheduler_enabled,
)


# ============================================================================
# Main Entry Point
# ============================================================================

def serve_main(argv: list[str] | None = None) -> int:
    """Start the API server, preserving the module's public CLI entry point."""
    from src.api.server_cli import serve

    return serve(app, argv, repo_root=Path(__file__).resolve().parent.parent)


if __name__ == "__main__":
    raise SystemExit(serve_main())
