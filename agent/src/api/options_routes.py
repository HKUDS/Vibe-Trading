"""Options analysis HTTP routes for the Web UI.

Mounted by ``agent/api_server.py`` via ``register_options_routes(app, ...)``.
Pulled into its own module because ``api_server.py`` is already huge, matching
the ``alpha_routes.py`` slice pattern.

Routes (auth via the caller-supplied ``require_auth`` dependency):

- ``POST /options/payoff``  — multi-leg expiry payoff + spot/IV scenario analysis
- ``POST /options/volatility-surface``: observed/interpolated IV grid
- ``POST /options/volatility-surface/diagnostics``: observed-strike model-price checks
- ``GET  /options/chain``   — US-listed options chain for one expiration (Yahoo)

The routes delegate to existing agent tools and quantlib functions so pricing,
interpolation and diagnostics share the MCP implementation. No formula is
reimplemented here.

``POST /options/payoff`` returns the tool's envelope verbatim plus one additive
top-level ``greeks`` object: portfolio Greeks at entry (sum of ``qty * greek``
per leg, scaled by ``multiplier`` so cards show dollar exposure). Computed via
``src.quantlib.options.bs_greeks`` — theta per calendar day, vega/rho per 1
percentage point, the quantlib native convention.

Error surface:

- Payoff: pydantic request validation → 422 (FastAPI default). A tool-level
  error envelope (``{"status": "error", ...}``) → 400 with that same body.
  An unexpected exception inside the tool call → 502 with a generic envelope.
- Chain: missing/blank ticker → 400 ``{"ok": false, "error": "ticker is
  required"}``; a tool failure envelope (``ok: false``) → 502 with the tool's
  body; an unexpected exception inside the tool call → 502 with a generic
  envelope. Success → 200 with the tool envelope verbatim.

The chain call does Yahoo network I/O and runs in ``asyncio.to_thread``; the
payoff call is CPU-light but also runs in a worker thread so both endpoints
keep the event loop free under concurrent use.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.api._compat import _api_host
from src.tools.options_chain_tool import OptionsChainTool
from src.tools.options_payoff_tool import OptionsPayoffTool, _coerce_legs, _shared_grid

logger = logging.getLogger(__name__)

# Keep in sync with OptionsPayoffTool's parameter schema. Duplicated as pydantic
# constraints so bad requests fail fast with 422 before any tool work happens;
# the tool re-validates everything, so drift degrades to its error envelope.
_MAX_LEGS = 20
_MIN_SPOT_POINTS = 21
_MAX_SPOT_POINTS = 501
_DEFAULT_SPOT_POINTS = 121
_MAX_IV_SCENARIOS = 9

_GREEK_KEYS = ("delta", "gamma", "theta", "vega", "rho")


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class PayoffLeg(BaseModel):
    """One signed option leg of a payoff request."""

    option_type: Literal["call", "put"]
    strike: float = Field(..., gt=0)
    qty: int
    premium: float | None = Field(None, ge=0)

    @field_validator("qty", mode="before")
    @classmethod
    def _qty_not_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("qty must be a non-zero integer")
        return value

    @field_validator("qty")
    @classmethod
    def _qty_nonzero(cls, v: int) -> int:
        if v == 0:
            raise ValueError("qty must be a non-zero integer")
        return v


class PayoffAlternative(BaseModel):
    """Named leg set; all pricing assumptions come from the parent request."""

    model_config = {"extra": "forbid"}
    label: str = Field(..., min_length=1)
    legs: list[PayoffLeg] = Field(..., min_length=1, max_length=_MAX_LEGS)


class PayoffRequest(BaseModel):
    """POST /options/payoff body — mirrors ``OptionsPayoffTool.parameters``."""

    legs: list[PayoffLeg] = Field(..., min_length=1, max_length=_MAX_LEGS)
    label: str = "base"
    baseline_index: int = Field(0, ge=0, strict=True)
    alternatives: list[PayoffAlternative] = Field(default_factory=list, max_length=5)
    entry_spot: float = Field(..., gt=0)
    expiry_days: float = Field(..., ge=0)
    risk_free_rate: float = Field(0.05)
    volatility: float = Field(0.3, gt=0)
    multiplier: float = Field(1.0, gt=0)
    underlying_qty: float = Field(0.0, allow_inf_nan=False)
    price_as_of: str | None = None
    commission_rate: float = Field(0.001, ge=0, lt=1)
    spot_min: float | None = Field(None, ge=0)
    spot_max: float | None = Field(None, gt=0)
    spot_points: int = Field(_DEFAULT_SPOT_POINTS, ge=_MIN_SPOT_POINTS, le=_MAX_SPOT_POINTS)
    expiry_spot_values: list[Annotated[float, Field(ge=0, allow_inf_nan=False)]] | None = Field(None, min_length=1, max_length=_MAX_SPOT_POINTS)
    scenario_iv_values: (
        list[Annotated[float, Field(gt=0)]] | None
    ) = Field(None, min_length=1, max_length=_MAX_IV_SCENARIOS)


class SurfaceObservation(BaseModel):
    """One observed implied-volatility quote."""

    strike: float = Field(..., gt=0)
    time_to_expiry: float = Field(..., gt=0)
    implied_volatility: float = Field(..., ge=0)


class VolatilitySurfaceRequest(BaseModel):
    """POST /options/volatility-surface body."""

    observations: list[SurfaceObservation] = Field(..., min_length=1, max_length=400)
    spot: float = Field(..., gt=0)
    strikes: list[float] | None = Field(None, min_length=1, max_length=400)
    expiries: list[float] | None = Field(None, min_length=1, max_length=400)


class DiagnosticSurfaceObservation(SurfaceObservation):
    """Finite JSON numbers without coercing strings or booleans."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")


class SurfaceDiagnosticsRequest(BaseModel):
    """Observed IV slices and explicit European call model assumptions."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")

    observations: list[DiagnosticSurfaceObservation] = Field(
        ..., min_length=1, max_length=400
    )
    spot: float = Field(..., gt=0)
    risk_free_rate: float = 0.0
    dividend_yield: float = 0.0


class _SurfaceDiagnosticsRoute(APIRoute):
    """Keep rejected non-finite inputs out of the diagnostic error response."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """Return the typed handler with JSON-safe validation errors."""
        handler = super().get_route_handler()

        async def validate(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Raw inputs/context can contain infinity from a JSON exponent.
                detail = [
                    {key: error[key] for key in ("loc", "msg", "type")}
                    for error in exc.errors()
                ]
                return JSONResponse(status_code=422, content={"detail": detail})

        return validate


def _tool_params(payload: PayoffRequest) -> dict[str, Any]:
    """Project the validated request onto the tool's execute() kwargs.

    Optional fields left at ``None`` are omitted so the tool applies its own
    defaults (chart bounds derived from strikes/spot, the five default IV
    scenarios), exactly as on the MCP surface.
    """
    return payload.model_dump(exclude_none=True)


def _portfolio_greeks(payload: PayoffRequest) -> dict[str, float]:
    """Portfolio Greeks at entry, in dollar exposure per unit of ``multiplier``.

    Legs are re-run through the tool's own ``_coerce_legs`` so the Greeks use
    exactly the same leg values the payoff envelope was built from. ``qty`` is
    already signed, so summing ``qty * greek`` nets longs against shorts.
    Conventions are ``bs_greeks``' native ones: theta per calendar day,
    vega/rho per 1 percentage point — no conversion applied.
    """
    legs = _coerce_legs([leg.model_dump(exclude_none=True) for leg in payload.legs])
    time_to_expiry = payload.expiry_days / 365.0
    return _greeks_at(payload, legs, payload.entry_spot, time_to_expiry)


def _greeks_at(payload, legs, spot, years):
    """Net portfolio sensitivities at one scenario grid point."""
    from src.quantlib.options import bs_greeks

    totals = {key: 0.0 for key in _GREEK_KEYS}
    totals["delta"] = payload.underlying_qty
    for leg in legs:
        greeks = bs_greeks(
            S=spot,
            K=leg.strike,
            T=years,
            r=payload.risk_free_rate,
            sigma=payload.volatility,
            option_type=leg.option_type,
        )
        for key in _GREEK_KEYS:
            totals[key] += leg.qty * greeks[key]
    return {key: round(value * payload.multiplier, 6) for key, value in totals.items()}


def _time_surface(payload: PayoffRequest):
    """Sample a bounded common price/time lattice, keeping every entry fill fixed."""
    import numpy as np

    from backtest.options_payoff import OptionLeg, _leg_premiums, scenario_grid

    params = _tool_params(payload)
    names = [payload.label, *(alt.label for alt in payload.alternatives)]
    labels = {name.strip().casefold() for name in names}
    if "" in labels or len(labels) != len(names) or payload.baseline_index >= len(names):
        raise ValueError("Invalid strategy names or baseline")
    groups = [_coerce_legs(row) for row in [params["legs"], *(alt["legs"] for alt in params["alternatives"])]]
    spots = _shared_grid({**params, "spot_points": 33}, [leg for group in groups for leg in group]).display
    if spots[0] < payload.entry_spot < spots[-1]:
        spots = np.unique(np.append(spots, payload.entry_spot))
    days = np.linspace(payload.expiry_days, 0, 13) if payload.expiry_days else np.array([0.0])
    strategies = []
    for label, legs in zip(names, groups, strict=True):
        premiums = _leg_premiums(legs, payload.entry_spot, payload.expiry_days / 365,
                                 payload.risk_free_rate, payload.volatility)
        fixed = [OptionLeg(leg.option_type, leg.strike, leg.qty, float(premium))
                 for leg, premium in zip(legs, premiums, strict=True)]
        pnl, greeks = [], []
        for remaining in days:
            years = float(remaining) / 365
            row = scenario_grid(
                fixed, spots, np.array([payload.volatility]), entry_spot=payload.entry_spot,
                time_to_expiry=years, rate=payload.risk_free_rate, entry_iv=payload.volatility,
                multiplier=payload.multiplier, commission_rate=payload.commission_rate,
                underlying_qty=payload.underlying_qty,
            )
            pnl.append(row[0].round(8).tolist())
            greeks.append([_greeks_at(payload, fixed, float(spot), years) for spot in spots])
        strategies.append(dict(label=label, pnl=pnl, greeks=greeks))
    return dict(days=days.tolist(), spots=spots.tolist(), strategies=strategies)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

AuthDep = Callable[..., Awaitable[Any] | Any]


# Load scientific dependencies inside the same worker as the computation.
def _surface(**params):
    from src.quantlib.volatility import implied_volatility_surface

    return implied_volatility_surface(**params)


def _diagnostics(**params):
    from src.quantlib.volatility import diagnose_iv_surface

    return diagnose_iv_surface(**params)


def register_options_routes(
    app: FastAPI,
    require_auth: AuthDep | None = None,
    *,
    include_gateway: bool = True,
) -> None:
    """Mount the options routes onto ``app``.

    Args:
        app: The host FastAPI app.
        require_auth: Header-auth dependency for all options endpoints.
        include_gateway: Also mount gateway routes when the host has not already done so.

    For backwards compatibility, when the dependency callable is not passed
    explicitly we resolve it from the host ``api_server`` module via
    ``sys.modules``. Prefer the explicit form in new call sites.
    """
    if require_auth is None:
        host = _api_host()
        if host is None:  # pragma: no cover — only triggers on weird import setups
            raise RuntimeError(
                "register_options_routes: api_server module not in sys.modules; "
                "pass require_auth explicitly"
            )
        require_auth = host.require_auth

    if include_gateway:
        from src.data_gateway.api import register_gateway_routes

        register_gateway_routes(app, require_auth)

    # -----------------------------------------------------------------------
    # POST /options/payoff
    # -----------------------------------------------------------------------

    @app.post("/options/time-surface", dependencies=[Depends(require_auth)])
    async def options_time_surface(payload: PayoffRequest) -> Response:
        """Return scenario marks and sensitivities without repricing entry premiums.

        Args:
            payload: Validated strategy definitions and shared assumptions.

        Returns:
            A price/time surface per strategy or a sanitized input error.
        """
        try:
            return JSONResponse(await asyncio.to_thread(_time_surface, payload))
        except (ValueError, TypeError, ArithmeticError):
            return JSONResponse(status_code=400, content={"error": "invalid_surface_inputs"})

    @app.post("/options/payoff", dependencies=[Depends(require_auth)])
    async def options_payoff(payload: PayoffRequest) -> Response:
        """Tool-identical payoff analysis plus portfolio Greeks at entry."""
        params = _tool_params(payload)
        tool = OptionsPayoffTool()
        try:
            raw = await asyncio.to_thread(tool.execute, **params)
            envelope = json.loads(raw)
        except Exception:  # noqa: BLE001 — never leak a stack frame to clients
            logger.exception("options payoff tool call failed")
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": "payoff computation failed"},
            )
        if envelope.get("status") != "ok":
            # Curated tool error envelope (bad bounds, bad scenarios, ...) —
            # surface it verbatim as a client error.
            return JSONResponse(status_code=400, content=envelope)
        envelope["greeks"] = _portfolio_greeks(payload)
        return envelope

    # -----------------------------------------------------------------------
    # POST /options/volatility-surface
    # -----------------------------------------------------------------------

    @app.post("/options/volatility-surface", dependencies=[Depends(require_auth)])
    async def options_volatility_surface(payload: VolatilitySurfaceRequest) -> Response:
        """Build an observed/interpolated IV grid without fetching market data."""
        params = payload.model_dump(exclude_none=True)
        try:
            return await asyncio.to_thread(_surface, **params)
        except ValueError as exc:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": str(exc)}
            )
        except Exception:  # noqa: BLE001
            logger.exception("options volatility surface computation failed")
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": "volatility surface computation failed"},
            )

    diagnostics = APIRouter(route_class=_SurfaceDiagnosticsRoute)

    @diagnostics.post(
        "/options/volatility-surface/diagnostics", dependencies=[Depends(require_auth)]
    )
    async def options_surface_diagnostics(
        payload: SurfaceDiagnosticsRequest,
    ) -> Response:
        """Check original observed slices without changing the interpolation grid."""
        try:
            result = await asyncio.to_thread(
                _diagnostics, **payload.model_dump()
            )
            return JSONResponse(content=result)
        except ValueError as exc:
            return JSONResponse(
                status_code=400, content={"ok": False, "error": str(exc)}
            )
        except Exception:  # noqa: BLE001
            logger.exception("options surface diagnostics failed")
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": "surface diagnostics failed"},
            )

    app.include_router(diagnostics)

    # -----------------------------------------------------------------------
    # GET /options/chain
    # -----------------------------------------------------------------------

    @app.get("/options/chain", dependencies=[Depends(require_auth)])
    async def options_chain(
        ticker: str | None = Query(None, max_length=64),
        expiration: int | None = Query(None),
        near_spot_count: int | None = Query(None, ge=1, le=60),
    ) -> Response:
        """Wrap ``OptionsChainTool`` (Yahoo network I/O, run in a thread)."""
        if ticker is None or not ticker.strip():
            return JSONResponse(
                status_code=400, content={"ok": False, "error": "ticker is required"}
            )
        kwargs: dict[str, Any] = {"ticker": ticker}
        if expiration is not None:
            kwargs["expiration"] = expiration
        if near_spot_count is not None:
            kwargs["near_spot_count"] = near_spot_count
        tool = OptionsChainTool()
        try:
            raw = await asyncio.to_thread(tool.execute, **kwargs)
            envelope = json.loads(raw)
        except Exception:  # noqa: BLE001 — never leak a stack frame to clients
            logger.exception("options chain tool call failed (ticker=%s)", ticker)
            return JSONResponse(
                status_code=502,
                content={"ok": False, "error": "options chain request failed"},
            )
        if not envelope.get("ok"):
            return JSONResponse(status_code=502, content=envelope)
        return envelope
