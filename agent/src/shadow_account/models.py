"""Frozen data contracts for previously saved Shadow Account profiles."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

# Price features recognized in existing profiles.
PRICE_FEATURES: tuple[str, ...] = ("entry_rsi14", "prior_5d_return")

#: Canonical comparison spellings accepted inside an ``entry_condition`` value.
COMPARISON_ALIASES: dict[str, str] = {
    ">": ">",
    "gt": ">",
    ">=": ">=",
    "gte": ">=",
    "ge": ">=",
    "<": "<",
    "lt": "<",
    "<=": "<=",
    "lte": "<=",
    "le": "<=",
    "==": "==",
    "=": "==",
    "eq": "==",
    "!=": "!=",
    "<>": "!=",
    "ne": "!=",
}


def canonical_comparison(op: Any) -> str | None:
    """Return the canonical operator spelling for *op*, or ``None``.

    Args:
        op: An operator as written in a rule condition.

    Returns:
        One of ``>``, ``>=``, ``<``, ``<=``, ``==``, ``!=``; ``None`` when the
        spelling is not part of the shared grammar.
    """
    return COMPARISON_ALIASES.get(str(op).strip().lower())


@dataclass(frozen=True)
class ShadowRule:
    """One human-readable if-then rule distilled from profitable roundtrips.

    Attributes:
        rule_id: Stable ID like "R1", "R2".
        human_text: Chinese natural-language description (<=30 chars).
        entry_condition: Structured condition dict for codegen. Keys are
            feature names (e.g. "prior_5d_return", "market"). For a
            ``PRICE_FEATURES`` key the value may be a bare scalar (read as
            ``>=``), an ``(op, value)`` pair, or a ``{"min", "max"}``
            mapping; the generated engine (``codegen.render_signal_engine``)
            expresses inclusive bounds only and raises ``ValueError`` for
            ``>``, ``<``, ``==``, ``!=``. ``market`` must be a string.
        exit_condition: Structured exit condition dict.
        holding_days_range: (min, max) integer days.
        support_count: Number of profitable roundtrips supporting this rule.
        coverage_rate: Fraction of all profitable roundtrips this rule covers.
        sample_trades: Representative "<symbol>@<date>" strings.
        weight: Signal weight for codegen (default 1.0).
    """

    rule_id: str
    human_text: str
    entry_condition: dict[str, Any]
    exit_condition: dict[str, Any]
    holding_days_range: tuple[int, int]
    support_count: int
    coverage_rate: float
    sample_trades: tuple[str, ...]
    weight: float = 1.0


@dataclass(frozen=True)
class ShadowProfile:
    """User's extracted trading shadow.

    Attributes:
        shadow_id: "shadow_<8-hex>" unique ID.
        created_at: ISO8601 UTC timestamp.
        journal_hash: SHA1 of the source journal content for idempotency.
        source_market: Primary market from the journal ("china_a" etc.).
        profitable_roundtrips: Number of roundtrips used for extraction.
        total_roundtrips: Total roundtrips in journal.
        date_range: (start_iso, end_iso) of the journal.
        profile_text: One-paragraph Chinese portrait for Section 1.
        rules: Tuple of 3-5 ShadowRule.
        preferred_markets: Markets the user actually traded, frequency-sorted.
        typical_holding_days: (median, p75) in days.
    """

    shadow_id: str
    created_at: str
    journal_hash: str
    source_market: str
    profitable_roundtrips: int
    total_roundtrips: int
    date_range: tuple[str, str]
    profile_text: str
    rules: tuple[ShadowRule, ...]
    preferred_markets: tuple[str, ...]
    typical_holding_days: tuple[float, float]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-safe dict."""
        return asdict(self)
