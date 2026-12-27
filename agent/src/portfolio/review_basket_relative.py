"""Read-only attribution against the saved, verified local basket ledger."""

from .review_market import Evidence, Text


class BasketPin(Evidence):
    idea: Text
    revision: Text
