"""System and utility HTTP routes.

Mounted by ``agent/api_server.py`` via ``register_system_routes(app, ...)``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, Optional, Tuple

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Security,
    status,
)
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from src.api._compat import _api_host
from src.api.security import _configured_api_key

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pydantic models (defined locally -- NO shared modules, per maintainer rule)
# ---------------------------------------------------------------------------

class HealthResponse(BaseModel):
    """Health check payload."""
    status: str = Field(..., description="Service status")
    service: str = Field(..., description="Service name")
    timestamp: str = Field(..., description="Server timestamp")


# ---------------------------------------------------------------------------
# Process termination
# ---------------------------------------------------------------------------


def _terminate_current_process() -> None:
    """Stop the current API process after the response has been sent."""
    time.sleep(0.25)
    os.kill(os.getpid(), signal.SIGTERM)


# ---------------------------------------------------------------------------
# In-process per-client rate limiter
# ---------------------------------------------------------------------------


class _SlidingWindowRateLimiter:
    """Thread-safe fixed-capacity sliding-window limiter keyed by client.

    Deliberately in-process and dependency-free: the API has no shared cache
    or Redis, and a single endpoint doing bounded computation does not warrant
    a third-party limiter. A monotonic clock is used so wall-clock jumps never
    widen or collapse the window.
    """

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self._max = max_requests
        self._window = window_seconds
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()
        self._last_sweep: float = 0.0

    def _sweep_expired_locked(self, cutoff: float) -> None:
        """Drop buckets whose entries have all expired. Caller holds the lock."""
        stale_keys = [
            k for k, b in self._hits.items()
            if not b or b[0] < cutoff
        ]
        for k in stale_keys:
            # Pop expired entries; if the bucket is empty, remove it.
            b = self._hits[k]
            while b and b[0] < cutoff:
                b.popleft()
            if not b:
                del self._hits[k]

    def allow(self, key: str) -> bool:
        """Record a hit for ``key`` and report whether it stays within budget."""
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            if self._max <= 0:
                return False
            # Periodic sweep: clean up expired buckets so keys that were
            # accessed once and never again do not accumulate without bound.
            # Throttled to once per window to avoid sweeping on every call.
            if now - self._last_sweep >= self._window:
                self._sweep_expired_locked(cutoff)
                self._last_sweep = now

            bucket = self._hits.get(key)
            if bucket is not None:
                while bucket and bucket[0] < cutoff:
                    bucket.popleft()
                if len(bucket) >= self._max:
                    return False
                if not bucket:
                    del self._hits[key]
                    bucket = None
            if bucket is None:
                bucket = deque()
                self._hits[key] = bucket
            bucket.append(now)
            return True

    def reset(self) -> None:
        """Clear all recorded hits (test/maintenance helper)."""
        with self._lock:
            self._hits.clear()


# 30 requests / minute / client IP: /correlation/analysis runs real cross-asset math on
# each hit, so a moderate ceiling is enough to blunt abuse without hurting UX.
_correlation_rate_limiter = _SlidingWindowRateLimiter(max_requests=30, window_seconds=60.0)


def _client_key(request: Request) -> str:
    """Return a stable per-client bucket key (client IP, or a fixed fallback)."""
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------
# Readiness check (OAuth may refresh, no model inference)
# ---------------------------------------------------------------------------


def _provider_readiness() -> Tuple[bool, str]:
    """Check the same effective model and credentials as the setup checklist.

    Returns:
        A readiness flag and a non-sensitive explanation. No model request is sent.
    """
    try:
        from src.providers.openai_codex import get_openai_codex_login_status
        from src.setup_status import _model

        state, reason = _model(oauth_check=get_openai_codex_login_status)
    except Exception:
        return False, "provider configuration unavailable"
    if state == "configured":
        return True, "ready"
    return False, {
        "credentials_required": "LLM provider credential not configured",
        "model_required": "LLM provider or model not configured",
        "login_not_checked": "provider login not available",
    }.get(reason, "provider configuration unavailable")


def _selection_problem(provider: str, model: str, override: bool) -> str | None:
    """Use the same checks as a session turn or the inherited setup checklist."""
    from src.providers.openai_codex import get_openai_codex_login_status
    from src.providers.selection import validate_model_selection
    from src.setup_status import _model

    try:
        if override:
            if not provider:
                return "missing_provider"
            if not model:
                return "missing_model"
            validate_model_selection({"provider": provider, "model": model})
            return None
        state, reason = _model(oauth_check=get_openai_codex_login_status)
        if state == "configured":
            return None
        return {
            "credentials_required": "missing_key",
            "model_required": "missing_model",
            "login_not_checked": "missing_login",
        }.get(reason, "unavailable")
    except (RuntimeError, ValueError, KeyError, OSError):
        return "unavailable"


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def register_system_routes(
    app: FastAPI,
    app_version: str | None = None,
) -> None:
    """Mount the system routes onto ``app``.

    Resolves ``_security``, ``_require_shutdown_authorization``, and
    ``APP_VERSION`` from the host ``api_server`` module via ``sys.modules``
    when not passed explicitly.
    """
    # Resolve host dependencies via sys.modules fallback
    host = _api_host()

    if host is None:
        raise RuntimeError(
            "register_system_routes: api_server module not in sys.modules; "
            "ensure api_server is imported before calling this function"
        )

    _security = host._security
    _require_shutdown_authorization = host._require_shutdown_authorization
    require_auth = host.require_auth
    _app_version = app_version if app_version is not None else host.APP_VERSION

    def _get_terminate_process():
        """Late-access _terminate_current_process for test monkeypatch compat."""
        h = _api_host()
        if h is not None:
            fn = getattr(h, "_terminate_current_process", None)
            if fn is not None:
                return fn
        return _terminate_current_process

    # --- Routes ---

    @app.get("/api/system/update", dependencies=[Depends(host.require_local_or_auth)])
    async def check_software_update():
        from src.update import check_update

        try:
            return await asyncio.to_thread(check_update, _app_version)
        except Exception:
            raise HTTPException(503, "Could not check for updates. Try again later.") from None

    def _health_payload() -> HealthResponse:
        return HealthResponse(
            status="healthy",
            service="Vibe-Trading API",
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

    @app.get("/live", response_model=HealthResponse)
    async def liveness_probe():
        """Liveness: the process is up and can serve HTTP.

        Intentionally unconditional — a liveness probe only answers "should the
        container be restarted?", and the answer is no as long as this handler
        runs at all. Deeper checks belong on ``/ready``.
        """
        return _health_payload()

    @app.get("/api/system/llm-readiness", dependencies=[Depends(require_auth)])
    def llm_readiness(provider: Optional[str] = None, model: Optional[str] = None):
        """Check model configuration without contacting the selected model.

        Args:
            provider: Optional conversation provider override.
            model: Optional conversation model override.

        Returns:
            Effective model, configuration source and safe readiness reason.
        """
        from src.api.settings_routes import _settings_store
        from src.config.accessor import get_env_config
        from src.product.failure_notice import describe_failure
        from src.providers.settings import CONFIG_LOCK, get_llm_credentials

        with CONFIG_LOCK:
            session_selection = provider is not None or model is not None
            cfg = get_env_config().llm
            provider = (provider if provider is not None else cfg.langchain_provider).strip()
            model = (model if model is not None else cfg.langchain_model_name).strip()
            reason = _selection_problem(provider, model, session_selection)
            ready = reason is None
            source = "session"
            if not session_selection and cfg.model_fields_set.isdisjoint({"langchain_provider", "langchain_model_name"}):
                source = "server_default"
            elif not session_selection:
                store = _settings_store()
                # Settings GET can fall back to the example file. It is editable
                # form data, but has never supplied the running server's model.
                try:
                    saved = store.read() if store.path.exists() or store.legacy.exists() else {}
                except (OSError, UnicodeError):
                    # An unreadable settings file must not prevent a turn whose
                    # provider and credentials are already in the environment.
                    saved = {}
                matches_saved = bool(saved) and (
                    provider.lower() == saved.get("LANGCHAIN_PROVIDER", "openai").strip().lower()
                    and model == saved.get("LANGCHAIN_MODEL_NAME", "").strip()
                )
                source = "saved_settings" if matches_saved else "process_environment"
            if ready and provider == "custom":
                model = get_llm_credentials(provider, model)["model"]
        return {
            "ready": ready, "provider": provider, "model": model, "source": source,
            "reason": reason,
            "failure": None if ready else describe_failure("LLM provider not configured").to_dict(),
        }

    @app.get("/ready")
    async def readiness_probe():
        """Readiness: the configured LLM provider looks usable.

        Returns 200 when ready and 503 (with a non-sensitive reason) when the
        provider/model/credential is not configured, so orchestrators can hold
        traffic until the agent can actually serve requests.
        """
        # Token renewal and its cross-process lock must not block /live.
        ready, reason = await asyncio.to_thread(_provider_readiness)
        if not ready:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=reason)
        return {
            "status": "ready",
            "service": "Vibe-Trading API",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/correlation/analysis", dependencies=[Depends(require_auth)])
    async def correlation_analysis(
        request: Request,
        codes: str = Query(..., max_length=500),
        days: int = Query(90, ge=7, le=365),
        method: str = Query("pearson"),
        include_regime: bool = Query(False),
        corr_window: int = Query(60, description="Rolling correlation window in bars", ge=5, le=250),
        edge_threshold: float = Query(0.5, description="|corr| level at which a pair counts as an edge", gt=0.0, lt=1.0),
        smooth_window: int = Query(5, description="Trailing smoothing window in bars", ge=1, le=60),
        enter_threshold: float = Query(0.65, description="Smoothed density that opens a FUSED regime", gt=0.0, lt=1.0),
        exit_threshold: float = Query(0.45, description="Smoothed density that closes a FUSED regime (must be below enter_threshold)", gt=0.0, lt=1.0),
    ):
        """Return matrix and optional regime from one price snapshot."""
        from backtest.correlation import compute_correlation_analysis

        if not _correlation_rate_limiter.allow(_client_key(request)):
            raise HTTPException(status_code=429, detail="Rate limit exceeded, try again later")
        code_list = [c.strip() for c in codes.split(",") if c.strip()]
        if not 2 <= len(code_list) <= 20:
            raise HTTPException(status_code=400, detail="Use 2 to 20 distinct assets")
        if method not in ("pearson", "spearman"):
            raise HTTPException(status_code=400, detail="method must be pearson or spearman")
        try:
            if exit_threshold >= enter_threshold:
                raise ValueError("exit_threshold must be below enter_threshold")
            return await asyncio.to_thread(
                compute_correlation_analysis, codes=code_list, days=days, method=method,
                include_regime=include_regime, corr_window=corr_window, edge_threshold=edge_threshold,
                smooth_window=smooth_window, enter_threshold=enter_threshold, exit_threshold=exit_threshold,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception:
            logger.exception("correlation analysis failed")
            raise HTTPException(status_code=502, detail="Data request failed. Check data-source connectivity and retry.")

    @app.get("/system/exit-status", dependencies=[Depends(require_auth)])
    async def exit_status():
        """Report whether stopping this process may interrupt local work.

        Returns:
            Activity flags only. Never instantiate an idle session runtime.
        """
        from src.api import state
        from src.scheduling import automation
        from src.session.pending_inputs import PENDING_INPUTS_FILENAME
        from src.run_store import runtime as runs
        from src.scheduled_research import store as scheduled

        service = state._session_service
        live = any(not task.done() for task in host._runner_tasks.values())
        with runs._ACTIVE_RUNS_LOCK:
            busy = bool(runs._ACTIVE_RUNS)
        busy |= any(not task.done() for task in state._research_tasks)
        busy |= bool(automation._local and automation._local.active)
        if service is not None:
            with service._inflight_lock:
                busy |= bool(service._inflight)
            busy |= bool(service._active_loops or service._wake_timers)
            busy |= any(not task.done() for task in list(service._active_tasks.values()))
            busy |= any(handle.active_tools() for handle in list(service._background_handles.values()))

        def pending():
            if service and any(service.store.base_dir.glob(f"*/{PENDING_INPUTS_FILENAME}")):
                return True
            if host._scheduled_research_scheduler_enabled():
                store = scheduled.default_store()
                return any(job.status.value in {"pending", "running"} for job in store.load().values())
            return False

        return {"live": live, "busy": busy or await asyncio.to_thread(pending)}

    @app.post("/system/shutdown")
    async def shutdown_local_api(
        background_tasks: BackgroundTasks,
        request: Request,
        cred: Optional[HTTPAuthorizationCredentials] = Security(_security),
    ):
        """Shut down the local API server after explicit local authorization."""
        _require_shutdown_authorization(request=request, cred=cred)
        client_host = request.client.host if request.client else ""
        if client_host not in {"127.0.0.1", "::1", "localhost"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Local access only")

        background_tasks.add_task(_get_terminate_process())
        return {
            "status": "shutting-down",
            "service": "Vibe-Trading API",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/skills", dependencies=[Depends(require_auth)])
    async def list_skills():
        """List registered skills (name and description).

        Authenticated: the skill inventory describes the agent's installed
        capabilities and is not appropriate pre-auth reconnaissance material.
        """
        from src.product.resources.skills import SkillsLoader

        loader = SkillsLoader()
        return [
            {
                "name": s.name,
                "description": s.description,
            }
            for s in loader.skills
        ]

    @app.get("/api")
    async def api_info():
        """Service metadata."""
        return {
            "service": "Vibe-Trading API",
            "version": _app_version,
            "docs": "/docs",
            "health": "/live",
        }

    # --- API documentation ---
    #
    # ``api_server`` constructs the app with ``docs_url``/``redoc_url``/
    # ``openapi_url`` set to ``None`` and delegates here so the schema and its
    # schema sits behind ``require_auth``. It enumerates every route -- including
    # the live-trading and mandate control plane -- so an unauthorized peer must
    # not be able to read it.
    #
    # A browser navigation cannot attach a Bearer header before Swagger's
    # ``Authorize`` control loads, and its initial schema fetch is unauthenticated
    # too. Interactive docs therefore remain available only in keyless loopback
    # dev mode. Keyed deployments return 404 for both viewers and expose the
    # schema only to programmatic callers that send the Bearer header.

    _openapi_url = "/openapi.json"

    @app.get(_openapi_url, include_in_schema=False, dependencies=[Depends(require_auth)])
    async def openapi_schema():
        """Serve the OpenAPI schema to authorized callers only."""
        return JSONResponse(app.openapi())

    # Favicons point at the SPA's self-hosted asset rather than FastAPI's
    # default remote one, so the docs CSP exception does not have to widen
    # ``img-src`` to a third-party host.
    _docs_favicon = "/favicon.svg"

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui(
        request: Request,
        cred: Optional[HTTPAuthorizationCredentials] = Security(_security),
    ):
        """Serve Swagger UI only in keyless loopback development mode."""
        if _configured_api_key():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
        await require_auth(request, cred)
        return get_swagger_ui_html(
            openapi_url=_openapi_url,
            title=f"{app.title} - Swagger UI",
            swagger_favicon_url=_docs_favicon,
        )

    @app.get("/redoc", include_in_schema=False)
    async def redoc_ui(
        request: Request,
        cred: Optional[HTTPAuthorizationCredentials] = Security(_security),
    ):
        """Serve ReDoc only in keyless loopback development mode."""
        if _configured_api_key():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
        await require_auth(request, cred)
        # ``with_google_fonts=False`` drops ReDoc's fonts.googleapis.com
        # stylesheet, so the docs CSP exception stays limited to the bundle
        # host instead of also allowing a font CDN. ReDoc falls back to system
        # fonts and is otherwise unchanged.
        return get_redoc_html(
            openapi_url=_openapi_url,
            title=f"{app.title} - ReDoc",
            redoc_favicon_url=_docs_favicon,
            with_google_fonts=False,
        )
