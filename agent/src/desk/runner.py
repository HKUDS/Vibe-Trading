"""Budget overlay shared with the Agent's Desk launch tool."""

from dataclasses import asdict, replace

from .contracts import Allocation


def _overlay(base: Allocation, override: Allocation | None) -> Allocation:
    if override is None:
        return base
    return replace(base, **{name: value for name, value in asdict(override).items() if value is not None})
