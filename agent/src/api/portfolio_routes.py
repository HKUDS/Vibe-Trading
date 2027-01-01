"""Authenticated Web API for the local read-only portfolio dashboard."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictFloat, StrictInt

from src.api.security import require_auth, require_settings_write_auth
from src.portfolio.changes import unavailable_currencies
from src.portfolio.config import InvalidPortfolioScope
from src.portfolio.fx import DISPLAY_RATE_CURRENCIES
from src.personal.portfolio import can_reconcile_shadow
from src.portfolio.compatibility import valuation_scope
from src.portfolio.normalization import listing_symbol
from src.portfolio.service import PortfolioService
from src.portfolio.store import RefreshInProgress
from src.trading.connections import DuplicateConnectionId

_REFRESH_LOCK = threading.Lock()
_REFRESH_OPERATION_LOCK = threading.Lock()
_RECONNECT_OPERATION_LOCK = threading.Lock()
_RECONNECT_STATE_LOCK = threading.Lock()
_RECONNECT_TIMEOUT_SECONDS = 330
_RECONNECT_STATE = {
    "running": False,
    "source_id": None,
    "status": "idle",
    "error": None,
    "started_at": None,
    "finished_at": None,
}
_REFRESH_STATE = {
    "running": False,
    "current": None,
    "sources": {},
}


class TranslationRequest(BaseModel):
    version: str = Field(min_length=1)
    start: str
    end: str
    fx_csv: str


class CombinedJournalRequest(BaseModel, extra="forbid"):
    account_breakdown: bool = Field(False, strict=True)
    versions: list[str] = Field(min_length=2, max_length=20)
    currency: str
    anchor: str | None = None
    detail_date: str | None = None
    through: str | None = None
    fx_csv: str | None = Field(None, max_length=131072)


class StatementRequest(BaseModel):
    version: str = Field(min_length=1)
    start: str
    end: str
    statement_csv: str = Field(description=(
        "Normalized period totals and end quantities. Optional daily balances and "
        "holdings,YYYY-MM-DD,count[,SYMBOL,qty], valued rows with market values, "
        "trades grouped by symbol and side, or fills,YYYY-MM-DD,count[,SYMBOL,buy|sell,qty,unit_price,fee]. "
        "Repeat the five fields for each fill. Each supplied "
        "series must cover every selected session. Limit 131072 characters."
    ))


class PortfolioSourceRequest(BaseModel):
    connection_id: str
    source_kind: str = "connection"
    label: str
    enabled: StrictBool = True
    order: int = 0
    include_cash: StrictBool = True


class PortfolioSettingsRequest(BaseModel):
    display_currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    sources: list[PortfolioSourceRequest] = Field(default_factory=list, max_length=50)


class ExtraEtfImportRequest(BaseModel):
    csv_text: str = Field(max_length=4 * 1024 * 1024)
    label: str = Field(min_length=1, max_length=80)
    source_mtime: str
    expected_positions: int = Field(strict=True, ge=0, le=20000)
    max_age_days: int = Field(strict=True, ge=1, le=365)


class RebalanceRequest(BaseModel):
    snapshot_id: str
    target_weights: dict[str, StrictFloat | StrictInt] = Field(max_length=20001)


def _set_refresh_progress(source_id: str, status: str, error: str | None) -> None:
    """Record one source's live refresh state for the polling endpoint.

    Args:
        source_id: The configured source being refreshed.
        status: ``pending``, ``refreshing``, ``ok`` or ``error``.
        error: Short failure text, or ``None``.
    """
    with _REFRESH_LOCK:
        _REFRESH_STATE["current"] = source_id if status == "refreshing" else None
        _REFRESH_STATE["sources"][source_id] = {"status": status, "error": error}


def _reconnect_snapshot() -> dict:
    with _RECONNECT_STATE_LOCK:
        return deepcopy(_RECONNECT_STATE)


def _set_reconnect_state(**updates) -> None:
    with _RECONNECT_STATE_LOCK:
        _RECONNECT_STATE.update(updates)


def _stop_reconnect_process(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run_reconnect(source_id: str) -> None:
    process = None
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "src.portfolio.oauth_worker", source_id],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return_code = process.wait(timeout=_RECONNECT_TIMEOUT_SECONDS)
        if return_code == 0:
            _set_reconnect_state(status="authorized", error=None)
        else:
            _set_reconnect_state(
                status="error",
                error="Authorization did not complete. Close the old broker authorization tab and reconnect.",
            )
    except subprocess.TimeoutExpired:
        if process is not None:
            _stop_reconnect_process(process)
        _set_reconnect_state(
            status="timeout",
            error="Authorization timed out. The callback server was closed and reconnect is safe to retry.",
        )
    except Exception:
        if process is not None and process.poll() is None:
            _stop_reconnect_process(process)
        _set_reconnect_state(
            status="error", error="Unable to start the local authorization process."
        )
    finally:
        _set_reconnect_state(
            running=False,
            finished_at=datetime.now(timezone.utc).isoformat(),
        )
        _RECONNECT_OPERATION_LOCK.release()


def register_portfolio_routes(app: FastAPI) -> None:
    """Register the authenticated, read-only portfolio endpoints.

    Args:
        app: The FastAPI application to mount the routes on.
    """

    @app.exception_handler(InvalidPortfolioScope)
    async def _invalid_scope(_request, exc):
        return JSONResponse(status_code=422, content={
            "detail": {"code": "invalid_portfolio_scope", "message": str(exc)},
        })

    @app.exception_handler(DuplicateConnectionId)
    async def _ambiguous_connection(_request, exc):
        return JSONResponse(status_code=422, content={
            "detail": {"code": "duplicate_connection_id", "message": str(exc)},
        })

    def service(*, progress: bool = False) -> PortfolioService:
        return PortfolioService(
            progress_callback=_set_refresh_progress if progress else None
        )

    def snapshot_response(snapshot, portfolio):
        # Derived labels belong on the wire. Research events hash the original capture.
        lots = defaultdict(list)
        for position in snapshot.get("positions", []):
            lots[position.get("source_id") or position.get("broker")].append(position)
        accounts = []
        for row in snapshot.get("accounts", []):
            source = row.get("source_id")
            eligible = can_reconcile_shadow(row, lots[source], snapshot.get("fx"))
            # Either half of a login receipt can be missing. Only the store
            # can distinguish a legacy snapshot from a damaged recent one.
            if eligible:
                try:
                    portfolio.store.shadow_scope(snapshot, source)
                except (sqlite3.Error, ValueError):
                    eligible = False
            visible = {k: v for k, v in row.items() if k != "shadow_scope_proof"}
            accounts.append({**visible, "can_reconcile_shadow": eligible})
        view = {**snapshot, "accounts": accounts, **valuation_scope(accounts)}
        if "positions" in snapshot:
            view["positions"] = [
                {**row, "listing_symbol": listing_symbol(row) if row.get("asset_type") in ("stock", "etf") else None}
                for row in snapshot["positions"]
            ]
        fx = snapshot.get("fx") or {}
        if fx and (unavailable := unavailable_currencies(snapshot)):
            view["fx"] = {**fx, "unavailable_currencies": unavailable}
        return {"status": "ok", "snapshot": view}

    @app.get("/api/portfolio", dependencies=[Depends(require_auth)])
    def latest_portfolio(response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        portfolio = service()
        snapshot = portfolio.latest()
        if snapshot is None:
            return {"status": "empty", "snapshot": None}
        return snapshot_response(snapshot, portfolio)

    @app.post("/api/portfolio/refresh", dependencies=[Depends(require_auth)])
    def refresh_portfolio():
        if not _REFRESH_OPERATION_LOCK.acquire(blocking=False):
            raise HTTPException(
                status_code=409, detail="portfolio refresh already running"
            )
        try:
            selected = [
                item for item in service().settings()["sources"] if item["enabled"]
            ]
            with _REFRESH_LOCK:
                _REFRESH_STATE.update(
                    running=True,
                    current=None,
                    sources={
                        item["connection_id"]: {"status": "pending", "error": None}
                        for item in selected
                    },
                )
            portfolio = service(progress=True)
            return snapshot_response(portfolio.refresh(), portfolio)
        except RefreshInProgress as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        finally:
            with _REFRESH_LOCK:
                _REFRESH_STATE["running"] = False
                _REFRESH_STATE["current"] = None
            _REFRESH_OPERATION_LOCK.release()

    @app.get("/api/portfolio/refresh-status", dependencies=[Depends(require_auth)])
    def portfolio_refresh_status():
        with _REFRESH_LOCK:
            refresh = deepcopy(_REFRESH_STATE)
            # ``brokers`` was the original dashboard field name. Keep it as a
            # compatibility alias so an already-open frontend can safely poll
            # a newer backend while its cached assets are being replaced.
            refresh["brokers"] = deepcopy(refresh["sources"])
            return {"status": "ok", "refresh": refresh}

    @app.post(
        "/api/portfolio/sources/{source_id}/reconnect",
        dependencies=[Depends(require_auth)],
        status_code=202,
    )
    def reconnect_portfolio_source(source_id: str):
        if not _RECONNECT_OPERATION_LOCK.acquire(blocking=False):
            raise HTTPException(
                status_code=409, detail="portfolio reconnect already running"
            )
        try:
            service().reconnect_target(source_id)
        except (InvalidPortfolioScope, DuplicateConnectionId):
            _RECONNECT_OPERATION_LOCK.release()
            raise
        except RuntimeError as exc:
            _RECONNECT_OPERATION_LOCK.release()
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            _RECONNECT_OPERATION_LOCK.release()
            raise HTTPException(
                status_code=503, detail="Unable to load the local OAuth configuration"
            ) from exc
        _set_reconnect_state(
            running=True,
            source_id=source_id,
            status="authorizing",
            error=None,
            started_at=datetime.now(timezone.utc).isoformat(),
            finished_at=None,
        )
        try:
            threading.Thread(
                target=_run_reconnect,
                args=(source_id,),
                daemon=True,
                name=f"portfolio-oauth-{source_id}",
            ).start()
        except Exception:
            _RECONNECT_OPERATION_LOCK.release()
            _set_reconnect_state(
                running=False,
                status="error",
                error="Unable to start the local authorization task.",
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
            raise HTTPException(
                status_code=503, detail="Unable to start the local authorization task"
            )
        return {"status": "started", "reconnect": _reconnect_snapshot()}

    @app.get("/api/portfolio/reconnect-status", dependencies=[Depends(require_auth)])
    def portfolio_reconnect_status():
        return {"status": "ok", "reconnect": _reconnect_snapshot()}

    @app.get("/api/portfolio/settings", dependencies=[Depends(require_auth)])
    def portfolio_settings():
        instance = service()
        return {
            "status": "ok",
            "settings": instance.settings(),
            "display_currencies": DISPLAY_RATE_CURRENCIES,
            "catalog": instance.sources(),
        }

    @app.put(
        "/api/portfolio/settings",
        dependencies=[Depends(require_settings_write_auth)],
    )
    def update_portfolio_settings(payload: PortfolioSettingsRequest):
        try:
            instance = service()
            settings = instance.save_settings(payload.model_dump())
            return {"status": "ok", "settings": settings, "catalog": instance.sources(),
                    "display_currencies": DISPLAY_RATE_CURRENCIES}
        except (DuplicateConnectionId, InvalidPortfolioScope):
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/portfolio/imports/extraetf", dependencies=[Depends(require_settings_write_auth)])
    def import_extraetf(payload: ExtraEtfImportRequest):
        try:
            imported = service().settings_store.import_store.create(**payload.model_dump())
            return {"status": "ok", "import": imported}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/portfolio/review", dependencies=[Depends(require_auth)])
    def portfolio_review(payload: dict, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service().review(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/portfolio/rebalance", dependencies=[Depends(require_auth)])
    def portfolio_rebalance(payload: RebalanceRequest):
        try:
            return {"status": "ok", "proposal": service().rebalance(payload.snapshot_id, payload.target_weights)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/portfolio/history", dependencies=[Depends(require_auth)])
    def portfolio_history(response: Response, limit: int = Query(180, ge=1, le=2000)):
        response.headers["Cache-Control"] = "private, no-store"
        return {"status": "ok", "history": service().history(limit)}

    @app.get("/api/portfolio/attribution", dependencies=[Depends(require_auth)])
    def portfolio_attribution(version: str = Query(min_length=1), start: str | None = None, end: str | None = None):
        from src.portfolio.attribution import journal_attribution

        try:
            return journal_attribution(version, start, end)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/portfolio/attribution/combine", dependencies=[Depends(require_auth)])
    def combine_journals(body: CombinedJournalRequest):
        """Reconcile independent journal versions with no broker or Paper access."""
        from src.portfolio.combined import combined_attribution

        try:
            return combined_attribution(**body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/portfolio/attribution/fx", dependencies=[Depends(require_auth)])
    def portfolio_translation(body: TranslationRequest):
        from src.portfolio.attribution import journal_attribution

        try:
            return journal_attribution(**body.model_dump())["translation"]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/portfolio/attribution/statement", dependencies=[Depends(require_auth)])
    def portfolio_statement(body: StatementRequest):
        from src.portfolio.attribution import journal_attribution

        try:
            return journal_attribution(**body.model_dump())["statement"]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/portfolio/accounts", dependencies=[Depends(require_auth)])
    def portfolio_accounts(snapshot_id: str | None = Query(None, min_length=1)):
        try:
            return service().accounts(snapshot_id)
        except (DuplicateConnectionId, InvalidPortfolioScope):
            raise
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/portfolio/changes", dependencies=[Depends(require_auth)])
    def portfolio_changes(
        snapshot_id: str | None = Query(None, min_length=1),
        baseline_id: str | None = Query(None, min_length=1),
        currency: str = Query("USD"),
    ):
        if currency not in DISPLAY_RATE_CURRENCIES:
            raise HTTPException(status_code=422, detail="Unsupported display currency")
        return service().changes(snapshot_id, baseline_id, currency=currency)

    @app.get("/api/portfolio/analysis-context", dependencies=[Depends(require_auth)])
    def portfolio_analysis_context(response: Response, snapshot_id: str | None = Query(None, min_length=1)):
        response.headers["Cache-Control"] = "private, no-store"
        context = service().analysis_context(snapshot_id=snapshot_id)
        if context is None:
            raise HTTPException(status_code=404, detail="portfolio snapshot unavailable")
        return {"status": "ok", "context": context}

    @app.get("/api/portfolio/export.csv", dependencies=[Depends(require_auth)])
    def export_portfolio_csv(snapshot_id: str | None = Query(None, min_length=1)):
        portfolio = service()
        content = portfolio.export_csv() if snapshot_id is None else portfolio.export_csv(snapshot_id)
        if not content:
            raise HTTPException(status_code=404, detail="no portfolio snapshot exists")
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=portfolio.csv", "Cache-Control": "private, no-store"},
        )
