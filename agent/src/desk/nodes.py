"""Desk tool allowlists and report parsing for archived DAG runs."""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import NumericRole, ProposedValue, _freeze_numeric_fields


# Deliberately local built-ins. Registry membership alone also admits unrelated
# host/MCP tools, and a general-purpose strategy runner executes supplied Python.
_RESEARCH_MODULES = {
    "read_url": "web_reader_tool",
    "etf_holdings": "etf_holdings_tool",
    "get_financial_statements": "financial_statements_tool",
    "get_fund_flow": "fund_flow_tool",
    "get_fundamentals": "get_fundamentals_tool",
    "get_institutional_holdings": "institutional_holdings_tool",
    "get_macro_series": "fred_macro_tool",
    "get_margin_trading": "margin_trading_tool",
    "get_market_data": "market_data_tool",
    "get_options_chain": "options_chain_tool",
    "get_sec_filings": "sec_filings_tool",
    "get_stock_news": "stock_news_tool",
    "get_stock_profile": "stock_profile_tool",
    "orderbook_depth": "orderbook_depth_tool",
    "prediction_market": "prediction_market_tool",
    "research_papers": "research_papers_tool",
}
COMPUTE_TOOL_NAME = "quantlib_call"
COMPUTE_TOOLS = {
    COMPUTE_TOOL_NAME: "quantlib_tool",
    "backtest": "backtest_tool",
    "write_file": "write_file_tool",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class CitedSegment:
    """A finding with its own evidence IDs and declared numeric role.

    Args:
        text: Markdown paragraph.
        evidence_ids: References in the paragraph's pinned projection.
        role: Meaning of its numbers. Omission denotes an observation.
        proposed_values: Explicit decision values for proposal or judgment.
        list_path: Mapping keys from the cited value to the counted list.
        unverified: Verification result set by the runner.

    Raises:
        ValueError: If the declared numeric role is unknown.
    """

    text: str
    evidence_ids: tuple[str, ...] = ()
    role: NumericRole = NumericRole.OBSERVED
    proposed_values: tuple[ProposedValue, ...] = ()
    list_path: tuple[str, ...] | None = None
    unverified: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", NumericRole(self.role))
        _freeze_numeric_fields(self)


@dataclass(frozen=True, slots=True, init=False)
class CitedText:
    """A sequence of findings, also accepting legacy whole-port text.

    Args:
        text: Legacy whole-port text.
        evidence_ids: The shared citations for legacy text.
        segments: Findings with individually declared citations.

    Raises:
        ValueError: If the two forms are mixed or there are no findings.
    """

    segments: tuple[CitedSegment, ...]

    def __init__(
        self, *, text: str | None = None, evidence_ids: tuple[str, ...] = (),
        segments: tuple[CitedSegment, ...] | None = None,
    ) -> None:
        if segments is None and text is not None:
            segments = (CitedSegment(text=text, evidence_ids=evidence_ids),)
        elif not segments or text is not None or evidence_ids:
            raise ValueError("output requires either text or a non-empty sequence of segments")
        object.__setattr__(self, "segments", tuple(segments))

    @classmethod
    def from_payload(
        cls, raw: object, *, stored: bool = False,
    ) -> CitedText:
        """Read a report artifact saved by a historical DAG run.

        Args:
            raw: JSON-decoded output for a single port.
            stored: Accept verification flags from a hash-checked artifact.

        Returns:
            Parsed text with its original citation boundaries.

        Raises:
            ValueError: If the output or citation fields are malformed.
        """
        if not isinstance(raw, dict):
            raise ValueError("output must be an object")
        if "segments" in raw:
            entries = raw["segments"]
            if raw.keys() != {"segments"} or not isinstance(entries, list):
                raise ValueError("segmented output requires only a segments list")
        else:
            entries = [raw]
        segments = []
        optional = {"role", "proposed_values", "list_path"} | ({"unverified"} if stored else set())
        for index, entry in enumerate(entries, start=1):
            if isinstance(entry, dict):
                missing = {"text", "evidence_ids"} - entry.keys()
                if missing:
                    raise ValueError(f"segment {index} is missing required fields: {', '.join(sorted(missing))}")
            if (
                not isinstance(entry, dict)
                or entry.keys() - {"text", "evidence_ids"} - optional
                or not isinstance(entry["text"], str) or not isinstance(entry["evidence_ids"], list)
                or not all(isinstance(key, str) for key in entry["evidence_ids"])
                or type(entry.get("unverified", False)) is not bool
            ):
                raise ValueError(f"segment {index} requires string text, a list of string evidence_ids, and valid fields")
            segments.append(CitedSegment(
                text=entry["text"], evidence_ids=tuple(entry["evidence_ids"]),
                role=entry.get("role", NumericRole.OBSERVED),
                proposed_values=entry.get("proposed_values", ()),
                list_path=entry.get("list_path"),
                unverified=entry.get("unverified", False),
            ))
        return cls(segments=tuple(segments))

    @property
    def text(self) -> str:
        """Return the plain Markdown body of the findings."""
        return "\n\n".join(segment.text for segment in self.segments)
