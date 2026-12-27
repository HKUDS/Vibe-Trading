"""Account-specific deterministic, constant-quote funding paths."""

from datetime import date
from .review_market import Evidence, Text, Money


class Flow(Evidence):
    id: Text
    day: date
    amount_usd: Money
    actual_day: date | None = None
    actual_usd: Money | None = None
    receipt: str = ""
