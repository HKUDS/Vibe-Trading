"""Budget overlay shared with the Agent's Desk launch tool."""

from dataclasses import asdict, replace

from .contracts import Allocation, BudgetProfile


def _overlay(base: Allocation, override: Allocation | None) -> Allocation:
    if override is None:
        return base
    return replace(base, **{name: value for name, value in asdict(override).items() if value is not None})


def run_profile(profile: BudgetProfile, override: Allocation | None) -> BudgetProfile:
    """Apply run limits and ensure the protected report can fit.

    Args:
        profile: Selected Desk budget.
        override: Explicit run dimensions.

    Returns:
        The effective profile.

    Raises:
        ValueError: A run limit cannot cover the report reserve.
    """
    run = _overlay(profile.run, override)
    for name in ("tokens", "requests", "seconds"):
        limit = getattr(run, name)
        if limit is not None and (getattr(profile.report_reserve, name) or 0) > limit:
            raise ValueError(f"report reserve exceeds run {name} limit")
    return replace(profile, run=run)
