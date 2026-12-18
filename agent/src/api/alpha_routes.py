"""Alpha Zoo HTTP routes for the Web UI.

Mounted by ``agent/api_server.py`` via ``register_alpha_routes(app, ...)``. Pulled
into its own module because ``api_server.py`` is already ~1800 lines.

Routes (auth via the caller-supplied ``require_auth`` /
``require_event_stream_auth`` dependencies):

- ``GET  /alpha/list``                — list alphas with optional filters
- ``GET  /alpha/{alpha_id}``          — single alpha meta + source
- ``GET  /alpha/readiness``          — configured universe eligibility
- ``POST /alpha/strategy``           — build and run a daily factor portfolio
- ``POST /alpha/bench``               — kick off a background bench (returns job_id)
- ``GET  /alpha/bench/{job_id}``      — recover a job snapshot
- ``GET  /alpha/bench/{job_id}/stream`` — SSE: progress / result / done / error
- ``POST /alpha/compare``             — kick off a head-to-head of >= 2 alphas (job_id)
- ``GET  /alpha/compare/{job_id}``    — recover a job snapshot
- ``GET  /alpha/compare/{job_id}/stream`` — SSE: progress / result / done / error

Job state lives in the module-level ``ALPHA_BENCH_JOBS`` dict, guarded by
``_JOBS_LOCK``. No persistence — process restart wipes job state, which is
reported explicitly by snapshot reads. Identical submissions carrying the same
request ID recover the existing job instead of starting another worker.

Concurrency: at most ``MAX_CONCURRENT_BENCHES`` bench workers run at the same
time across the process. POST returns 429 when the cap is reached. Workers run
in a thread (``asyncio.to_thread``) and we hold task references in a module
set so the loop's garbage collector cannot cancel them mid-run.

Error surface: typed errors (``ValueError`` on bad period, ``KeyError`` on
unknown alpha_id) bubble out with their original message. Anything else is
logged with full traceback and reported to clients as ``"internal error; see
server logs"`` to avoid leaking stack frames / paths.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from src.api._compat import _api_host
from src.factors.cost_replay import CostScenario
from src.factors.strategy_run import AlphaStrategyRequest, run_strategy

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Job store (in-memory, process-local)
# ---------------------------------------------------------------------------

ALPHA_BENCH_JOBS: dict[str, dict[str, Any]] = {}
ALPHA_COMPARE_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()

# Live background bench tasks. Holding strong refs prevents the asyncio GC from
# cancelling fire-and-forget tasks; ``add`` on create, ``discard`` on done.
_RUNNING_TASKS: set[asyncio.Task[Any]] = set()

_JOB_TTL_SECONDS = 60 * 60  # prune jobs older than 1 hour on each new POST
_POLL_INTERVAL_SECONDS = 0.5
_SSE_HEARTBEAT_SECONDS = 15.0

# Cap on simultaneous bench workers. A bench is pandas-heavy (5-10 min wall) so
# unbounded concurrency would DoS the server with two or three clicks. The
# semaphore is created lazily on the first request so we bind to the running
# event loop, not the import-time one.
MAX_CONCURRENT_BENCHES = 2
_BENCH_SEMAPHORE: asyncio.Semaphore | None = None
_BENCH_SEMAPHORE_LOCK = threading.Lock()

# Compare is lighter than a full zoo bench (a handful of named alphas) but still
# loads the universe panel, so it gets its own modest concurrency cap.
MAX_CONCURRENT_COMPARES = 2
_COMPARE_SEMAPHORE: asyncio.Semaphore | None = None
_COMPARE_SEMAPHORE_LOCK = threading.Lock()


def _get_bench_semaphore() -> asyncio.Semaphore:
    """Return the process-wide bench semaphore, building it on first call."""
    global _BENCH_SEMAPHORE
    with _BENCH_SEMAPHORE_LOCK:
        if _BENCH_SEMAPHORE is None:
            _BENCH_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_BENCHES)
        return _BENCH_SEMAPHORE


def _get_compare_semaphore() -> asyncio.Semaphore:
    """Return the process-wide compare semaphore, building it on first call."""
    global _COMPARE_SEMAPHORE
    with _COMPARE_SEMAPHORE_LOCK:
        if _COMPARE_SEMAPHORE is None:
            _COMPARE_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_COMPARES)
        return _COMPARE_SEMAPHORE


# Tighter alpha_id pattern: ``<zoo>_<short>``. Zoo prefix is short (a-z + a-z0-9),
# short id is 1-64 of [a-z0-9_]. Caps avoid pathological lookups.
_ALPHA_ID_RE = re.compile(r"^[a-z][a-z0-9]+_[a-z0-9_]{1,64}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Filter enums — keep in sync with src.factors.registry.Theme / Universe.
_VALID_ZOOS = {"alpha101", "gtja191", "qlib158", "academic", "fundamental"}
_VALID_THEMES = {
    "momentum", "reversal", "volume", "volatility", "quality", "value",
    "liquidity", "microstructure", "sentiment", "growth", "leverage",
}
_VALID_UNIVERSES = {
    "equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr",
    "crypto", "futures",
}
# Ranking metrics for /alpha/compare — keep in sync with
# ``src.factors.compare_runner.SORT_KEYS`` (kept local to avoid a heavy import).
_VALID_SORTS = {"ir", "ic_mean", "ic_positive_ratio", "ic_count"}

# Bench universes come from ``src.factors.universes``. It is imported inside
# these helpers, not at module level: the package pulls in ``src.factors.base``
# and pandas, which a bare import of this module should not pay for.


def _known_bench_universe(value: str) -> str:
    """Return ``value`` when it names a registered bench universe.

    Args:
        value: The requested universe key.

    Returns:
        The same key.

    Raises:
        ValueError: The key is not registered.
    """
    from src.factors.universes.registry import BENCH_UNIVERSES

    if value not in BENCH_UNIVERSES:
        raise ValueError(
            f"unknown universe {value!r}; expected one of {sorted(BENCH_UNIVERSES)}"
        )
    return value


def _reject_single_asset(universe: str) -> None:
    """Refuse a single-asset universe with HTTP 400 before a job is queued.

    Args:
        universe: A key already validated by the request model.

    Raises:
        HTTPException: 400 when the universe has no cross-section.
    """
    from src.factors.universes.registry import BENCH_UNIVERSES

    spec = BENCH_UNIVERSES[universe]
    if spec.single_asset:
        raise HTTPException(
            status_code=400,
            detail=f"{spec.label} is single-asset; cross-sectional IC needs at least two instruments. Choose a stock universe.",
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_error(exc: BaseException) -> str:
    """Sanitised user-facing error string for unexpected exceptions.

    Always returns a fixed phrase — never echoes the exception message or
    type, both of which can include filesystem paths, credentials, or stack
    frame snippets. Callers should ``logger.exception`` BEFORE invoking this.
    """
    return "internal error; see server logs"


def _prune_old_jobs() -> None:
    """Drop completed/errored bench + compare jobs older than ``_JOB_TTL_SECONDS``."""
    cutoff = time.time() - _JOB_TTL_SECONDS
    with _JOBS_LOCK:
        for store in (ALPHA_BENCH_JOBS, ALPHA_COMPARE_JOBS):
            stale = [
                jid for jid, job in store.items()
                if job.get("status") in ("done", "error")
                and job.get("_finished_at", 0) < cutoff
            ]
            for jid in stale:
                store.pop(jid, None)


# ---------------------------------------------------------------------------
# Request/response schemas
# ---------------------------------------------------------------------------


class BenchRequest(BaseModel):
    """POST /alpha/bench body."""

    zoo: str = Field(..., min_length=1, max_length=64)
    request_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    universe: str = Field(
        ..., min_length=1, max_length=64,
        description="Bench universe key; GET /alpha/readiness lists them and whether each can run.",
    )
    period: str = Field(..., min_length=4, max_length=32)
    top: int = Field(20, ge=1, le=500)
    costs: CostScenario | None = None
    alpha_id: str | None = Field(None, pattern=r"^[a-z][a-z0-9]+_[a-z0-9_]{1,64}$")

    @field_validator("zoo")
    @classmethod
    def _zoo_known(cls, v: str) -> str:
        if v not in _VALID_ZOOS:
            raise ValueError(
                f"unknown zoo {v!r}; expected one of {sorted(_VALID_ZOOS)}"
            )
        return v

    @field_validator("universe")
    @classmethod
    def _universe_known(cls, v: str) -> str:
        return _known_bench_universe(v)


class CompareRequest(BaseModel):
    """POST /alpha/compare body — a head-to-head of >= 2 named alphas."""

    alpha_ids: list[str] = Field(..., min_length=2, max_length=50)
    request_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    universe: str = Field(
        ..., min_length=1, max_length=64,
        description="Bench universe key; GET /alpha/readiness lists them and whether each can run.",
    )
    period: str = Field(..., min_length=4, max_length=32)
    sort: str = Field("ir", min_length=1, max_length=32)

    @field_validator("alpha_ids")
    @classmethod
    def _ids_well_formed(cls, v: list[str]) -> list[str]:
        # De-duplicate (preserve order) and validate each id shape.
        seen: set[str] = set()
        out: list[str] = []
        for aid in v:
            if not _ALPHA_ID_RE.fullmatch(aid or ""):
                raise ValueError(f"invalid alpha_id {aid!r}")
            if aid not in seen:
                seen.add(aid)
                out.append(aid)
        if len(out) < 2:
            raise ValueError("need at least 2 distinct alpha_ids to compare")
        return out

    @field_validator("universe")
    @classmethod
    def _universe_known(cls, v: str) -> str:
        return _known_bench_universe(v)

    @field_validator("sort")
    @classmethod
    def _sort_known(cls, v: str) -> str:
        if v not in _VALID_SORTS:
            raise ValueError(f"unknown sort {v!r}; expected one of {sorted(_VALID_SORTS)}")
        return v


# ---------------------------------------------------------------------------
# Bench worker (runs in a thread; LLM-free, pandas-heavy)
# ---------------------------------------------------------------------------


def _make_progress_cb(
    job_id: str, jobs: dict[str, dict[str, Any]] = ALPHA_BENCH_JOBS
) -> Callable[[int, int, str], None]:
    """Return an on_progress closure that updates the job entry in-place."""

    def _cb(n_done: int, n_total: int, alpha_id: str) -> None:
        with _JOBS_LOCK:
            job = jobs.get(job_id)
            if job is None:
                return
            job["progress"] = {
                "stage": "computing",
                "n_done": int(n_done),
                "n_total": int(n_total),
                "current_alpha_id": alpha_id,
            }
            if job["status"] == "queued":
                job["status"] = "running"

    return _cb


def _stage_callback(job_id: str, jobs: dict) -> Callable[[str], None]:
    """Record pipeline phase without treating data loading as factor progress."""
    def update(stage: str) -> None:
        with _JOBS_LOCK:
            if job_id in jobs:
                jobs[job_id]["progress"]["stage"] = stage
    return update


def _run_bench_blocking(job_id: str, zoo: str, universe: str, period: str, top: int, alpha_id: str | None = None, costs: dict | None = None) -> None:
    """Synchronous bench worker (called via ``asyncio.to_thread``)."""
    from src.factors.bench_runner import run_bench  # local import: heavy deps

    with _JOBS_LOCK:
        job = ALPHA_BENCH_JOBS.get(job_id)
        if job is not None:
            job["status"] = "running"

    try:
        result = run_bench(
            zoo=zoo,
            universe=universe,
            period=period,
            top=top,
            on_progress=_make_progress_cb(job_id),
            on_stage=_stage_callback(job_id, ALPHA_BENCH_JOBS),
            only=[alpha_id] if alpha_id else None,
            **({"costs": costs} if costs is not None else {}),
        )
    except Exception as exc:  # noqa: BLE001 — worker must never crash the loop
        logger.exception("alpha bench worker crashed (job=%s)", job_id)
        with _JOBS_LOCK:
            job = ALPHA_BENCH_JOBS.get(job_id)
            if job is not None:
                job["status"] = "error"
                job["error"] = _safe_error(exc)
                job["_finished_at"] = time.time()
        return

    with _JOBS_LOCK:
        job = ALPHA_BENCH_JOBS.get(job_id)
        if job is None:
            return
        if result.get("status") != "ok":
            job["status"] = "error"
            # bench_runner's own error string is curated (universe load failed,
            # forward returns failed, etc.) — safe to surface.
            job["error"] = result.get("error", "unknown")
        else:
            # Strip the bulky per-alpha lists — the API contract returns
            # summary-only on the result event. We keep ``n_skipped`` (the
            # count) which ``_result_for_wire`` reshapes into ``skipped``.
            slim = {
                k: v for k, v in result.items() if k not in ("rows", "skipped")
            }
            job["status"] = "done"
            job["result"] = slim
        job["_finished_at"] = time.time()


def _run_compare_blocking(
    job_id: str, alpha_ids: list[str], universe: str, period: str, sort: str
) -> None:
    """Synchronous compare worker (called via ``asyncio.to_thread``).

    Unlike bench, the comparison's product IS the per-alpha ranking, so the full
    (already-slim) envelope is stored as the job result.
    """
    from src.factors.compare_runner import compare_alphas  # local import: heavy deps

    with _JOBS_LOCK:
        job = ALPHA_COMPARE_JOBS.get(job_id)
        if job is not None:
            job["status"] = "running"

    try:
        result = compare_alphas(
            alpha_ids,
            universe,
            period,
            sort=sort,
            on_progress=_make_progress_cb(job_id, ALPHA_COMPARE_JOBS),
            on_stage=_stage_callback(job_id, ALPHA_COMPARE_JOBS),
        )
    except Exception as exc:  # noqa: BLE001 — worker must never crash the loop
        logger.exception("alpha compare worker crashed (job=%s)", job_id)
        with _JOBS_LOCK:
            job = ALPHA_COMPARE_JOBS.get(job_id)
            if job is not None:
                job["status"] = "error"
                job["error"] = _safe_error(exc)
                job["_finished_at"] = time.time()
        return

    with _JOBS_LOCK:
        job = ALPHA_COMPARE_JOBS.get(job_id)
        if job is None:
            return
        if result.get("status") != "ok":
            job["status"] = "error"
            # compare_alphas' error string is curated (too few ids, nothing
            # evaluable, bubbled bench error) — safe to surface.
            job["error"] = result.get("error", "unknown")
        else:
            job["status"] = "done"
            job["result"] = result
        job["_finished_at"] = time.time()


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

AuthDep = Callable[..., Awaitable[Any] | Any]


def register_alpha_routes(
    app: FastAPI,
    require_auth: AuthDep | None = None,
    require_event_stream_auth: AuthDep | None = None,
    require_write_auth: AuthDep | None = None,
) -> None:
    """Mount the alpha routes onto ``app``.

    Args:
        app: The host FastAPI app.
        require_auth: Header-auth dependency for JSON endpoints.
        require_event_stream_auth: Query-param-auth dependency for SSE endpoints.
        require_write_auth: Write authorization for saved portfolios and project links.

    For backwards compatibility, when the dependency callables are not passed
    explicitly we resolve them from the host ``api_server`` module via
    ``sys.modules``. Prefer the explicit form in new call sites.
    """
    if require_auth is None or require_event_stream_auth is None:
        host = _api_host()
        if host is None:  # pragma: no cover — only triggers on weird import setups
            raise RuntimeError(
                "register_alpha_routes: api_server module not in sys.modules; "
                "pass require_auth/require_event_stream_auth explicitly"
            )
        if require_auth is None:
            require_auth = host.require_auth
        if require_event_stream_auth is None:
            require_event_stream_auth = host.require_event_stream_auth

    # -----------------------------------------------------------------------
    # GET /alpha/list
    # -----------------------------------------------------------------------

    @app.get("/alpha/readiness", dependencies=[Depends(require_auth)])
    async def alpha_readiness():
        """Report configuration and mathematical prerequisites without network probes."""
        from src.factors.registry import get_default_registry
        from src.factors.universes.registry import readiness_map

        registry = get_default_registry()
        return {
            "universes": readiness_map(),
            "zoo_counts": {
                zoo: len(registry.list(zoo=zoo)) for zoo in sorted(_VALID_ZOOS)
            },
        }

    @app.get("/alpha/bench/{job_id}", dependencies=[Depends(require_auth)])
    async def bench_snapshot(job_id: str):
        return _job_snapshot(ALPHA_BENCH_JOBS, job_id, _result_for_wire)

    @app.get("/alpha/compare/{job_id}", dependencies=[Depends(require_auth)])
    async def compare_snapshot(job_id: str):
        return _job_snapshot(ALPHA_COMPARE_JOBS, job_id, _compare_result_for_wire)

    @app.get("/alpha/list", dependencies=[Depends(require_auth)])
    async def list_alphas(
        zoo: str | None = Query(None, max_length=64),
        theme: str | None = Query(None, max_length=64),
        universe: str | None = Query(None, max_length=64),
        limit: int = Query(100, ge=1, le=1000),
    ) -> dict[str, Any]:
        """List alphas, optionally filtered by zoo / theme / universe."""
        if zoo is not None and zoo not in _VALID_ZOOS:
            raise HTTPException(
                status_code=400,
                detail=f"unknown zoo {zoo!r}; expected one of {sorted(_VALID_ZOOS)}",
            )
        if theme is not None and theme not in _VALID_THEMES:
            raise HTTPException(
                status_code=400,
                detail=f"unknown theme {theme!r}; expected one of {sorted(_VALID_THEMES)}",
            )
        if universe is not None:
            from src.factors.universes.registry import metadata_aliases

            universe = metadata_aliases().get(universe, universe)
        if universe is not None and universe not in _VALID_UNIVERSES:
            raise HTTPException(
                status_code=400,
                detail=f"unknown universe {universe!r}; expected one of {sorted(_VALID_UNIVERSES)}",
            )

        from src.factors.registry import get_default_registry

        registry = get_default_registry()
        try:
            ids = registry.list(zoo=zoo, theme=theme, universe=universe)
        except Exception as exc:  # noqa: BLE001
            logger.exception("registry.list failed")
            raise HTTPException(status_code=500, detail=_safe_error(exc))

        total = len(ids)
        sliced = ids[:limit]
        alphas: list[dict[str, Any]] = []
        for aid in sliced:
            try:
                a = registry.get(aid)
            except KeyError:
                continue
            meta = a.meta or {}
            alphas.append(
                {
                    "id": a.id,
                    "zoo": a.zoo,
                    "theme": meta.get("theme", []),
                    "universe": meta.get("universe", []),
                    "nickname": meta.get("nickname"),
                    "decay_horizon": meta.get("decay_horizon"),
                    "min_warmup_bars": meta.get("min_warmup_bars"),
                    "requires_sector": bool(meta.get("requires_sector", False)),
                }
            )
        return {
            "status": "ok",
            "alphas": alphas,
            "total": total,
            "returned": len(alphas),
            "truncated": total > len(alphas),
        }

    # -----------------------------------------------------------------------
    # GET /alpha/{alpha_id}
    # -----------------------------------------------------------------------

    @app.get("/alpha/{alpha_id}", dependencies=[Depends(require_auth)])
    async def get_alpha(alpha_id: str) -> dict[str, Any]:
        """Return alpha metadata + the source code of its zoo .py file."""
        if not _ALPHA_ID_RE.fullmatch(alpha_id or ""):
            raise HTTPException(status_code=400, detail="invalid alpha_id")

        from src.factors.registry import RegistryError, get_default_registry

        registry = get_default_registry()
        try:
            alpha = registry.get(alpha_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail={"status": "error", "error": "alpha_id not found"},
            )

        try:
            source_code = registry.get_source(alpha_id)
        except RegistryError as exc:
            # Source-read failure is a degraded but recoverable case — log and
            # surface a short placeholder. The reason here is a typed registry
            # error (size cap or OS error from a known path), safe to expose.
            logger.warning("failed to read source for %s: %s", alpha_id, exc)
            source_code = f"# <source unavailable: {exc}>"

        return {
            "status": "ok",
            "alpha": {
                "id": alpha.id,
                "zoo": alpha.zoo,
                "module_path": alpha.module_path,
                "meta": alpha.meta,
            },
            "source_code": source_code,
        }

    # -----------------------------------------------------------------------
    # POST /alpha/bench
    # -----------------------------------------------------------------------

    @app.post("/alpha/strategy", dependencies=[Depends(require_write_auth or require_auth)])
    async def alpha_strategy(payload: AlphaStrategyRequest) -> dict[str, Any]:
        """Create one sandbox run and return its immutable report reference."""
        from src.config.accessor import get_env_config
        from src.tools.path_utils import FileRoots

        sem = _get_bench_semaphore()
        if sem.locked():
            raise HTTPException(429, "Alpha workers busy. Retry after the current runs finish.")
        async with sem:
            try:
                result = await asyncio.to_thread(
                    run_strategy, payload, roots=FileRoots.from_config(get_env_config().api)
                )
            except (ValueError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
        if result["status"] != "ok":
            raise HTTPException(422, f"Check daily OHLCV coverage and warmup for run {result['run_id']}")
        receipt = {k: result[k] for k in ("run_id", "report_sha256", "status")}
        if record := result.get("bench_record"):
            receipt["bench_record"] = {k: record[k] for k in ("status", "idea_id") if k in record}
        return receipt

    @app.post(
        "/alpha/bench",
        status_code=202,
        dependencies=[Depends(require_auth)],
    )
    async def kick_off_bench(payload: BenchRequest) -> dict[str, Any]:
        """Queue a background bench job and return a job_id."""
        # Cheap period parse pre-check so we 400 here instead of letting the
        # worker fail asynchronously.
        from src.tools.alpha_bench_tool import _parse_period

        try:
            _parse_period(payload.period)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid period: {exc}")

        _reject_single_asset(payload.universe)
        if payload.alpha_id:
            from src.factors.registry import get_default_registry
            try:
                selected = get_default_registry().get(payload.alpha_id)
            except KeyError:
                raise HTTPException(status_code=400, detail="Unknown alpha_id")
            if selected.zoo != payload.zoo:
                raise HTTPException(status_code=400, detail="The selected alpha does not belong to the chosen zoo")

        # Concurrency cap. We peek at the semaphore counter rather than
        # ``acquire(block=False)`` so the actual acquire happens inside the
        # worker (after the 202 is returned). _value is a CPython
        # implementation detail but it's been stable since 3.0 and asyncio's
        # own ``locked()`` uses it.
        # A retry after a lost POST response must return the same task.
        if payload.request_id:
            with _JOBS_LOCK:
                existing = ALPHA_BENCH_JOBS.get(payload.request_id)
                if existing:
                    if existing.get("_request") != payload.model_dump():
                        raise HTTPException(status_code=409, detail="request_id already used for different parameters")
                    return {"status": "ok", "job_id": payload.request_id}

        sem = _get_bench_semaphore()
        # ``locked()`` returns True iff the counter is 0; defensive check.
        if sem.locked() or getattr(sem, "_value", MAX_CONCURRENT_BENCHES) <= 0:
            raise HTTPException(
                status_code=429,
                detail="too many running benches; wait for one to finish",
            )

        _prune_old_jobs()

        from src.factors.registry import get_default_registry
        n_total = 1 if payload.alpha_id else len(get_default_registry().list(zoo=payload.zoo))
        job_id = payload.request_id or uuid.uuid4().hex
        with _JOBS_LOCK:
            ALPHA_BENCH_JOBS[job_id] = {
                "job_id": job_id,
                "_request": payload.model_dump(),
                "status": "queued",
                "zoo": payload.zoo,
                "universe": payload.universe,
                "period": payload.period,
                "top": payload.top,
                "alpha_id": payload.alpha_id,
                "created_at": _now_iso(),
                "progress": {"n_done": 0, "n_total": n_total, "current_alpha_id": None},
                "result": None,
                "error": None,
            }

        async def _runner() -> None:
            async with sem:
                try:
                    await asyncio.to_thread(
                        _run_bench_blocking,
                        job_id,
                        payload.zoo,
                        payload.universe,
                        payload.period,
                        payload.top,
                        payload.alpha_id,
                        **({"costs": payload.costs.model_dump()} if payload.costs is not None else {}),
                    )
                except Exception:  # noqa: BLE001 — never escape the loop
                    logger.exception("bench runner outer task crashed (job=%s)", job_id)
                    with _JOBS_LOCK:
                        job = ALPHA_BENCH_JOBS.get(job_id)
                        if job is not None and job["status"] not in ("done", "error"):
                            job["status"] = "error"
                            job["error"] = "internal error; see server logs"
                            job["_finished_at"] = time.time()

        task = asyncio.create_task(_runner())
        _RUNNING_TASKS.add(task)
        task.add_done_callback(_RUNNING_TASKS.discard)
        return {"status": "ok", "job_id": job_id}

    # -----------------------------------------------------------------------
    # GET /alpha/bench/{job_id}/stream
    # -----------------------------------------------------------------------

    @app.get(
        "/alpha/bench/{job_id}/stream",
        dependencies=[Depends(require_event_stream_auth)],
    )
    async def stream_bench(job_id: str, request: Request) -> StreamingResponse:
        """SSE: progress / result / done / error until the job terminates."""
        if not _JOB_ID_RE.fullmatch(job_id or ""):
            raise HTTPException(status_code=400, detail="invalid job_id")
        with _JOBS_LOCK:
            if job_id not in ALPHA_BENCH_JOBS:
                raise HTTPException(status_code=404, detail=f"job {job_id} not found")
        return _job_event_stream(ALPHA_BENCH_JOBS, job_id, request, _result_for_wire)

    # -----------------------------------------------------------------------
    # POST /alpha/compare
    # -----------------------------------------------------------------------

    @app.post(
        "/alpha/compare",
        status_code=202,
        dependencies=[Depends(require_auth)],
    )
    async def kick_off_compare(payload: CompareRequest) -> dict[str, Any]:
        """Queue a background head-to-head comparison and return a job_id."""
        from src.tools.alpha_bench_tool import _parse_period
        _reject_single_asset(payload.universe)

        try:
            _parse_period(payload.period)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid period: {exc}")

        # A retry after a lost POST response must return the same task.
        if payload.request_id:
            with _JOBS_LOCK:
                existing = ALPHA_COMPARE_JOBS.get(payload.request_id)
                if existing:
                    if existing.get("_request") != payload.model_dump():
                        raise HTTPException(status_code=409, detail="request_id already used for different parameters")
                    return {"status": "ok", "job_id": payload.request_id}

        sem = _get_compare_semaphore()
        if sem.locked() or getattr(sem, "_value", MAX_CONCURRENT_COMPARES) <= 0:
            raise HTTPException(
                status_code=429,
                detail="too many running comparisons; wait for one to finish",
            )

        _prune_old_jobs()

        job_id = payload.request_id or uuid.uuid4().hex
        with _JOBS_LOCK:
            ALPHA_COMPARE_JOBS[job_id] = {
                "job_id": job_id,
                "_request": payload.model_dump(),
                "status": "queued",
                "alpha_ids": payload.alpha_ids,
                "universe": payload.universe,
                "period": payload.period,
                "sort": payload.sort,
                "created_at": _now_iso(),
                "progress": {"n_done": 0, "n_total": len(payload.alpha_ids), "current_alpha_id": None},
                "result": None,
                "error": None,
            }

        async def _runner() -> None:
            async with sem:
                try:
                    await asyncio.to_thread(
                        _run_compare_blocking,
                        job_id,
                        payload.alpha_ids,
                        payload.universe,
                        payload.period,
                        payload.sort,
                    )
                except Exception:  # noqa: BLE001 — never escape the loop
                    logger.exception("compare runner outer task crashed (job=%s)", job_id)
                    with _JOBS_LOCK:
                        job = ALPHA_COMPARE_JOBS.get(job_id)
                        if job is not None and job["status"] not in ("done", "error"):
                            job["status"] = "error"
                            job["error"] = "internal error; see server logs"
                            job["_finished_at"] = time.time()

        task = asyncio.create_task(_runner())
        _RUNNING_TASKS.add(task)
        task.add_done_callback(_RUNNING_TASKS.discard)
        return {"status": "ok", "job_id": job_id}

    # -----------------------------------------------------------------------
    # GET /alpha/compare/{job_id}/stream
    # -----------------------------------------------------------------------

    @app.get(
        "/alpha/compare/{job_id}/stream",
        dependencies=[Depends(require_event_stream_auth)],
    )
    async def stream_compare(job_id: str, request: Request) -> StreamingResponse:
        """SSE: progress / result / done / error until the comparison terminates."""
        if not _JOB_ID_RE.fullmatch(job_id or ""):
            raise HTTPException(status_code=400, detail="invalid job_id")
        with _JOBS_LOCK:
            if job_id not in ALPHA_COMPARE_JOBS:
                raise HTTPException(status_code=404, detail=f"job {job_id} not found")
        return _job_event_stream(ALPHA_COMPARE_JOBS, job_id, request, _compare_result_for_wire)


# ---------------------------------------------------------------------------
# Streaming helpers (shared bench + compare SSE loop)
# ---------------------------------------------------------------------------


def _job_event_stream(
    jobs: dict[str, dict[str, Any]],
    job_id: str,
    request: Request,
    project_result: Callable[[dict[str, Any]], dict[str, Any]],
) -> StreamingResponse:
    """Shared SSE loop for bench + compare jobs.

    Emits ``progress`` whenever ``n_done`` advances, then a single ``result``
    (projected onto the wire contract via ``project_result``) followed by
    ``done`` on success, or ``error`` + ``done`` on failure. A heartbeat comment
    frame every ~15s keeps idle proxies from dropping the connection.
    """

    async def event_stream():
        last_progress = None
        last_emit = time.monotonic()
        while True:
            if await request.is_disconnected():
                return

            with _JOBS_LOCK:
                job = jobs.get(job_id)
                if job is None:
                    yield _sse("error", {"message": "job vanished"})
                    yield _sse("done", {"job_id": job_id})
                    return
                status = job["status"]
                progress = dict(job.get("progress") or {})
                result = job.get("result")
                error = job.get("error")

            if progress != last_progress:
                yield _sse("progress", progress)
                last_progress = progress
                last_emit = time.monotonic()

            if status == "done":
                if result is not None:
                    yield _sse("result", project_result(result))
                yield _sse(
                    "done",
                    {"job_id": job_id, "wall_seconds": (result or {}).get("wall_seconds")},
                )
                return
            if status == "error":
                yield _sse("error", {"message": error or "unknown error"})
                yield _sse("done", {"job_id": job_id})
                return

            if time.monotonic() - last_emit >= _SSE_HEARTBEAT_SECONDS:
                yield ": ping\n\n"
                last_emit = time.monotonic()

            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _compare_result_for_wire(result: dict[str, Any]) -> dict[str, Any]:
    """Project the compare envelope onto the `result` event.

    The comparison envelope is already slim (a small ranking of user-selected
    alphas + skipped list), so we forward it whole minus the redundant top-level
    ``status`` (the SSE event type already conveys success).
    """
    return {k: v for k, v in result.items() if k != "status"}


def _job_snapshot(jobs: dict, job_id: str, project: Callable) -> dict:
    """Return a bounded public snapshot; expired/restarted jobs fail explicitly."""
    if not _JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(status_code=400, detail="invalid job_id")
    with _JOBS_LOCK:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job expired or the server restarted. Start a new evaluation.")
        snapshot = {key: value for key, value in job.items() if not key.startswith("_")}
        snapshot["progress"] = dict(job.get("progress") or {})
        snapshot["result"] = project(job["result"]) if job.get("result") else None
    return snapshot


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------


def _sse(event: str, data: dict[str, Any]) -> str:
    """Format a single SSE frame."""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def _result_for_wire(result: dict[str, Any]) -> dict[str, Any]:
    """Project the bench-runner result onto the API contract's `result` event.

    Keeps: alive / reversed / dead / skipped / n_alphas_tested / top5_by_ir /
    dead_examples / by_theme / meta. The frontend renders skipped count and
    surfaces universe meta (e.g. survivorship_bias) so users see degraded
    runs clearly.

    Drops anything internal (wall_seconds is reported on the `done` event;
    rows / per-alpha skipped[] are stripped server-side to keep payloads small).
    """
    wire: dict[str, Any] = {}
    keep = (
        "alive",
        "reversed",
        "dead",
        "top5_by_ir",
        "dead_examples",
        "by_theme",
        "n_alphas_tested",
        "meta",
    )
    for k in keep:
        if k in result:
            wire[k] = result[k]
    if "n_skipped" in result:
        wire["skipped"] = result["n_skipped"]
    return wire
