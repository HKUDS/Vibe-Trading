"""Bounded experiment requests; unknown settings fail at every entry point."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.paper.tape import ExecutionRequest


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CostScenario(RequestModel):
    initial_cash: float | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=80)
    fee_multiplier: float = Field(default=1, ge=0, le=100)
    extra_slippage_bps: float = Field(default=0, ge=0, lt=10000)


class PinnedAccount(RequestModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    report_sha256: str = Field(pattern="^[0-9a-f]{64}$")


class Funding(RequestModel):
    """Allocations follow the primary account then comparison accounts."""

    allocations: list[float] = Field(min_length=2, max_length=11)
    fx_spread_bps: float = Field(ge=0, lt=10000)
    settlement_sessions: dict[Literal["us", "hk", "cn_a"], dict[str, int]]

    @model_validator(mode="after")
    def _schedule(self):
        from datetime import date

        if min(self.allocations) <= 0 or not math.isclose(sum(self.allocations), 1, abs_tol=1e-10):
            raise ValueError("Positive allocations must sum to one")
        for schedule in self.settlement_sessions.values():
            for day, lag in schedule.items():
                if date.fromisoformat(day).isoformat() != day or not 0 <= lag <= 10:
                    raise ValueError("Use ISO effective dates and settlement lags in [0, 10]")
        return self


class Reporting(RequestModel):
    """Other independent accounts, with historical currency units per USD."""

    shared_cash: Funding | None = None
    base: Literal["USD", "HKD", "CNY"]
    accounts: list[PinnedAccount] = Field(default_factory=list, max_length=10)
    rates: dict[str, dict[Literal["HKD", "CNY"], float]] = Field(max_length=30000)


class SharedPaperRequest(RequestModel):
    """Advance a persistent, simulation-only account through completed sessions."""

    paper_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    run_dir: str = Field(min_length=1, max_length=4096)
    source_card_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    through: str
    reporting: Reporting
    fetch_fx: bool = False

    @model_validator(mode="after")
    def _policy(self):
        from datetime import date

        if date.fromisoformat(self.through).isoformat() != self.through:
            raise ValueError("Use a YYYY-MM-DD cutoff")
        if not self.reporting.accounts or not self.reporting.shared_cash:
            raise ValueError("Supply additional pinned accounts and a shared_cash policy")
        return self


class CostRequest(RequestModel):
    reporting: Reporting | None = None
    run_dir: str = Field(min_length=1, max_length=4096)
    source_card_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    scenarios: list[CostScenario] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_names(self):
        if len({row.name for row in self.scenarios}) != len(self.scenarios):
            raise ValueError("scenario names must be distinct")
        return self


class Candidate(RequestModel):
    name: str = Field(min_length=1, max_length=80)
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def finite_scalar_parameters(self):
        if len(self.parameters) > 20:
            raise ValueError("at most 20 constructor parameters are supported")
        for name, value in self.parameters.items():
            if not name.isidentifier() or name.startswith("_"):
                raise ValueError("parameter names must be public Python identifiers")
            if value is not None and not isinstance(value, (int, float, str, bool)):
                raise ValueError("constructor parameters must be JSON scalars")
            if isinstance(value, (int, float)) and not math.isfinite(value):
                raise ValueError("constructor parameters must be finite")
        return self


class WalkForwardRequest(RequestModel):
    history_audit: bool = Field(default=False, strict=True)
    run_dir: str = Field(min_length=1, max_length=4096)
    source_card_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    candidates: list[Candidate] = Field(min_length=1, max_length=12)
    train_bars: int = Field(ge=5, le=100000)
    test_bars: int = Field(ge=2, le=10000)
    holdout_bars: int = Field(default=0, ge=0, le=10000)
    max_folds: int = Field(default=5, ge=1, le=12)
    objective: Literal["sharpe", "total_return"] = "sharpe"
    training: Literal["rolling", "expanding"] = "rolling"

    @model_validator(mode="after")
    def unique_candidates(self):
        if len({row.name for row in self.candidates}) != len(self.candidates):
            raise ValueError("candidate names must be distinct")
        return self


class AuditRequest(RequestModel):
    alpha_ids: list[str] | None = Field(default=None, min_length=1, max_length=600)


class ReplayRequest(RequestModel):
    run_dir: str = Field(min_length=1, max_length=4096)
    source_card_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    case_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)
    trace_dir: str | None = Field(default=None, max_length=4096)


REQUEST_MODELS = {
    "execution": ExecutionRequest,
    "cost_sensitivity": CostRequest,
    "walk_forward": WalkForwardRequest,
    "factor_audit": AuditRequest,
    "replay": ReplayRequest,
}
