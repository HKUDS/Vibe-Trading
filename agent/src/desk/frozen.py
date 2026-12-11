"""Validate frozen replay rows and identify the coverage delivered to Desk."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from src.tools.market_data_tool import _canonicalize_interval
from src.tools.redaction import redact_text

from .ledger import _digest

_UTC = timezone.utc
_EASTERN = ZoneInfo("America/New_York")
_MARKET_CONTRACTS = {("sina", "1D"), ("okx", "1D"), ("okx", "1H")}


def _at(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Frozen availability must be timezone-aware")
    return stamp.astimezone(_UTC)


@lru_cache(maxsize=512)
def _us_close(day: str) -> datetime:
    from src.data_gateway.calendars import schedule

    _, _, sessions = schedule("us_equity", day, day)
    if len(sessions) != 1:
        raise ValueError("Frozen US equity bar is outside an exchange session")
    return sessions.iloc[0]["close"].to_pydatetime()


def _bar_time(row: Mapping, source: str, interval: str) -> datetime:
    available = _at(row["available_at"])
    trade_date = row["trade_date"]
    start = datetime.fromisoformat(trade_date)
    start = start.replace(tzinfo=start.tzinfo or _UTC).astimezone(_UTC)
    if source == "sina" and interval == "1D":
        expected = _us_close(trade_date[:10])
    elif source == "okx" and interval in {"1H", "1D"}:
        if start.minute or start.second or start.microsecond or (interval == "1D" and start.hour):
            raise ValueError("Frozen OKX bar start is off its UTC interval grid")
        expected = start + (timedelta(hours=1) if interval == "1H" else timedelta(days=1))
    else:
        raise ValueError("Unsupported frozen market availability contract")
    if available != expected or start > expected:
        raise ValueError("Frozen bar availability differs from its close")
    return available


def _filing_time(row: Mapping) -> datetime:
    available = _at(row["available_at"])
    filed = datetime.strptime(row["filing_date"], "%Y-%m-%d").date()
    midnight = datetime.combine(filed, datetime.min.time(), tzinfo=_EASTERN)
    if accepted := row.get("accepted_at"):
        if available != _at(accepted) or available < midnight:
            raise ValueError("Frozen filing availability differs from acceptance")
    elif available != midnight + timedelta(days=1):
        raise ValueError("A filing without acceptance time requires the conservative next local midnight")
    return available


def _availability(
    tool: str, payload: Mapping, arguments: Mapping, *, market_contracts: frozenset[tuple[str, str]] = frozenset(),
) -> datetime | None:
    if tool == "get_market_data":
        provenance = payload.get("_provenance", {})
        interval = _canonicalize_interval(arguments.get("interval", "1D"))
        query = payload.get("_query")
        if query is not None and query["interval"] != interval:
            raise ValueError("Frozen market page interval differs from the request")
        symbols = {key for key in payload if not key.startswith("_") and key != "available_at"}
        if not symbols or not isinstance(provenance, Mapping) or provenance.keys() != symbols:
            raise ValueError("Frozen market pages require provenance for each returned symbol")
        stamps = []
        for symbol in symbols:
            source = provenance[symbol]["source"]
            if (source, interval) not in market_contracts or arguments.get("source", "auto") not in ("auto", source):
                raise ValueError("Frozen market source or interval differs from the handler contract")
            rows = payload[symbol]
            stamps.extend(_bar_time(row, source, interval) for row in (
                rows["data"] if isinstance(rows, Mapping) else rows
            ))
    elif tool == "get_sec_filings":
        data = payload["data"]
        # Passages are from a single filed document and inherit its availability.
        stamps = [_filing_time(data["filing"])] if "filing" in data else [_filing_time(row) for row in data["filings"]]
    elif tool == "get_macro_series":
        stamps = [_at(row["available_at"]) for row in payload["data"]["observations"]]
    elif tool == "search_symbol":
        # A signed, exact symbol lookup is catalog metadata, with a dated envelope.
        stamps = [_at(payload["available_at"])]
    else:
        def rows(value):
            if isinstance(value, Mapping):
                for item in value.values():
                    yield from rows(item)
            elif isinstance(value, (tuple, list)):
                for item in value:
                    if not isinstance(item, Mapping):
                        raise ValueError("Frozen list entries need row availability")
                    yield item
                    yield from rows(item)

        stamps = [_at(row["available_at"]) for row in rows(payload)] or [_at(payload["available_at"])]
    return max(stamps, default=None)


@dataclass(frozen=True, slots=True, kw_only=True)
class FrozenExclusion:
    """Declare an unavailable collector need at a specific archive cutoff.

    Args:
        need_id: Collector requirement covered by the declaration.
        cutoff: Exact timezone-aware archive cutoff.
        reason: Why the pack cannot supply the requirement.

    Raises:
        ValueError: If the need, cutoff, or reason is invalid.
    """

    need_id: str
    cutoff: datetime
    reason: str

    def __post_init__(self) -> None:
        if (not isinstance(self.need_id, str) or not self.need_id.strip()
                or not isinstance(self.cutoff, datetime) or self.cutoff.utcoffset() is None
                or not isinstance(self.reason, str) or not self.reason.strip()):
            raise ValueError("Frozen exclusions require a need, cutoff, and reason")


def _coverage_row_key(row, *, kind: str) -> str:
    if kind == "bars":
        stamp = datetime.fromisoformat(row["trade_date"])
        stamp = stamp.replace(tzinfo=stamp.tzinfo or _UTC).astimezone(_UTC)
        return _digest([stamp.isoformat(), _at(row["available_at"]).isoformat()])
    if kind == "filings":
        return _digest([row["accession_number"], row["filing_date"][:10], _at(row["available_at"]).isoformat()])
    return _digest(redact_text(row["text"]))


@dataclass(frozen=True, slots=True, kw_only=True)
class FrozenCoverage:
    """Bind expected rows for one archived query to a collect need.

    Args:
        need_id: Desk data need that owns the rows.
        tool: Frozen replay tool.
        symbol: Exact listing or filing issuer.
        selection: Bar interval, SEC form, or primary document accession.
        kind: Row format used to extract stable identities.
        rows: Expected row fingerprints in archive order.
        start_date: Start of the archive's market query window.
        end_date: End of the archive's market query window.
        sections: SEC item keys and their starting positions in the document.
    """

    need_id: str
    tool: str
    symbol: str
    selection: str
    kind: str
    rows: tuple[str, ...]
    start_date: str | None = None
    end_date: str | None = None
    sections: tuple[tuple[str, int], ...] = ()

    def query(self) -> dict:
        """Describe the exact fetch for this archive selection.

        Returns:
            The initial tool arguments, without an offset.
        """
        if self.kind == "bars":
            return {"codes": [self.symbol], "interval": self.selection, "max_rows": 0,
                    "start_date": self.start_date, "end_date": self.end_date}
        key = "form" if self.kind == "filings" else "accession_number"
        return {"ticker": self.symbol.removesuffix(".US"), key: self.selection}

    def delivered(self, payload: Mapping, interval: str | None) -> set[int]:
        """Count matching identities on one admitted and scoped evidence page.

        Args:
            payload: The value published to the ledger.
            interval: Requested interval for market evidence.

        Returns:
            Positions of eligible archive rows present in the evidence.
        """
        if self.kind == "bars":
            if _canonicalize_interval(interval or "1D") != self.selection:
                return set()
            rows = payload.get(self.symbol, ())
        else:
            data = payload.get("data", {})
            if str(data.get("ticker", "")).upper().removesuffix(".US") != self.symbol.removesuffix(".US"):
                return set()
            if self.kind == "filings":
                rows = data.get("filings", ())
            elif data.get("filing", {}).get("accession_number") == self.selection:
                rows = data.get("excerpts", ())
            else:
                return set()
        positions = {}
        for index, key in enumerate(self.rows):
            positions.setdefault(key, []).append(index)
        start = None
        if self.kind == "document" and isinstance(payload.get("paging"), Mapping):
            item = data.get("item")
            section = dict(self.sections).get(str(item)) if item is not None else 0
            if section is not None:
                start = section + payload["paging"]["offset"]
        delivered = set()
        for index, row in enumerate(rows):
            try:
                key = _coverage_row_key(row, kind=self.kind)
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            matches = positions.get(key, ())
            if start is not None and start + index in matches:
                delivered.add(start + index)
            elif len(matches) == 1:
                delivered.add(matches[0])
        return delivered
